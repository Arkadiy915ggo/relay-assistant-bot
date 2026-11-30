import os
import unittest
from unittest.mock import patch

from tg_summary_bot.assistant import ChatAssistant
from tg_summary_bot.config import load_settings


class FakeLLM:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def complete(self, **kwargs: object) -> str:
        self.calls.append(kwargs)
        return "Реле"

    async def unload(self) -> None:
        pass


class ChatAssistantIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_includes_chat_scoped_aliases_in_answer_context(self) -> None:
        llm = FakeLLM()
        assistant = ChatAssistant(llm, chunk_chars=1000)  # type: ignore[arg-type]

        await assistant.ask([], "24h", "Как тебя зовут?", bot_names=["Реле", "Релейка"])

        prompt = str(llm.calls[0]["user"])
        self.assertIn("«Реле», «Релейка»", prompt)
        self.assertIn("как тебя зовут", prompt)


class InformalReplyConfigTests(unittest.TestCase):
    def test_is_disabled_by_default_and_accepts_comma_separated_chat_ids(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "fake"}, clear=True), \
                patch("tg_summary_bot.config.load_dotenv"):
            self.assertEqual(load_settings().informal_reply_chat_ids, set())
            os.environ["INFORMAL_REPLY_CHAT_IDS"] = "-10012345, 98765"
            self.assertEqual(load_settings().informal_reply_chat_ids, {-10012345, 98765})
