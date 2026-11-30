from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import aiosqlite
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest


_WORD = re.compile(r"[^\W_]+", re.UNICODE)
# Common Russian swear words and word forms. Full-token matching avoids counting
# ordinary words such as «хулиган», «застрахуй» and «рубля».
_SWEAR = re.compile(
    r"(?:"
    r"(?:ни|на|по|о|аху|оху)?ху(?:й(?:ня|ни|ню|ней|не|ло|ла)?|я|ю|ем|е|и|ёв\w*|есос\w*)"
    r"|(?:до|на|по|ни|о|а)ху[ея]\w*"
    r"|ху[её](?:во|вый|вая|вое|вые|вых|вого|вому|вую|вым)"
    r"|(?:рас|раз|у|за|на|от|по|до|про|вы|с|в|под)?пизд(?:а|ы|е|у|ой|ою|ец|юл\w*|обол\w*|[иёе]?[тлн]\w*|[её]ж\w*|юк\w*)"
    r"|(?:на|за|отъ?|пере|про|вы|до|у|подъ?|разъ?|съ?|въ?|по|объ?|о|при)?[её]б(?:ать(?:ся)?|ан\w*|а(?:л|ш|т|н|к)\w*|у(?:т|ч|щ)\w*|и(?:сь|те|л\w*)?|[её](?:т|м|шь)(?:ся)?|утся|ло|ля|лищ\w*|нул\w*|нут\w*|уч\w*)"
    r"|(?:разъ|отъ|съ|на|за|про|вы|до)[её]б(?:а|у|ом|е|ы|ов|ам|ами|ах)?"
    r"|[её]блан(?:а|у|ом|е|ы|ов|ам|ами|ах)?"
    r"|у[её]б(?:ок|к(?:а|у|ом|е|и|ов|ам|ами|ах))"
    r"|пид(?:о|а)р(?:а|у|ом|е|ы|ов|ам|ами|ах|ас(?:а|у|ом|е|ы|ов|ам|ами|ах)?)?"
    r"|бля(?:д(?:ь|и|ью|ям|ями|ей|ях|ск\w*|ин(?:а|ы|е|у|ой|ам|ами|ах))|ть|ха)?"
    r"|долбо[её]б(?:а|у|ом|е|ы|ов|ам|ами|ах)?"
    r"|сук(?:а|ой|ою|у)"
    r"|(?:вы|на|про|раз|за|от|пере|у|не)?муд(?:ак\w*|ил[аоуые])"
    r"|гандон(?:а|у|ом|е|ы|ов|ам|ами|ах)?"
    r"|засран(?:ец|ца|цу|цем|це|цы|цев|цам|цами|цах)"
    r"|ублюд(?:ок|ка|ку|ком|ке|ки|ков|кам|ками|ках)"
    r"|блин|ч[её]рт|капец|хрен|фигня|зараза"
    r")"
)


def swear_words(text: str) -> Counter[str]:
    words = _WORD.findall(unicodedata.normalize("NFC", text).casefold())
    return Counter(word for word in words if _SWEAR.fullmatch(word))


@dataclass(frozen=True)
class SwearRank:
    user_id: int
    name: str
    total: int
    words: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class Scoreboard:
    total: int
    participants: int
    revision: int
    published_revision: int
    message_id: int | None
    pinned: bool
    ranks: tuple[SwearRank, ...]

    def render(self, *, detailed: bool = False, personal: bool = False) -> str:
        title = "🌶 Словарик чата" if detailed else "🌶 Счётчик крепких слов"
        lines = [title, f"За всё время учёта: {self.total} слов · {self.participants} участников."]
        if not self.ranks:
            lines.append("У этого участника пока тихо." if personal else "Пока без крепких слов 🌱")
        for index, person in enumerate(self.ranks, start=1):
            prefix = "" if personal else f"{index}. "
            lines.append(f"{prefix}{person.name} — {person.total}")
            if person.words:
                words = ", ".join(
                    f"«{word if len(word) <= 32 else word[:31] + '…'}» ×{count}"
                    for word, count in person.words
                )
                lines.append(f"   Чаще всего: {words}")
        if detailed and not personal and self.ranks:
            lines.append("\nОтветь /swears на сообщение участника, чтобы открыть его словарик.")
        if not detailed:
            lines.append("\nПодробности: /swears")
        return "\n".join(lines)


