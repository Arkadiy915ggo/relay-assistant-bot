import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from tg_summary_bot.llm import OllamaClient
from tg_summary_bot.transcript_formatter import TranscriptFormatter, safe_formatted_transcript


class TranscriptFormatterTests(unittest.IsolatedAsyncioTestCase):
    async def test_ollama_thinking_can_be_disabled_without_changing_other_clients(self):
        response = MagicMock()
        response.json.return_value = {"message": {"content": "Готово."}}
        http = MagicMock()
        http.post = AsyncMock(return_value=response)
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=http)
        context.__aexit__ = AsyncMock(return_value=None)
        with patch("tg_summary_bot.llm.httpx.AsyncClient", return_value=context):
            for thinking in (False, None):
                client = OllamaClient("http://localhost", "model", 30, "0", False, 8192, 1024, thinking)
                await client.complete(system="system", user="user")
                payload = http.post.await_args.kwargs["json"]
                if thinking is False:
                    self.assertIs(payload["think"], False)
                else:
                    self.assertNotIn("think", payload)

    async def test_paragraphs_and_filler_cleanup(self):
        source = "Ну, эм, первое предложение. Повтор, повтор! А это другая мысль."
        model = "Первое предложение. Повтор, повтор!\n\nА это другая мысль."
        llm = SimpleNamespace(complete=AsyncMock(return_value=model))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertEqual(result, model)
        self.assertIn("без лишних слов-паразитов", llm.complete.await_args.kwargs["user"])

    async def test_short_filler_cleanup_is_not_rejected(self):
        for source, model in (
            ("Ну привет", "Привет."),
            ("Ну эм типа первое предложение", "Первое предложение."),
            ("Привет привет привет, как дела?", "Привет, как дела?"),
        ):
            with self.subTest(source=source):
                llm = SimpleNamespace(complete=AsyncMock(return_value=model))
                result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
                self.assertEqual(result, model)

    def test_heavy_stutter_cleanup_with_complete_content_is_allowed(self):
        source = "hello " * 100 + "this is another thought"
        formatted = "hello this is another thought"
        self.assertEqual(safe_formatted_transcript(source, formatted), formatted)

    async def test_severe_shortening_or_unrelated_response_keeps_original(self):
        source = "Эм, первое предложение. Повтор, повтор! Другая мысль."
        for output in ("Первое предложение.", "Совершенно другой несвязанный ответ."):
            with self.subTest(output=output):
                llm = SimpleNamespace(complete=AsyncMock(return_value=output))
                self.assertEqual(await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source), source)

    async def test_translation_accepts_light_original_edit_and_full_translation(self):
        source = "Hello there, um, hello again. This is another thought."
        original = "Hello there, hello again.\n\nThis is another thought."
        translation = "Привет, снова привет. Это другая мысль."
        output = f"**Оригинал**\n{original}\n\n**Перевод на русский:**\n{translation}"
        llm = SimpleNamespace(complete=AsyncMock(return_value=output))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertEqual(result, f"**Оригинал**\n{original}\n\n**Перевод на русский**\n{translation}")
        self.assertEqual(llm.complete.await_count, 1)

    async def test_truncated_original_rejects_even_full_linked_translation(self):
        source = "Hello there. This is another thought."
        output = ("**Оригинал**\nHello there.\n\n**Перевод на русский**\n"
                  "Привет. Это другая мысль.")
        llm = SimpleNamespace(complete=AsyncMock(return_value=output))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertEqual(result, source)
        self.assertEqual(llm.complete.await_count, 1)

    async def test_repetitive_truncated_original_and_translation_are_rejected(self):
        source = "hello " * 100 + "this is another thought"
        output = ("**Оригинал**\nhello this is\n\n**Перевод на русский**\n"
                  "Привет, это другая мысль.")
        llm = SimpleNamespace(complete=AsyncMock(return_value=output))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertEqual(result, source)

    async def test_repeated_substitution_within_source_length_is_rejected(self):
        source = "hello " * 100 + "this is another thought"
        for repeated_word in ("injected", "this"):
            with self.subTest(repeated_word=repeated_word):
                original = "hello this is another " + repeated_word + " " * 50 + "thought"
                output = (f"**Оригинал**\n{original}\n\n**Перевод на русский**\n"
                          "Привет. Это другая мысль.")
                llm = SimpleNamespace(complete=AsyncMock(return_value=output))
                result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
                self.assertEqual(result, source)

    def test_repeated_insertions_and_role_reordering_are_rejected(self):
        source = "hello world"
        repeated_insertion = "hello " * 100 + "world"
        self.assertEqual(safe_formatted_transcript(source, repeated_insertion), source)
        source = "alice sold bob the car before bob paid alice"
        reordered = "bob sold alice the car before alice paid bob"
        self.assertEqual(safe_formatted_transcript(source, reordered), source)

    async def test_translation_retry_cannot_delete_original_or_keep_partial_translation(self):
        source = "Hello there, um, hello again. This is another thought."
        llm = SimpleNamespace(complete=AsyncMock(side_effect=[
            source.replace(". This", ".\n\nThis"),
            "**Оригинал**\nHello there.\n\n**Перевод на русский**\nПривет.",
        ]))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertEqual(result, source)
        self.assertEqual(llm.complete.await_count, 2)

    async def test_empty_translation_returns_valid_original_only(self):
        source = "Hello there. This is another thought."
        output = f"**Оригинал**\n{source}\n\n**Перевод на русский**\n"
        llm = SimpleNamespace(complete=AsyncMock(return_value=output))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertEqual(result, source)
        self.assertEqual(llm.complete.await_count, 1)

    async def test_markdown_translation_headings_are_preserved(self):
        source = "Hello there. This is another thought."
        translation = "Привет. Это другая мысль."
        for header in (
            "## Перевод на русский",
            "**Перевод на русский:**",
            "### **Перевод на русский** ###",
            "*Перевод на русский*",
            "_Перевод на русский_",
        ):
            with self.subTest(header=header):
                output = f"## Оригинал\n{source}\n\n{header}\n{translation}"
                llm = SimpleNamespace(complete=AsyncMock(return_value=output))
                result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
                self.assertEqual(result, f"**Оригинал**\n{source}\n\n**Перевод на русский**\n{translation}")
                self.assertEqual(llm.complete.await_count, 1)

    def test_empty_response_keeps_original(self):
        self.assertEqual(safe_formatted_transcript("Исходный текст.", ""), "Исходный текст.")

    async def test_model_punctuation_changes_do_not_discard_paragraphs(self):
        source = "так сейчас почитаем первое предложение а теперь другая мысль"
        formatted = "Так сейчас почитаем первое предложение.\n\nА теперь другая мысль."
        llm = SimpleNamespace(complete=AsyncMock(return_value=formatted))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertEqual(result, formatted)

    async def test_repeated_tokens_validation_is_offloaded_from_event_loop(self):
        source = " ".join(["а"] * 6000)
        formatted = source + " б"
        llm = SimpleNamespace(complete=AsyncMock(return_value=formatted))
        formatter = TranscriptFormatter(llm, model_name="test", max_chars=12000)
        with patch("tg_summary_bot.transcript_formatter.asyncio.to_thread", wraps=asyncio.to_thread) as offload:
            self.assertEqual(await formatter.format(source), formatted)
        offload.assert_awaited_once_with(safe_formatted_transcript, source, formatted)
        self.assertEqual(llm.complete.await_count, 1)
