import asyncio
import itertools
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tg_summary_bot import bot
from tg_summary_bot.assistant import ChatAssistant
from tg_summary_bot.intent_router import IntentRoute
from tg_summary_bot.media_followups import DiscussionPost
from tg_summary_bot.storage import MessageStore
from tg_summary_bot.web_search import WikiSearchResult
from test_joke_handlers import handler
from test_voice_handlers import FakeMessage


class Message(FakeMessage):
    ids = itertools.count(1)

    def __init__(self, text="", *, reply=None, sender=7, topic=11, chat=1):
        super().__init__(text, message_id=next(self.ids), sender_id=sender)
        self.reply_to_message = reply
        self.message_thread_id = topic
        self.is_topic_message = topic is not None
        self.chat.id = chat
        self.chat.is_forum = True
        self.bot = SimpleNamespace(id=999)
        self.caption_entities = []

    async def answer(self, text, **kwargs):
        topic = self.message_thread_id if self.is_topic_message else None
        response = Message(text, sender=999, topic=topic, chat=self.chat.id)
        self.answers.append(response)
        return response


class MediaFollowupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "db"
        self.settings = SimpleNamespace(
            allowed_chat_ids={1}, default_summary_period="1h", max_summary_input_chars=4000,
            max_message_chars=8000, resolved_llm_provider="ollama", ollama_model="fake",
            question_model="", intent_router_model="", tts_enabled=False, tts_provider="cosyvoice3",
            tts_local_voices_dir=Path(temp.name), image_recognition_model="vision",
            video_recognition_model="vision", max_image_size_mb=10, max_video_size_mb=10,
            telegram_download_limit_mb=10, max_video_seconds=60, video_transcribe_audio=False,
            video_download_dir=Path(temp.name), transcribe_voice=True, max_voice_seconds=60,
            max_transcription_chars=10000, whisper_model="fake", whisper_compute_type="int8",
            whisper_device="cpu", whisper_language="ru", wiki_search_enabled=True,
            max_transcription_format_chars=10000,
        )
        self.telegram = SimpleNamespace(id=999, get_me=AsyncMock(return_value=SimpleNamespace(
            id=999, username="test_bot", full_name="Bot")))
        self.addCleanup(bot._BOT_IDENTITIES.pop, id(self.telegram), None)
        self.image = SimpleNamespace(recognize=AsyncMock(return_value="Красный зонт"), unload=AsyncMock())
        self.video = SimpleNamespace(recognize=AsyncMock(return_value="Кот прыгает"), unload=AsyncMock(),
                                     cache_key="video")
        self.whisper = SimpleNamespace(transcribe=AsyncMock(return_value="Купи молоко"))
        self.wiki = SimpleNamespace(search=AsyncMock(return_value=[WikiSearchResult("Статья", "Выдержка", "url")]))
        self.llm = SimpleNamespace(complete=AsyncMock(return_value="Ответ модели"), unload=AsyncMock())
        self.router = SimpleNamespace(route=AsyncMock(return_value=IntentRoute("question")), unload=AsyncMock())
        self.formatter = None
        for name in ("download_image", "download_video", "download_audio_message"):
            self.enterContext(patch.object(bot, name, new=AsyncMock(return_value=Path(temp.name) / "fake")))
        self.enterContext(patch.object(bot, "extract_video_audio", new=AsyncMock(return_value=None)))
        await self.restart()
        await self.store.add_chat_bot_alias(chat_id=1, alias="Лис", normalized_alias="лис",
                                            created_by_user_id=7, created_at=Message().date)

    async def restart(self):
        self.store = MessageStore(self.path)
        await self.store.init()
        self.dp = await bot.create_dispatcher(
            self.settings, self.store, None, ChatAssistant(self.llm, 8000), None, self.image, None,
            self.video, self.wiki, self.whisper, self.formatter, asyncio.Lock(), self.router,
        )

    async def call(self, name, msg):
        callback = handler(self.dp, name)
        if name in {"wiki_command", "ask_command", "question_command"}:
            await callback(msg)
        else:
            await callback(msg, self.telegram)
        return msg.answers

    async def follow(self, target, question="Что думаешь?", **scope):
        msg = Message(f"Лис, {question}", reply=target, **scope)
        before = self.llm.complete.await_count
        answers = await self.call("save_regular_message", msg)
        self.assertEqual(self.llm.complete.await_count, before + 1)
        return answers, self.llm.complete.call_args.kwargs["user"]

    async def test_each_format_reaches_final_prompt_through_handlers(self):
        for kind, command, expected in [
            ("photo", "image_command", "Красный зонт"), ("image_file", "image_command", "Красный зонт"),
            ("video", "video_command", "Кот прыгает"), ("video_file", "video_command", "Кот прыгает"),
            ("video_note", "save_regular_video", "Кот прыгает"),
            ("voice", "transcribe_audio_message", "Купи молоко"), ("audio", "transcribe_command", "Купи молоко"),
            ("youtube", "video_command", "Кот прыгает"), ("wiki", "wiki_command", "Выдержка"),
        ]:
            with self.subTest(kind=kind):
                source = Message()
                file = SimpleNamespace(file_id=kind, file_size=10, width=8, height=8, duration=3,
                                       file_name=kind, mime_type="video/mp4")
                request = Message("/ocr", reply=source)
                if kind == "photo":
                    source.photo = [file]
                elif kind.endswith("_file"):
                    file.mime_type = "image/png" if kind == "image_file" else "video/mp4"
                    source.document = file
                elif kind == "youtube":
                    request = Message("/video https://youtu.be/example")
                    path = self.path.parent / "fake.mp4"
                    path.touch()
                    self.enterContext(patch.object(bot, "download_youtube_video", new=AsyncMock(
                        return_value=SimpleNamespace(path=path, title="Заголовок", duration=4))))
                elif kind == "wiki":
                    request = Message("/wiki тема")
                else:
                    setattr(source, kind, file)
                if command in ("save_regular_video", "transcribe_audio_message"):
                    request = source
                answers = await self.call(command, request)
                self.assertTrue(answers)
                _, prompt = await self.follow(answers[0])
                self.assertIn(expected, prompt)
                self.assertNotIn("Saved for summaries", prompt)
                if kind == "video_note":
                    cached = Message("/vocr", reply=source)
                    calls = self.video.recognize.await_count
                    await self.call("video_command", cached)
                    self.assertIn("hit", cached.answers[0].text)
                    _, prompt = await self.follow(cached.answers[0])
                    self.assertIn(expected, prompt)
                    self.assertEqual(self.video.recognize.await_count, calls)

    async def test_old_split_result_restart_sibling_branches_and_original(self):
        source = Message()
        source.date -= timedelta(days=30)
        source.photo = [SimpleNamespace(file_id="photo", width=3, height=3, file_size=1)]
        request = Message("/ocr", reply=source)
        request.date = source.date
        self.image.recognize.return_value = "Старый зонт\n" + "а" * 4200
        first, second = await self.call("image_command", request)
        self.image.recognize.return_value = "Новый результат"
        await self.call("image_command", Message("/image", reply=source))

        self.llm.complete.return_value = "Зелёная подпись " + "б" * 4300
        answers_a, _ = await self.follow(second, "Придумай подпись")
        self.llm.complete.return_value = "Соседняя реплика"
        answers_b, prompt = await self.follow(first, "Оцени цвет")
        self.assertNotIn("Зелёная подпись", prompt)
        await self.restart()
        with patch.object(self.store, "get_messages_since", side_effect=AssertionError("sibling history")):
            _, prompt_a = await self.follow(answers_a[1], "А теперь смешнее")
            _, prompt_b = await self.follow(answers_b[0], "Объясни")
        for prompt in (prompt_a, prompt_b):
            self.assertIn("Старый зонт", prompt)
            self.assertNotIn("Новый результат", prompt)
        self.assertIn("Придумай подпись", prompt_a)
        self.assertIn("Зелёная подпись", prompt_a)
        self.assertNotIn("Соседняя реплика", prompt_a)
        self.assertIn("Соседняя реплика", prompt_b)
        self.assertNotIn("Зелёная подпись", prompt_b)
        for name, text in [("ask_command", "/ask 1h Что там?"), ("question_command", "/question Что там?")]:
            await self.call(name, Message(text, reply=source))
            self.assertIn("Новый результат", self.llm.complete.call_args.kwargs["user"])
        _, prompt = await self.follow(source, "что там?")
        self.assertIn("Новый результат", prompt)
        self.router.route.assert_awaited_with("что там")
        self.assertEqual(self.image.recognize.await_count, 2)

        self.llm.complete.reset_mock()
        await asyncio.gather(
            self.call("save_regular_message", Message("Лис, продолжи A", reply=answers_a[0])),
            self.call("save_regular_message", Message("Лис, продолжи Б", reply=answers_b[0])),
        )
        prompts = [call.kwargs["user"] for call in self.llm.complete.await_args_list]
        self.assertEqual(len(prompts), 2)
        for prompt in prompts:
            self.assertEqual("продолжи A" in prompt, "Зелёная подпись" in prompt)
            self.assertEqual("продолжи Б" in prompt, "Соседняя реплика" in prompt)

    async def test_media_followup_preserves_context_and_counts_only_the_delivered_answer(self):
        self.settings.profanity_chat_ids = {1}
        self.settings.informal_reply_chat_ids = {1}
        await self.restart()
        source = Message()
        source.photo = [SimpleNamespace(file_id="photo", width=4, height=4, file_size=20)]
        self.image.recognize.return_value = "Бля, красный зонт"
        [result] = await self.call("image_command", Message("/ocr", reply=source))
        self.assertEqual((await self.store.profanity.scoreboard(1)).total, 0)

        self.llm.complete.return_value = "Чёрт, красивый зонт."
        [answer], prompt = await self.follow(result)
        self.assertIn("красный зонт", prompt)
        self.assertIn("допустим свойский тон", self.llm.complete.call_args.kwargs["system"])
        [rank] = (await self.store.profanity.scoreboard(1, detailed=True)).ranks
        self.assertEqual((rank.user_id, rank.name, rank.words), (999, "Лис", (("чёрт", 1),)))

        self.llm.complete.return_value = "Красный зонт на удачу."
        _, prompt = await self.follow(answer, "Придумай подпись")
        self.assertIn("Бля, красный зонт", prompt)
        self.assertIn("Чёрт, красивый зонт.", prompt)
        self.assertEqual((await self.store.profanity.scoreboard(1)).total, 1)

    async def test_named_recognition_and_latest_are_topic_scoped(self):
        photo = SimpleNamespace(file_id="photo", width=2, height=2, file_size=1)
        self.router.route.side_effect = [IntentRoute("image"), IntentRoute("question")]
        source = Message()
        source.photo = [photo]
        await self.call("save_regular_image", source)
        other = Message(topic=22)
        other.photo = [photo]
        await self.call("save_regular_image", other)
        request = Message("Лис, опиши картинку")
        [result] = await self.call("save_regular_message", request)
        self.router.route.assert_awaited_once()
        self.assertIn(f"#{source.message_id}", result.text)
        _, prompt = await self.follow(result)
        self.assertIn("Красный зонт", prompt)
        await self.call("ask_command", Message("/ask Вопрос?", reply=other, topic=22))
        self.assertEqual(self.llm.complete.await_count, 1)

    async def test_legacy_recovery_requires_exact_provenance_and_scope(self):
        voice = Message()
        voice.voice = SimpleNamespace(file_id="old", duration=2)
        await bot.save_message_text(self.settings, self.store, voice, "старый голос",
                                    origin="incoming", kind="voice_transcript")
        ambiguous = Message()
        await bot.save_message_text(self.settings, self.store, ambiguous, "старое видео",
                                    origin="generated", kind="video_recognition")
        old_bot_result = Message(sender=999)
        await bot.save_message_text(self.settings, self.store, old_bot_result, "старое изображение",
                                    origin="generated", kind="image_recognition")
        await self.restart()
        await self.call("ask_command", Message("/ask Смысл?", reply=voice))
        self.assertIn("старый голос", self.llm.complete.call_args.kwargs["user"])
        answers, prompt = await self.follow(old_bot_result)
        self.assertIn("старое изображение", prompt)
        self.assertIsNone(await self.store.media_followups.resolve(
            1, 11, ambiguous.message_id, delivered=False, sender_id=7))
        await self.restart()
        _, prompt = await self.follow(answers[0], "Продолжи")
        self.assertIn("старое изображение", prompt)
        self.assertIn("Что думаешь", prompt)

    async def test_scope_ordinary_replies_and_empty_wiki(self):
        source = Message("/wiki тест")
        [result] = await self.call("wiki_command", source)
        for msg in (Message("Привет", reply=source), Message("Что там?", reply=result, topic=22),
                    Message("Что там?", reply=result, chat=2), Message("/balance", reply=result),
                    Message("Что там?", reply=Message("другой бот", sender=777))):
            self.assertFalse(await self.call("save_regular_message", msg))
        for chat, topic in [(1, 22), (2, 11)]:
            self.assertIsNone(await self.store.media_followups.resolve(
                chat, topic, result.message_id, delivered=True, sender_id=999))
        self.wiki.search.return_value = []
        [empty] = await self.call("wiki_command", Message("/wiki нет"))
        self.assertFalse(await self.call("save_regular_message", Message("И что?", reply=empty)))
        unknown = Message()
        unknown.photo = [SimpleNamespace(file_id="other", width=1, height=1, file_size=1)]
        await self.call("ask_command", Message("/ask Что там?", reply=unknown))
        self.llm.complete.assert_not_called()

    async def test_discussion_requires_alias_and_routes_other_actions(self):
        [result] = await self.call("wiki_command", Message("/wiki кошки"))
        [answer], _ = await self.follow(result)
        self.llm.complete.reset_mock()
        self.router.route.reset_mock()
        mention = SimpleNamespace(type="mention", extract_from=lambda text: "@test_bot")
        for parent in (result, answer):
            for text in ("ага", "Что думаешь?", "Лиса, ответь", "@test_bot продолжи"):
                msg = Message(text, reply=parent)
                if text.startswith("@"):
                    msg.entities = [mention]
                self.assertFalse(await self.call("save_regular_message", msg))
        self.router.route.assert_not_awaited()
        self.llm.complete.assert_not_awaited()

        self.router.route.return_value = IntentRoute("wiki", query="рыси")
        msg = Message("@test_bot Лис, найди в Википедии про рысей", reply=answer)
        msg.entities = [mention]
        [new_result] = await self.call("save_regular_message", msg)
        self.router.route.assert_awaited_once_with("найди в Википедии про рысей")
        self.wiki.search.assert_awaited_with("рыси")
        self.llm.complete.assert_not_awaited()

        self.router.route.return_value = IntentRoute("none", valid=False, reason="timeout")
        _, prompt = await self.follow(new_result)
        self.assertIn("рыси", prompt)
        self.assertNotIn("кошки", prompt)

    async def test_question_recognizes_exact_photo_or_video_once_then_answers(self):
        file = SimpleNamespace(file_id="media", width=4, height=4, file_size=20, duration=3,
                               file_name="clip.mp4", mime_type="video/mp4")
        for field, payload, model, expected in (
            ("photo", [file], self.image, "Красный зонт"),
            ("video", file, self.video, "Кот прыгает"),
        ):
            with self.subTest(field=field):
                source = Message()
                setattr(source, field, payload)
                self.assertFalse(await self.call("save_regular_message", Message("Что думаешь?", reply=source)))
                model.recognize.assert_not_awaited()
                answers, prompt = await self.follow(source)
                self.assertEqual(len(answers), 2)
                self.assertIn(f"#{source.message_id}", answers[0].text)
                self.assertIn(expected, prompt)
                _, prompt = await self.follow(answers[-1], "Придумай подпись")
                self.assertIn(expected, prompt)
                self.assertIn("Что думаешь", prompt)
                await self.follow(source)
                model.recognize.assert_awaited_once()

    async def test_plain_text_is_selected_directly_and_snapshot_survives_restart(self):
        source = Message("Обсуждение перенесли на пятницу.\nПринеси жёлтый блокнот.")
        source.date -= timedelta(days=30)
        self.assertFalse(await self.call("save_regular_message", Message("Что думаешь?", reply=source)))
        self.router.route.assert_not_awaited()
        await self.call("save_regular_message", Message("Другая встреча будет в понедельник."))
        with patch.object(self.store, "get_messages_since", side_effect=AssertionError("unrelated history")):
            self.llm.complete.return_value = "Лучше прийти заранее"
            [answer], prompt = await self.follow(source, "Как подготовиться?")
            self.assertIn(source.text, prompt)
            self.assertNotIn("понедельник", prompt)
            self.router.route.assert_awaited_once_with("Как подготовиться")

        source.text = "Обсуждение теперь в субботу."
        await self.restart()
        _, prompt = await self.follow(answer, "Какую напоминалку сделать?")
        self.assertIn("пятницу", prompt)
        self.assertIn("Лучше прийти заранее", prompt)
        self.assertNotIn("субботу", prompt)
        await self.call("ask_command", Message("/ask Перескажи", reply=source))
        prompt = self.llm.complete.call_args.kwargs["user"]
        self.assertIn("субботу", prompt)
        self.assertNotIn("пятницу", prompt)
        blocked = Message("/ask Перескажи", reply=source, topic=22)
        calls = self.llm.complete.await_count
        await self.call("ask_command", blocked)
        self.assertEqual(self.llm.complete.await_count, calls)

    async def test_informal_replies_only_in_configured_ollama_chats(self):
        self.settings.allowed_chat_ids = {1, 2}
        self.settings.informal_reply_chat_ids = {1, 3}
        for chat, provider, expected in [(1, "ollama", True), (2, "ollama", False), (1, "openai", False)]:
            with self.subTest(chat=chat, provider=provider):
                self.settings.resolved_llm_provider = provider
                for source in (None, Message("Исходный текст", chat=chat)):
                    await self.call("ask_command", Message("/ask Пошути", chat=chat, reply=source))
                    system = self.llm.complete.call_args.kwargs["system"]
                    self.assertEqual("допустим свойский тон" in system, expected)
        calls = self.llm.complete.await_count
        await self.call("ask_command", Message("/ask Пошути", chat=3))
        self.assertEqual(self.llm.complete.await_count, calls)

    async def test_youtube_reply_is_reused_and_explicit_video_only_recognizes(self):
        source = Message("https://youtu.be/example")
        path = self.path.parent / "youtube.mp4"
        path.touch()
        with patch.object(bot, "download_youtube_video", new=AsyncMock(
            return_value=SimpleNamespace(path=path, title="YouTube источник", duration=3),
        )) as download:
            self.router.route.return_value = IntentRoute("video")
            [recognized] = await self.call("save_regular_message", Message("Лис, распознай видео", reply=source))
            self.assertIn("YouTube источник", recognized.text)
            self.llm.complete.assert_not_awaited()
            self.router.route.return_value = IntentRoute("question")
            [answer], prompt = await self.follow(source)
            self.assertIn("YouTube источник", prompt)
            self.assertIn("Ответ модели", answer.text)
            download.assert_awaited_once()

    async def test_slash_video_links_to_the_message_that_supplied_the_url(self):
        source = Message("https://youtu.be/example")
        for request, original in (
            (Message("/video", reply=source), source),
            (Message("/video https://youtu.be/other"), None),
        ):
            path = self.path.parent / "youtube.mp4"
            path.touch()
            with patch.object(bot, "download_youtube_video", new=AsyncMock(
                return_value=SimpleNamespace(path=path, title="YouTube источник", duration=3),
            )):
                await self.call("video_command", request)
            await self.call("ask_command", Message("/ask Что думаешь?", reply=original or request))
            self.assertIn("YouTube источник", self.llm.complete.call_args.kwargs["user"])

    async def test_general_replies_use_same_topic_despite_different_raw_thread_ids(self):
        source = Message(topic=None)
        source.photo = [SimpleNamespace(file_id="photo", width=4, height=4, file_size=20)]
        request = Message("/ocr", reply=source, topic=None)
        request.message_thread_id = source.message_id
        [result] = await self.call("image_command", request)
        self.assertIn("Красный зонт", result.text)
        followup = Message("Лис, что думаешь?", reply=result, topic=None)
        followup.message_thread_id = result.message_id
        await self.call("save_regular_message", followup)
        self.assertIn("Красный зонт", self.llm.complete.call_args.kwargs["user"])
        recognition = await self.store.media_followups.resolve(
            1, 1, source.message_id, delivered=False, sender_id=7,
        )
        self.assertEqual(recognition.content, "Красный зонт")

    async def test_failed_recognition_does_not_answer_from_unrelated_context(self):
        source = Message()
        source.video = SimpleNamespace(file_id="video", duration=600, file_size=10,
                                       file_name="clip.mp4", mime_type="video/mp4")
        [notice] = await self.call("save_regular_message", Message("Лис, что думаешь?", reply=source))
        self.assertIn("too long", notice.text)
        self.video.recognize.assert_not_awaited()
        self.llm.complete.assert_not_awaited()

    async def test_explicit_meme_invokes_image_meme_handler(self):
        self.settings.meme_enabled = True
        self.settings.meme_model = "meme"
        self.settings.meme_max_image_size_mb = 10
        self.settings.meme_output_dir = self.path.parent
        meme = SimpleNamespace(generate_caption=AsyncMock(return_value=SimpleNamespace(alt_text="Подпись")),
                               unload=AsyncMock(), render_meme=lambda image, caption, output: output.touch())
        self.dp = await bot.create_dispatcher(
            self.settings, self.store, None, ChatAssistant(self.llm, 8000), None, self.image, meme,
            self.video, self.wiki, self.whisper, self.formatter, asyncio.Lock(), self.router,
        )
        source = Message()
        source.photo = [SimpleNamespace(file_id="photo", width=4, height=4, file_size=20)]
        await self.call("image_command", Message("/ocr", reply=source))
        self.router.route.return_value = IntentRoute("meme")
        request = Message("Лис, сделай мем", reply=source)
        request.reply_photo = AsyncMock(return_value=Message(sender=999))
        with patch.object(Message, "delete", new=AsyncMock(), create=True):
            await self.call("save_regular_message", request)
        request.reply_photo.assert_awaited_once()
        meme.generate_caption.assert_awaited_once()
        self.image.recognize.assert_awaited_once()
        self.llm.complete.assert_not_awaited()

    async def test_bot_original_can_resolve_by_source_id(self):
        source = Message(sender=999)
        source.photo = [SimpleNamespace(file_id="meme", width=4, height=4, file_size=20)]
        await self.call("image_command", Message("/ocr", reply=source))
        await self.call("ask_command", Message("/ask Что думаешь?", reply=source))
        self.assertIn("Красный зонт", self.llm.complete.call_args.kwargs["user"])

    async def test_delivered_result_takes_priority_over_new_recognition_of_same_message(self):
        source = Message()
        source.photo = [SimpleNamespace(file_id="photo", width=4, height=4, file_size=20)]
        [result] = await self.call("image_command", Message("/ocr", reply=source))
        post_id = Message(sender=999).message_id
        await self.store.media_followups.record_part(
            1, 11, post_id, post_id, DiscussionPost("Изображение", "Другой текст", source_id=result.message_id),
        )
        _, prompt = await self.follow(result)
        self.assertIn("Красный зонт", prompt)
        self.assertNotIn("Другой текст", prompt)

    async def test_formatted_transcript_links_new_parts_without_retranscription(self):
        self.formatter = SimpleNamespace(format=AsyncMock(return_value="Исправленный текст " + "в" * 4100),
                                         unload=AsyncMock(), model_name="fake")
        await self.restart()
        source = Message()
        source.voice = SimpleNamespace(file_id="voice", duration=1)
        tasks = []
        create = asyncio.create_task

        def capture(coro):
            task = create(coro)
            tasks.append(task)
            return task

        with patch.object(bot.asyncio, "create_task", side_effect=capture):
            await self.call("transcribe_audio_message", source)
        await asyncio.gather(*tasks)
        self.assertEqual(len(source.answers), 2)
        for part in source.answers:
            _, prompt = await self.follow(part)
            self.assertIn("Исправленный текст", prompt)
            self.assertNotIn("Купи молоко", prompt)
        self.whisper.transcribe.assert_awaited_once()

    async def test_later_formatted_part_updates_context_if_first_sqlite_write_fails(self):
        self.whisper.transcribe.return_value = "Сырой текст " + "а" * 4100
        self.formatter = SimpleNamespace(format=AsyncMock(return_value="Исправленный текст " + "в" * 4100),
                                         unload=AsyncMock(), model_name="fake")
        await self.restart()
        source = Message()
        source.voice = SimpleNamespace(file_id="voice", duration=1)
        record_part = self.store.media_followups.record_part

        async def fail_first_edit(chat_id, topic_id, post_id, message_id, post, *, formatted=False):
            if formatted and post_id == message_id:
                raise sqlite3.OperationalError("temporary write failure")
            await record_part(chat_id, topic_id, post_id, message_id, post, formatted=formatted)

        with patch.object(self.store.media_followups, "record_part", side_effect=fail_first_edit), \
                patch.object(bot.asyncio, "create_task") as create, self.assertLogs(level="ERROR"):
            await self.call("transcribe_audio_message", source)
            await create.call_args.args[0]
        first, second, warning = source.answers
        self.assertIn("Не все части удалось связать", warning.text)
        for part in (first, second):
            _, prompt = await self.follow(part)
            self.assertIn("Исправленный текст", prompt)
            self.assertNotIn("Сырой текст", prompt)

    async def test_partial_delivery_and_failed_sqlite_do_not_resend(self):
        request = Message()
        status = await request.answer("Статус")
        post = DiscussionPost("OCR", "Источник", source_id=request.message_id)
        with patch.object(request, "answer", new=AsyncMock(side_effect=RuntimeError("delivery failed"))):
            with self.assertRaisesRegex(RuntimeError, "delivery failed"):
                await bot.deliver_discussion_text(self.store, request, "а" * 5000, post, existing=(status,))
        _, prompt = await self.follow(status)
        self.assertIn("Источник", prompt)
        with patch.object(self.store.media_followups, "record_part", side_effect=sqlite3.OperationalError()), \
                self.assertLogs(level="ERROR"):
            answers = await self.call("wiki_command", Message("/wiki один"))
        self.assertEqual(len(answers), 2)
        self.assertIn("Выдержка", answers[0].text)
        self.assertNotIn("Выдержка", answers[1].text)
        self.wiki.search.assert_awaited_once()