class ProfanityStore:
    def __init__(self, path: Path, write_lock: asyncio.Lock) -> None:
        self.path = path
        self.write_lock = write_lock

    @staticmethod
    async def init(db: aiosqlite.Connection) -> None:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS profanity_seen (
                chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                PRIMARY KEY (chat_id, message_id)
            );
            CREATE TABLE IF NOT EXISTS profanity_people (
                chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, name TEXT NOT NULL, total INTEGER NOT NULL,
                PRIMARY KEY (chat_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS profanity_words (
                chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, word TEXT NOT NULL, total INTEGER NOT NULL,
                PRIMARY KEY (chat_id, user_id, word)
            );
            CREATE TABLE IF NOT EXISTS profanity_boards (
                chat_id INTEGER PRIMARY KEY, revision INTEGER NOT NULL,
                published_revision INTEGER NOT NULL DEFAULT 0,
                message_id INTEGER, pinned INTEGER NOT NULL DEFAULT 0
            );
        """)

    async def record(self, chat_id: int, message_id: int, user_id: int, name: str,
                     text: str) -> None:
        words = swear_words(text)
        if not words:
            return
        async with self.write_lock, aiosqlite.connect(self.path) as db:
            receipt = await db.execute("""INSERT OR IGNORE INTO profanity_seen VALUES (?, ?)""",
                                       (chat_id, message_id))
            if receipt.rowcount == 0:
                return
            await db.execute("""INSERT INTO profanity_people VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET name=excluded.name, total=total+excluded.total""",
                             (chat_id, user_id, " ".join(name.split())[:48], sum(words.values())))
            await db.executemany("""INSERT INTO profanity_words VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id, user_id, word) DO UPDATE SET total=total+excluded.total""",
                                 [(chat_id, user_id, word, count) for word, count in words.items()])
            await db.execute("""INSERT INTO profanity_boards (chat_id, revision) VALUES (?, 1)
                ON CONFLICT(chat_id) DO UPDATE SET revision=revision+1""", (chat_id,))
            await db.commit()

    async def scoreboard(self, chat_id: int, *, detailed: bool = False,
                         user_id: int | None = None) -> Scoreboard:
        async with aiosqlite.connect(self.path) as db:
            await db.execute("BEGIN")
            state = await db.execute_fetchall("""SELECT revision, published_revision, message_id, pinned
                FROM profanity_boards WHERE chat_id=?""", (chat_id,))
            [(total, participants)] = await db.execute_fetchall("""SELECT COALESCE(SUM(total),0), COUNT(*)
                FROM profanity_people WHERE chat_id=?""", (chat_id,))
            people = await db.execute_fetchall("""SELECT user_id, name, total FROM profanity_people
                WHERE chat_id=? AND (? IS NULL OR user_id=?)
                ORDER BY total DESC, user_id LIMIT 10""", (chat_id, user_id, user_id))
            ranks = []
            for participant, name, count in people:
                words = ()
                if detailed:
                    words = await db.execute_fetchall("""SELECT word, total FROM profanity_words
                        WHERE chat_id=? AND user_id=? ORDER BY total DESC, word LIMIT ?""",
                                                      (chat_id, participant, 12 if user_id is not None else 3))
                ranks.append(SwearRank(participant, name, count, tuple(words)))
        revision, published, message_id, pinned = state[0] if state else (0, 0, None, False)
        return Scoreboard(total, participants, revision, published, message_id, bool(pinned), tuple(ranks))

    async def published(self, chat_id: int, revision: int, message_id: int, *, pinned: bool) -> None:
        async with self.write_lock, aiosqlite.connect(self.path) as db:
            await db.execute("""UPDATE profanity_boards SET published_revision=?, message_id=?, pinned=?
                WHERE chat_id=?""", (revision, message_id, pinned, chat_id))
            await db.commit()


class ProfanityBoardWorker:
    def __init__(self, store: ProfanityStore, bot: Bot, chat_ids: set[int]) -> None:
        self.store = store
        self.bot = bot
        self.chat_ids = chat_ids
        self.pin_retry_at: dict[int, float] = {}
        self.pending_posts: dict[int, tuple[int, int]] = {}

    async def run(self) -> None:
        while True:
            for chat_id in sorted(self.chat_ids):
                try:
                    await self.refresh(chat_id)
                except Exception:
                    logging.warning("Profanity board refresh failed chat_id=%s", chat_id, exc_info=True)
            await asyncio.sleep(30)

    async def refresh(self, chat_id: int) -> None:
        if chat_id not in self.chat_ids:
            return
        # A confirmed Telegram send can outlive a failed SQLite commit.
        # Persist that receipt before deciding whether a new post is needed.
        if chat_id in self.pending_posts:
            await self._save_pending_post(chat_id)
        board = await self.store.scoreboard(chat_id)
        if not board.revision:
            return
        message_id, pinned = board.message_id, board.pinned
        if message_id is not None and board.revision != board.published_revision:
            try:
                await self.bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=board.render())
            except TelegramBadRequest as exc:
                if "message to edit not found" in str(exc).lower():
                    message_id = None
                elif "message is not modified" not in str(exc).lower():
                    raise
        if message_id is None:
            response = await self.bot.send_message(chat_id, board.render())
            message_id, pinned = response.message_id, False
            self.pin_retry_at.pop(chat_id, None)
            self.pending_posts[chat_id] = (board.revision, message_id)
            await self._save_pending_post(chat_id)
        elif board.revision != board.published_revision:
            await self.store.published(chat_id, board.revision, message_id, pinned=pinned)
        if not pinned and time.monotonic() >= self.pin_retry_at.get(chat_id, 0):
            try:
                await self.bot.pin_chat_message(chat_id=chat_id, message_id=message_id, disable_notification=True)
            except TelegramBadRequest as exc:
                error = str(exc).lower()
                if not any(reason in error for reason in ("not enough rights", "chat_admin_required", "can't pin")):
                    raise
                self.pin_retry_at[chat_id] = time.monotonic() + 600
                return
            await self.store.published(chat_id, board.revision, message_id, pinned=True)

    async def _save_pending_post(self, chat_id: int) -> None:
        revision, message_id = self.pending_posts[chat_id]
        await self.store.published(chat_id, revision, message_id, pinned=False)
        del self.pending_posts[chat_id]
