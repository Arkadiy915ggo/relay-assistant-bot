import asyncio
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Dispatcher
from aiogram.filters import CommandObject

from tg_summary_bot.bot import create_dispatcher
from tg_summary_bot.storage import MessageStore
from tg_summary_bot.work_reports import WorkReportRunResult
from tg_summary_bot.work_tasks import WorkTaskCreator, WorkTaskResult, _history_context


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

    async def test_search_matches_full_saved_text_and_centers_bounded_snippet(self):
        text = "ß" * 1702 + " ТАЙМАУТ runner: доступ выдаст @anna. " + "z" * 2000
        await self.save_message(-1001, 90, text)
        await self.save_message(-1001, 91, "runner: только одно совпадение")
        rows = await self.store.search_work_task_history(-1001, 100, ("таймаут", "runner"))
        self.assertEqual([row[0] for row in rows], [90, 91])
        self.assertLessEqual(len(rows[0][2]), 1600)
        self.assertIn("ТАЙМАУТ runner: доступ выдаст @anna.", rows[0][2])
        self.assertTrue(rows[0][2].startswith("…"))
        self.assertTrue(rows[0][2].endswith("…"))

    async def test_search_caps_recent_rows_and_results(self):
        with sqlite3.connect(self.store.database_path) as db:
            db.executemany("""
                INSERT INTO messages (chat_id, message_id, chat_type, sender_name, text, created_at, origin, kind)
                VALUES (-1001, ?, 'group', 'User', ?, ?, 'incoming', 'text')
            """, [(mid, "old-only" if mid == 1 else "runner", datetime.now(timezone.utc).isoformat())
                  for mid in range(1, 10002)])
        self.assertEqual(await self.store.search_work_task_history(-1001, 10002, ("old-only",)), [])
        rows = await self.store.search_work_task_history(-1001, 10002, ("runner",))
        self.assertEqual(len(rows), 24)
        self.assertEqual(rows[0][0], 10001)

    def test_history_budget_does_not_cut_match_from_last_excerpt(self):
        rows = [(mid, "User", "x" * 1500 + " MATCH") for mid in range(4)]
        context = _history_context(rows)
        self.assertEqual(len(context), 3)
        self.assertTrue(all(row["text"].endswith("MATCH") for row in context))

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
        self.assertEqual((await self.creator.create(self.message, "", "Обновить README")).status,
                         "upload_uncertain")
        self.message.reply_document.assert_awaited_once()

    async def test_upload_record_retries_database_only_even_after_uncertain_commit(self):
        self.llm.complete.return_value = '{"assignee":null,"body":"Обновить README."}'
        record = self.store.set_work_task_upload
        attempts = []

        async def uncertain_commit(*args):
            attempts.append(args)
            await record(*args)
            if len(attempts) == 1:
                raise sqlite3.OperationalError("uncertain commit")

        with patch.object(self.store, "set_work_task_upload", side_effect=uncertain_commit), \
             patch("tg_summary_bot.work_tasks.UPLOAD_RECORD_RETRY_DELAYS", (0, 0)), \
             self.assertLogs(level="WARNING"):
            result = await self.creator.create(self.message, "", "Обновить README")
        self.assertEqual(result.status, "ok")
        self.assertEqual(attempts, [(-1001, 100, 200)] * 2)
        self.assertEqual((await self.store.get_work_task(-1001, 100)).uploaded_message_id, 200)
        await self.creator.create(self.message, "", "Обновить README")
        self.message.reply_document.assert_awaited_once()

    async def test_failed_upload_record_is_partial_and_restart_cannot_resend(self):
        self.llm.complete.return_value = '{"assignee":null,"body":"Обновить README."}'
        with patch.object(self.store, "set_work_task_upload", side_effect=sqlite3.OperationalError()) as record, \
             patch("tg_summary_bot.work_tasks.UPLOAD_RECORD_RETRY_DELAYS", (0, 0)), \
             self.assertLogs(level="WARNING"):
            result = await self.creator.create(self.message, "", "Обновить README")
        self.assertEqual((result.status, result.pinned), ("upload_record_failed", True))
        self.assertEqual(record.await_count, 3)
        row = await self.store.get_work_task(-1001, 100)
        self.assertTrue(row.upload_attempted)
        self.assertIsNone(row.uploaded_message_id)
        reopened = MessageStore(self.store.database_path)
        await reopened.init()
        creator = WorkTaskCreator(reopened, self.llm, self.root / "tasks", self.lock)
        self.assertEqual((await creator.create(self.message, "", "Обновить README")).status, "upload_uncertain")
        self.message.reply_document.assert_awaited_once()
        self.message.bot.pin_chat_message.assert_awaited_once()
        self.llm.complete.assert_awaited_once()

    async def test_upload_cancellation_propagates_and_prevents_resend(self):
        self.llm.complete.return_value = '{"assignee":null,"body":"Обновить README."}'
        self.message.reply_document.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.creator.create(self.message, "", "Обновить README")
        self.assertEqual((await self.creator.create(self.message, "", "Обновить README")).status,
                         "upload_uncertain")
        self.message.reply_document.assert_awaited_once()

    async def test_upload_claim_is_atomic_and_failed_claim_does_not_send(self):
        await self.store.save_work_task(-1001, 100, None, "body")
        with patch.object(self.store, "claim_work_task_upload", side_effect=sqlite3.OperationalError()), \
             self.assertLogs(level="WARNING"):
            result = await self.creator.create(self.message, "", "Обновить README")
        self.assertEqual(result.status, "upload_not_started")
        self.message.reply_document.assert_not_awaited()
        claims = await asyncio.gather(*(self.store.claim_work_task_upload(-1001, 100) for _ in range(3)))
        self.assertEqual(sum(claims), 1)

    async def test_old_work_task_schema_migrates_without_resetting_uploads(self):
        path = self.root / "old.sqlite"
        with sqlite3.connect(path) as db:
            db.executescript("""
                CREATE TABLE chat_work_tasks (
                    chat_id INTEGER NOT NULL, task_number INTEGER NOT NULL, request_id INTEGER NOT NULL,
                    assignee TEXT, body TEXT NOT NULL, uploaded_message_id INTEGER,
                    PRIMARY KEY(chat_id, task_number), UNIQUE(chat_id, request_id));
                INSERT INTO chat_work_tasks VALUES(-1001, 1, 100, NULL, 'saved body', 200);
                INSERT INTO chat_work_tasks VALUES(-1001, 2, 101, NULL, 'unsent body', NULL);
            """)
        store = MessageStore(path)
        await store.init()
        await store.init()
        self.assertEqual((await store.get_work_task(-1001, 100)).uploaded_message_id, 200)
        self.assertFalse(await store.claim_work_task_upload(-1001, 100))
        self.assertTrue(await store.claim_work_task_upload(-1001, 101))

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
        for pinned in (True, False):
            creator.create.return_value = WorkTaskResult(1, "upload_record_failed", pinned=pinned)
            with patch("tg_summary_bot.bot.reply_logged", new_callable=AsyncMock) as reply:
                await handler(self.message, command)
            text = reply.await_args.args[1]
            self.assertIn("Не удалось сохранить ID", text)
            self.assertIn("Повторная отправка", text)
            self.assertIn("и закреплена" if pinned else "не закреплена", text)

    async def test_manual_report_handler_is_independent_and_reports_common_rules(self):
        settings = SimpleNamespace(
            work_tasks_enabled=False, work_task_chat_ids=set(),
            work_reports_enabled=True, work_report_chat_ids={-1001}, allowed_chat_ids={-1001},
        )
        now = datetime.now(timezone.utc)
        worker = SimpleNamespace(
            clock=lambda: now,
            run_manual=AsyncMock(return_value=WorkReportRunResult(
                "insufficient_messages", messages=105, minimum=200,
            )),
        )
        dp = await create_dispatcher(
            settings, self.store, None, None, None, None, None, None, None, None, None,
            self.lock, None, work_report_worker=worker,
        )
        handler = next(h.callback for h in dp.message.handlers if h.callback.__name__ == "create_command")
        command = CommandObject(prefix="/", command="create", args="report")
        real_create_task = asyncio.create_task

        async def invoke():
            tasks = []

            def capture(coroutine, **kwargs):
                task = real_create_task(coroutine, **kwargs)
                tasks.append(task)
                return task

            with patch("tg_summary_bot.bot.asyncio.create_task", side_effect=capture):
                await handler(self.message, command)
                await asyncio.gather(*tasks)

        with patch("tg_summary_bot.bot.reply_logged", new_callable=AsyncMock) as reply:
            await invoke()
        worker.run_manual.assert_awaited_once_with(-1001, now)
        text = reply.await_args.args[1]
        self.assertIn("105 из 200", text)
        self.assertIn("плановая проверка сохранена", text)

        worker.run_manual.return_value = WorkReportRunResult("delivered", consumes_today=True)
        with patch("tg_summary_bot.bot.reply_logged", new_callable=AsyncMock) as reply:
            await invoke()
        self.assertIn("по таймеру сегодня запущен не будет", reply.await_args.args[1])

        settings.allowed_chat_ids = {-999}
        await invoke()
        self.assertEqual(worker.run_manual.await_count, 2)
        settings.allowed_chat_ids = {-1001}
        settings.work_reports_enabled = False
        await invoke()
        self.assertEqual(worker.run_manual.await_count, 2)

    async def test_manual_report_does_not_hold_chat_update_lock(self):
        settings = SimpleNamespace(
            work_tasks_enabled=False, work_task_chat_ids=set(),
            work_reports_enabled=True, work_report_chat_ids={-1001}, allowed_chat_ids={-1001},
        )
        now = datetime.now(timezone.utc)
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_report(chat_id, _now):
            started.set()
            await release.wait()
            return WorkReportRunResult("delivered", consumes_today=True)

        worker = SimpleNamespace(clock=lambda: now, run_manual=AsyncMock(side_effect=slow_report))
        dp = await create_dispatcher(
            settings, self.store, None, None, None, None, None, None, None, None, None,
            self.lock, None, work_report_worker=worker,
        )
        handler = next(h.callback for h in dp.message.handlers if h.callback.__name__ == "create_command")
        command = CommandObject(prefix="/", command="create", args="report")
        next_update_ran = asyncio.Event()

        async def process(_dispatcher, _bot, update, **_kwargs):
            if update.message.message_id == self.message.message_id:
                await handler(self.message, command)
            else:
                next_update_ran.set()

        first_update = SimpleNamespace(message=self.message, channel_post=None)
        second_message = SimpleNamespace(chat=self.message.chat, message_id=self.message.message_id + 1)
        second_update = SimpleNamespace(message=second_message, channel_post=None)
        transport = SimpleNamespace(id=1)
        real_create_task = asyncio.create_task
        background = []

        def capture(coroutine, **kwargs):
            task = real_create_task(coroutine, **kwargs)
            background.append(task)
            return task

        with patch.object(Dispatcher, "_process_update", new=process), \
             patch("tg_summary_bot.bot.reply_logged", new_callable=AsyncMock), \
             patch("tg_summary_bot.bot.asyncio.create_task", side_effect=capture):
            first = real_create_task(dp._process_update(transport, first_update))
            await asyncio.wait_for(first, 1)
            await asyncio.wait_for(started.wait(), 1)
            second = real_create_task(dp._process_update(transport, second_update))
            await asyncio.wait_for(second, 1)
            self.assertTrue(next_update_ran.is_set())
            self.assertFalse(release.is_set())
            release.set()
            await asyncio.gather(*background)
        await dp.emit_shutdown()

    async def test_manual_report_shutdown_cancels_background_task(self):
        settings = SimpleNamespace(
            work_tasks_enabled=False, work_task_chat_ids=set(),
            work_reports_enabled=True, work_report_chat_ids={-1001}, allowed_chat_ids={-1001},
        )
        now = datetime.now(timezone.utc)
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def slow_report(chat_id, _now):
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        worker = SimpleNamespace(clock=lambda: now, run_manual=AsyncMock(side_effect=slow_report))
        dp = await create_dispatcher(
            settings, self.store, None, None, None, None, None, None, None, None, None,
            self.lock, None, work_report_worker=worker,
        )
        handler = next(h.callback for h in dp.message.handlers if h.callback.__name__ == "create_command")
        command = CommandObject(prefix="/", command="create", args="report")
        real_create_task = asyncio.create_task
        background = []

        def capture(coroutine, **kwargs):
            task = real_create_task(coroutine, **kwargs)
            background.append(task)
            return task

        with patch("tg_summary_bot.bot.reply_logged", new_callable=AsyncMock), \
             patch("tg_summary_bot.bot.asyncio.create_task", side_effect=capture):
            await handler(self.message, command)
            await asyncio.wait_for(started.wait(), 1)
            await dp.emit_shutdown()
            await asyncio.gather(*background, return_exceptions=True)
        self.assertTrue(cancelled.is_set())
        self.assertTrue(all(task.done() for task in background))
