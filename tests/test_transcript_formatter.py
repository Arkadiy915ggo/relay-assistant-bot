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

    async def test_severe_shortening_or_unrelated_response_keeps_original(self):
        source = "Эм, первое предложение. Повтор, повтор! Другая мысль."
        for output in ("Первое предложение.", "Совершенно другой несвязанный ответ."):
            with self.subTest(output=output):
                llm = SimpleNamespace(complete=AsyncMock(return_value=output))
                self.assertEqual(await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source), source)

    async def test_translation_keeps_source_even_if_model_changes_original(self):
        source = "Hello there, um, hello again. This is another thought."
        output = "**Оригинал**\nHello there.\n\n**Перевод на русский**\nПривет."
        llm = SimpleNamespace(complete=AsyncMock(return_value=output))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertEqual(result, f"**Оригинал**\n{source}\n\n**Перевод на русский**\nПривет.")

    async def test_translation_retry_cannot_delete_original(self):
        source = "Hello there, um, hello again. This is another thought."
        llm = SimpleNamespace(complete=AsyncMock(side_effect=[
            source.replace(". This", ".\n\nThis"),
            "**Оригинал**\nHello there.\n\n**Перевод на русский**\nПривет.",
        ]))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertIn(source, result)
        self.assertIn("Привет.", result)
        self.assertEqual(llm.complete.await_count, 2)

    def test_empty_response_keeps_original(self):
        self.assertEqual(safe_formatted_transcript("Исходный текст.", ""), "Исходный текст.")

    async def test_model_punctuation_changes_do_not_discard_paragraphs(self):
        source = "так сейчас почитаем первое предложение а теперь другая мысль"
        formatted = "Так сейчас почитаем первое предложение.\n\nА теперь другая мысль."
        llm = SimpleNamespace(complete=AsyncMock(return_value=formatted))
        result = await TranscriptFormatter(llm, model_name="test", max_chars=1000).format(source)
        self.assertEqual(result, formatted)
