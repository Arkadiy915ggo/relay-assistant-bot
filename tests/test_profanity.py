import asyncio
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText, PinChatMessage
from aiogram.types import Update

from tg_summary_bot.bot import create_dispatcher, split_telegram_text
from tg_summary_bot.config import load_settings
from tg_summary_bot.profanity import ProfanityBoardWorker, swear_words
from tg_summary_bot.storage import MessageStore
from test_voice_handlers import FakeMessage
from test_joke_handlers import handler


class ProfanityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "messages.sqlite3"
        self.store = MessageStore(self.path)
        await self.store.init()

    def test_dictionary_counts_occurrences_without_ordinary_substrings(self):
        self.assertEqual(
            swear_words("БЛЯТЬ, блять! Ну пиздец: нахуй, ебаный, долбоёб. "
                        "Хулиган страхует рублями; застрахуй машину, командир корабля."),
            {"блять": 2, "пиздец": 1, "нахуй": 1, "ебаный": 1, "долбоёб": 1},
        )
        self.assertEqual(split_telegram_text("Вот пиздец", 8, keep_words=True), ["Вот", "пиздец"])

    def test_chat_examples_include_hard_sign_and_common_insults(self):
        self.assertEqual(
            swear_words("блин это разъёб) пидор еблан Уебок, разъебал и уёбки"),
            {"блин": 1, "разъёб": 1, "пидор": 1, "еблан": 1,
             "уебок": 1, "разъебал": 1, "уёбки": 1},
        )

    def test_dictionary_covers_the_agreed_word_list(self):
        words = (
            "хуй нахуй похуй нихуя дохуя охуеть охуенный хуёво хуйня "
            "пизда пиздец пиздеть пиздёж пиздюк отпиздить спиздить "
            "ебать ёбаный заебал заебись ебануться разъёб приебаться уёбок еблан долбоёб "
            "блядь блять бля блядина блядский мудак мудила гандон сука засранец ублюдок пидор пидарас "
            "блин чёрт капец хрен фигня зараза"
        )
        self.assertEqual(swear_words(words), dict.fromkeys(words.split(), 1))

    def test_split_skips_indented_empty_chunk_between_long_tokens(self):
        prefix = "а" * 3899
        token = "б" * 4000
        parts = split_telegram_text(f"{prefix}\n  {token}", keep_words=True)
        self.assertEqual(parts, [prefix, token[:3900], token[3900:]])

    async def test_duplicates_and_restart_with_chat_and_user_isolation(self):
        counter = self.store.profanity
        await asyncio.gather(*(counter.record(-100, 1, 7, "Саша", "бля бля сука") for _ in range(3)))
        await counter.record(-100, 2, 8, "Саша", "пиздец")
        await counter.record(-200, 1, 7, "Другое имя", "хуй")
        reopened = MessageStore(self.path)
        await reopened.init()
        board = await reopened.profanity.scoreboard(-100, detailed=True)
        self.assertEqual((board.total, board.participants), (4, 2))
        self.assertEqual([(rank.user_id, rank.total) for rank in board.ranks], [(7, 3), (8, 1)])
        self.assertEqual(board.ranks[0].words, (("бля", 2), ("сука", 1)))
        other = await reopened.profanity.scoreboard(-200, detailed=True)
        self.assertEqual((other.total, other.ranks[0].words), (1, (("хуй", 1),)))

    async def test_board_pins_once_updates_after_restart_and_recreates_if_deleted(self):
        counter = self.store.profanity
        telegram = SimpleNamespace(
            send_message=AsyncMock(side_effect=[SimpleNamespace(message_id=55), SimpleNamespace(message_id=56)]),
            edit_message_text=AsyncMock(), pin_chat_message=AsyncMock(),
        )
        worker = ProfanityBoardWorker(counter, telegram, {-100})
        await counter.record(-100, 10, 7, "Саша", "бля")
        await worker.refresh(-100)
        telegram.send_message.assert_awaited_once()
        telegram.pin_chat_message.assert_awaited_once_with(chat_id=-100, message_id=55, disable_notification=True)

        reopened = MessageStore(self.path)
        await reopened.init()
        worker = ProfanityBoardWorker(reopened.profanity, telegram, {-100})
        await worker.refresh(-100)
        telegram.edit_message_text.assert_not_awaited()
        await reopened.profanity.record(-100, 11, 7, "Саша", "пиздец")
        await worker.refresh(-100)
        self.assertEqual(telegram.edit_message_text.call_args.kwargs["message_id"], 55)
        self.assertIn("Саша — 2", telegram.edit_message_text.call_args.kwargs["text"])
        telegram.send_message.assert_awaited_once()
        telegram.pin_chat_message.assert_awaited_once()

        telegram.edit_message_text.side_effect = TelegramBadRequest(
            method=EditMessageText(text=""), message="message to edit not found",
        )
        await reopened.profanity.record(-100, 12, 8, "Лена", "сука")
        await worker.refresh(-100)
        self.assertEqual((await reopened.profanity.scoreboard(-100)).message_id, 56)
        self.assertEqual(telegram.pin_chat_message.call_args.kwargs["message_id"], 56)

    async def test_pin_failure_does_not_repeat_send_or_lose_new_counts(self):
        counter = self.store.profanity
        await counter.record(-100, 10, 7, "Саша", "бля")

        async def send(*args):
            await counter.record(-100, 11, 7, "Саша", "пиздец")
            return SimpleNamespace(message_id=55)

        telegram = SimpleNamespace(
            send_message=AsyncMock(side_effect=send), edit_message_text=AsyncMock(),
            pin_chat_message=AsyncMock(side_effect=TelegramBadRequest(
                method=PinChatMessage(chat_id=-100, message_id=55), message="not enough rights",
            )),
        )
        worker = ProfanityBoardWorker(counter, telegram, {-100})
        await worker.refresh(-100)
        await worker.refresh(-100)
        telegram.send_message.assert_awaited_once()
        telegram.pin_chat_message.assert_awaited_once()
        self.assertIn("Саша — 2", telegram.edit_message_text.call_args.kwargs["text"])
        worker.pin_retry_at.clear()
        telegram.pin_chat_message.side_effect = None
        await worker.refresh(-100)
        self.assertTrue((await counter.scoreboard(-100)).pinned)

    async def test_confirmed_scoreboard_send_retries_sqlite_before_posting_again(self):
        counter = self.store.profanity
        await counter.record(-100, 10, 7, "Саша", "бля")
        telegram = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=55)),
            edit_message_text=AsyncMock(), pin_chat_message=AsyncMock(),
        )
        worker = ProfanityBoardWorker(counter, telegram, {-100})
        with patch.object(counter, "published", side_effect=sqlite3.OperationalError("locked")) as write:
            for _ in range(2):
                with self.assertRaises(sqlite3.OperationalError):
                    await worker.refresh(-100)
            self.assertEqual(write.await_count, 2)
            telegram.send_message.assert_awaited_once()
            telegram.pin_chat_message.assert_not_awaited()

        await counter.record(-100, 11, 7, "Саша", "пиздец")
        await worker.refresh(-100)
        telegram.send_message.assert_awaited_once()
        telegram.edit_message_text.assert_awaited_once()
        self.assertEqual(telegram.edit_message_text.call_args.kwargs["message_id"], 55)
        self.assertIn("Саша — 2", telegram.edit_message_text.call_args.kwargs["text"])
        telegram.pin_chat_message.assert_awaited_once_with(chat_id=-100, message_id=55, disable_notification=True)
        board = await counter.scoreboard(-100)
        self.assertEqual((board.message_id, board.published_revision, board.pinned), (55, 2, True))

    async def test_dispatch_counts_human_text_and_captions_only_in_enabled_chats(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:fake", "PROFANITY_CHAT_IDS": "-100,-300",
                                     "ALLOWED_CHAT_IDS": "-100,-200"}, clear=True), \
                patch("tg_summary_bot.config.load_dotenv"):
            settings = load_settings()
        dp = await create_dispatcher(
            settings, self.store, None, None, None, None, None, None, None, None, None,
            asyncio.Lock(), None,
        )
        telegram = Bot("123:fake")
        self.addAsyncCleanup(telegram.session.close)
        replies = self.enterContext(patch.object(telegram.session, "make_request", new=AsyncMock()))

        def update(number, *, chat_id=-100, user_id=7, is_bot=False, **content):
            return Update.model_validate({
                "update_id": number,
                "message": {
                    "message_id": number, "date": 1700000000, "chat": {"id": chat_id, "type": "supergroup"},
                    "from": {"id": user_id, "first_name": f"Участник {user_id}", "is_bot": is_bot},
                    **content,
                },
            })

        with patch("tg_summary_bot.bot.cached_bot_identity", new=AsyncMock(return_value=(123, "test_bot", "Тест"))):
            await dp.feed_update(telegram, update(1, text="Разъёб разъёб"))
            await dp.feed_update(telegram, update(2, caption="Бля", user_id=8, photo=[
                {"file_id": "id", "file_unique_id": "unique", "width": 1, "height": 1},
            ]))
            await dp.feed_update(telegram, update(3, text="Бля", is_bot=True))
            await dp.feed_update(telegram, update(4, text="Бля", chat_id=-200))
            await dp.feed_update(telegram, update(5, text="Бля", chat_id=-300))
            await dp.feed_update(telegram, update(6, text="/unknown бля"))
            await dp.feed_update(telegram, update(9, text="Блин, а /stats работает?", entities=[
                {"type": "bot_command", "offset": 8, "length": 6},
            ]))
            await dp.feed_update(telegram, update(7, text="/swears"))
            await dp.feed_update(telegram, update(8, text="/swears", reply_to_message={
                "message_id": 2, "date": 1700000000, "chat": {"id": -100, "type": "supergroup"},
                "from": {"id": 8, "first_name": "Участник 8", "is_bot": False},
            }))
        rendered, personal = (call.args[1].text for call in replies.await_args_list)
        self.assertIn("Участник 7 — 3", rendered)
        self.assertIn("«блин» ×1", rendered)
        self.assertIn("«разъёб» ×2", rendered)
        self.assertIn("Участник 8 — 1", rendered)
        self.assertIn("«бля» ×1", personal)
        self.assertNotIn("Участник 7", personal)
        self.assertEqual((await self.store.profanity.scoreboard(-200)).total, 0)
        self.assertEqual((await self.store.profanity.scoreboard(-300)).total, 0)

    async def test_delivered_assistant_parts_count_under_bot_id_even_when_later_send_fails(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:fake", "PROFANITY_CHAT_IDS": "1"}, clear=True), \
                patch("tg_summary_bot.config.load_dotenv"):
            settings = load_settings()
        await self.store.add_chat_bot_alias(chat_id=1, alias="Алёшка", normalized_alias="алешка",
                                            created_by_user_id=7, created_at=FakeMessage().date)
        assistant = SimpleNamespace(ask=AsyncMock(), unload=AsyncMock())
        dp = await create_dispatcher(
            settings, self.store, None, assistant, None, None, None, None, None, None, None,
            asyncio.Lock(), None,
        )
        command = handler(dp, "ask_command")
        # A first response uses one edit for the status, then a second message.
        assistant.ask.return_value = "Бля " + "а" * 4100 + " пиздец"
        request = FakeMessage("/ask тест")
        await command(request)
        await command(FakeMessage("/ask тест"))  # Replay identical Telegram message IDs.
        board = await self.store.profanity.scoreboard(1, detailed=True)
        [rank] = board.ranks
        self.assertEqual((rank.user_id, rank.name, rank.total), (999, "Алёшка", 2))
        self.assertEqual(dict(rank.words), {"бля": 1, "пиздец": 1})

        request = FakeMessage("/ask ещё")
        status = FakeMessage("Thinking...", sender_id=999, message_id=300)
        request.answer = AsyncMock(side_effect=[status, RuntimeError("send failed")])
        with self.assertRaisesRegex(RuntimeError, "send failed"), self.assertLogs(level="ERROR"):
            await command(request)
        board = await self.store.profanity.scoreboard(1, detailed=True)
        self.assertEqual(dict(board.ranks[0].words), {"бля": 2, "пиздец": 1})
