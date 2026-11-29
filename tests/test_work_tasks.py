import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.filters import CommandObject

from tg_summary_bot.bot import create_dispatcher
from tg_summary_bot.storage import MessageStore
from tg_summary_bot.work_tasks import WorkTaskCreator


class WorkTaskTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = MessageStore(self.root / "test.sqlite")
        await self.store.init()
        self.lock = asyncio.Lock()
        self.llm = SimpleNamespace(complete=AsyncMock(), unload=AsyncMock())
        self.creator = WorkTaskCreator(self.store, self.llm, self.root / "tasks", self.lock)
        self.message = SimpleNamespace(
            chat=SimpleNamespace(id=-1001), message_id=100,
            reply_document=AsyncMock(return_value=SimpleNamespace(message_id=200)),
            bot=SimpleNamespace(pin_chat_message=AsyncMock()),
        )

    async def save_message(self, chat_id, message_id, text, *, origin="incoming"):
        await self.store.save_message(
            chat_id=chat_id, message_id=message_id, chat_type="supergroup",
            sender_id=1, sender_name="User", text=text,
            created_at=datetime.now(timezone.utc), reply_to_message_id=None, origin=origin, kind="text",
        )

    def test_creator_uses_report_provider_and_model_not_question_settings(self):
        settings = SimpleNamespace(
            work_report_provider="opencode_go", work_report_model="glm-test",
            work_task_output_dir=self.root / "tasks", question_model="other-model",
            resolved_llm_provider="ollama",
        )
        with patch("tg_summary_bot.work_tasks.build_llm_client", return_value=self.llm) as build:
            creator = WorkTaskCreator.from_settings(settings, self.store, self.lock)
            build.assert_called_once_with(settings, provider="opencode_go", model="glm-test",
                                          num_predict=4096, max_output_tokens=4096)
            self.assertIsNone(creator.gpu_lock)
            settings.work_report_provider = "ollama"
            settings.work_report_model = ""
            settings.resolved_llm_provider = "openai"
            creator = WorkTaskCreator.from_settings(settings, self.store, self.lock)
            self.assertEqual(build.call_args.kwargs["provider"], "ollama")
            self.assertIsNone(build.call_args.kwargs["model"])
            self.assertIs(creator.gpu_lock, self.lock)

    async def test_search_only_current_chat_then_write_upload_and_pin(self):
        await self.save_message(-1001, 90, "ТАЙМАУТ воспроизводится, @anna исправляет.")
        await self.save_message(-1002, 91, "Таймаут: другой чат.")
        await self.save_message(-1001, 101, "Таймаут: сообщение после команды.")
        await self.save_message(-1001, 92, "Таймаут: вывод бота.", origin="generated")
        observed = []

        async def complete(**kwargs):
            self.assertTrue(self.lock.locked())
            self.assertEqual(kwargs["response_format"], "json")
            observed.append(json.loads(kwargs["user"]))
            if len(observed) == 1:
                return '{"terms":["Таймаут"]}'
            return '{"assignee":"@anna","body":"Исправить таймаут. Обсуждение: #90."}'

        self.llm.complete.side_effect = complete

        async def upload(document, **kwargs):
            self.assertFalse(self.lock.locked())
            self.assertEqual(document.filename, "1-@anna.md")
            self.assertIn("**Ответственный:** @anna", Path(document.path).read_text(encoding="utf-8"))
            return SimpleNamespace(message_id=200)

        self.message.reply_document.side_effect = upload
        result = await self.creator.create(self.message, "Найди в чате обсуждение таймаута", "")
        self.assertEqual((result.number, result.status), (1, "ok"))
        self.assertEqual([row["id"] for row in observed[-1]["history"]], [90])
        self.llm.unload.assert_awaited_once()
        self.message.bot.pin_chat_message.assert_awaited_once_with(
            chat_id=-1001, message_id=200, disable_notification=True,
        )

    async def test_no_search_for_direct_description_and_ignore_unverified_assignee(self):
        self.llm.complete.side_effect = ['{"terms":[]}', '{"assignee":"@stranger","body":"Обновить README."}']
        with patch.object(self.store, "search_work_task_history", new_callable=AsyncMock) as search:
            result = await self.creator.create(self.message, "Обновить README", "")
            search.assert_not_awaited()
        self.assertEqual(result.status, "ok")
        path = self.root / "tasks" / "-1001" / "1.md"
        self.assertEqual(path.read_text(encoding="utf-8"), "# Задача №1\n\nОбновить README.\n")

    async def test_invalid_draft_only_retries_draft_and_does_not_log_its_content(self):
        self.llm.complete.side_effect = [
            '{"terms":[]}',
            '{"assignee":null,"body":"private-model-text\nbad JSON"}',
            '<think>private reasoning</think>\n```json\n{"assignee":null,"body":"Починить runner."}\n```',
        ]
        with self.assertLogs(level="WARNING") as logs:
            result = await self.creator.create(self.message, "Починить runner", "")
        self.assertEqual(result.status, "ok")
        self.assertEqual(self.llm.complete.await_count, 3)
        self.assertIn("stage=draft attempt=1", logs.output[0])
        self.assertNotIn("private-model-text", "\n".join(logs.output))
        calls = self.llm.complete.await_args_list
        self.assertEqual(calls[1].kwargs["user"], calls[2].kwargs["user"])
        self.message.reply_document.assert_awaited_once()

    async def test_pin_failure_keeps_upload_and_does_not_reupload_on_replay(self):
        self.llm.complete.return_value = '{"assignee":null,"body":"Обновить README."}'
        self.message.bot.pin_chat_message.side_effect = [RuntimeError("pin permission denied"), None]
        with self.assertLogs(level="WARNING"):
            first = await self.creator.create(self.message, "", "Обновить README")
        second = await self.creator.create(self.message, "", "Обновить README")
        self.assertEqual((first.status, second.status), ("pin_failed", "ok"))
        self.assertEqual(first.number, second.number)
        self.message.reply_document.assert_awaited_once()
        self.llm.complete.assert_awaited_once()

    async def test_upload_failure_keeps_local_file_and_does_not_pin(self):
        self.llm.complete.return_value = '{"assignee":null,"body":"Обновить README."}'
        self.message.reply_document.side_effect = RuntimeError("upload failed")
        with self.assertLogs(level="WARNING"):
            result = await self.creator.create(self.message, "", "Обновить README")
        self.assertEqual(result.status, "upload_failed")
        self.assertTrue((self.root / "tasks" / "-1001" / "1.md").is_file())
        self.message.bot.pin_chat_message.assert_not_awaited()

    async def test_invalid_model_output_does_not_allocate_number(self):
        self.llm.complete.return_value = '{"assignee":null,"body":""}'
        with self.assertRaises(ValueError):
            await self.creator.create(self.message, "", "Недостаточно контекста")
        self.assertIsNone(await self.store.get_work_task(-1001, 100))
        self.message.reply_document.assert_not_awaited()

    async def test_numbering_is_chat_scoped_concurrent_and_durable(self):
        tasks = await asyncio.gather(*(
            self.store.save_work_task(-1001, msg_id, None, "body") for msg_id in range(10, 14)
        ))
        self.assertEqual(sorted(task.number for task in tasks), [1, 2, 3, 4])
        reopened = MessageStore(self.store.database_path)
        await reopened.init()
        repeat = await reopened.save_work_task(-1001, 10, None, "replacement")
        self.assertEqual(repeat, tasks[0])
        self.assertEqual((await reopened.save_work_task(-1001, 14, None, "body")).number, 5)
        self.assertEqual((await reopened.save_work_task(-1002, 10, None, "body")).number, 1)

    async def test_handler_checks_both_allowlists_and_accepts_reply_caption(self):
        settings = SimpleNamespace(work_tasks_enabled=True, work_task_chat_ids={-1001}, allowed_chat_ids={-999})
        creator = SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(status="ok")))
        dp = await create_dispatcher(
            settings, self.store, None, None, None, None, None, None, None, None, None,
            self.lock, None, work_task_creator=creator,
        )
        handler = next(h.callback for h in dp.message.handlers if h.callback.__name__ == "create_command")
        self.message.reply_to_message = SimpleNamespace(text=None, caption="Исправить синхронизацию")
        command = CommandObject(prefix="/", command="create", args="task")
        await handler(self.message, command)
        creator.create.assert_not_awaited()
        settings.allowed_chat_ids = {-1001}
        settings.work_tasks_enabled = False
        await handler(self.message, command)
        creator.create.assert_not_awaited()
        settings.work_tasks_enabled = True
        settings.work_task_chat_ids = set()
        await handler(self.message, command)
        creator.create.assert_not_awaited()
        settings.work_task_chat_ids = {-1001}
        await handler(self.message, command)
        creator.create.assert_awaited_once_with(self.message, "", "Исправить синхронизацию")
