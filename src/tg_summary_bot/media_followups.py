"""Durable recognition results, discussion turns, and their Telegram delivery IDs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

import aiosqlite

TEXT_SOURCE_KIND = "Текст сообщения"


@dataclass(frozen=True)
class DiscussionContext:
    result_id: int
    parent_id: int
    kind: str
    content: str
    turns: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class DiscussionPost:
    kind: str
    content: str
    source_id: int | None = None
    parent: DiscussionContext | None = None
    question: str | None = None


class MediaFollowups:
    def __init__(self, path: Path, write_lock: asyncio.Lock):
        self.path = path
        self.write_lock = write_lock

    @staticmethod
    async def init(db: aiosqlite.Connection) -> None:
        await db.execute("""CREATE TABLE IF NOT EXISTS media_discussion_posts (
            chat_id INTEGER NOT NULL, topic_id INTEGER NOT NULL, post_id INTEGER NOT NULL,
            result_id INTEGER NOT NULL, parent_id INTEGER, source_id INTEGER,
            kind TEXT NOT NULL, question TEXT, content TEXT NOT NULL,
            PRIMARY KEY(chat_id, post_id))""")
        await db.execute("""CREATE INDEX IF NOT EXISTS media_discussion_sources
            ON media_discussion_posts(chat_id, topic_id, source_id, post_id)""")
        await db.execute("""CREATE TABLE IF NOT EXISTS media_discussion_parts (
            chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, post_id INTEGER NOT NULL,
            PRIMARY KEY(chat_id, message_id))""")

    async def record_part(self, chat_id: int, topic_id: int, post_id: int, message_id: int | None,
                          post: DiscussionPost, *, formatted: bool = False) -> None:
        # post_id is the first delivered part. Commit its contents and each link
        # together, even when a previous part's SQLite write failed.
        async with self.write_lock, aiosqlite.connect(self.path) as db:
            await db.execute("""INSERT INTO media_discussion_posts
                (chat_id, topic_id, post_id, result_id, parent_id, source_id, kind, question, content)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, post_id) DO NOTHING""", (
                chat_id, topic_id, post_id, post.parent.result_id if post.parent else post_id,
                post.parent.parent_id if post.parent else None, post.source_id, post.kind,
                post.question, post.content,
            ))
            if formatted:
                await db.execute("""UPDATE media_discussion_posts SET content=?
                    WHERE chat_id=? AND topic_id=? AND post_id=?""",
                                 (post.content, chat_id, topic_id, post_id))
            if message_id is not None:
                await db.execute("""INSERT OR IGNORE INTO media_discussion_parts
                    (chat_id, message_id, post_id) VALUES (?, ?, ?)""", (chat_id, message_id, post_id))
            await db.commit()

    async def resolve(self, chat_id: int, topic_id: int, message_id: int, *,
                      delivered: bool, sender_id: int | None, video_note: bool = False) -> DiscussionContext | None:
        """Bot replies resolve by delivery ID; originals select their newest result."""
        scope = (chat_id, topic_id)
        async with aiosqlite.connect(self.path) as db:
            rows = []
            if delivered:
                rows = await db.execute_fetchall("""SELECT post_id, result_id FROM media_discussion_posts
                    WHERE chat_id=? AND topic_id=? AND post_id=(
                        SELECT post_id FROM media_discussion_parts WHERE chat_id=? AND message_id=?)""",
                                                 (*scope, chat_id, message_id))
            if not rows:
                rows = await db.execute_fetchall("""SELECT post_id, result_id FROM media_discussion_posts
                    WHERE chat_id=? AND topic_id=? AND source_id=? AND kind<>?
                    ORDER BY post_id DESC LIMIT 1""", (*scope, message_id, TEXT_SOURCE_KIND))
            if not rows:
                # Recover only typed rows at the exact selected Telegram ID.
                # Auto video notes used the original, manual video used a command.
                legacy = await db.execute_fetchall("""SELECT kind, text FROM messages
                    WHERE chat_id=? AND COALESCE(message_thread_id, 0)=? AND message_id=?
                    AND sender_id=? AND ((? AND origin='generated' AND kind IN
                      ('image_recognition','video_recognition','youtube_recognition','wiki_result'))
                      OR (NOT ? AND ((origin='incoming' AND kind='voice_transcript')
                        OR (origin='generated' AND kind='wiki_result')
                        OR (? AND origin='generated' AND kind='video_recognition'))))""",
                    (*scope, message_id, sender_id, delivered, delivered, video_note))
                if not legacy:
                    return None
                kind, content = legacy[0]
                # Snapshot the legacy row so descendants never depend on the
                # mutable history row. Negative IDs cannot collide with Telegram.
                post_id = -message_id
                post = DiscussionPost(kind, content, source_id=None if delivered else message_id)
                await self.record_part(chat_id, topic_id, post_id, message_id if delivered else None, post)
                rows = [(post_id, post_id)]

            parent_id, result_id = rows[0]
            [(kind, content)] = await db.execute_fetchall("""SELECT kind, content
                FROM media_discussion_posts WHERE chat_id=? AND topic_id=? AND post_id=?""",
                                                          (*scope, result_id))
            turns = await db.execute_fetchall("""WITH RECURSIVE ancestors(id, depth) AS (
                VALUES (?, 0) UNION ALL
                SELECT p.parent_id, a.depth+1 FROM ancestors a JOIN media_discussion_posts p
                ON p.chat_id=? AND p.topic_id=? AND p.post_id=a.id AND p.result_id=?
                WHERE a.depth<5 AND p.parent_id IS NOT NULL)
                SELECT substr(question,1,500), substr(content,1,1500)
                FROM ancestors a JOIN media_discussion_posts p ON p.post_id=a.id
                WHERE p.chat_id=? AND p.topic_id=? AND p.result_id=? AND question IS NOT NULL
                ORDER BY depth DESC""", (parent_id, *scope, result_id, *scope, result_id))
            return DiscussionContext(result_id, parent_id, kind, content, tuple(turns))

    async def snapshot_text(self, chat_id: int, topic_id: int, request_id: int, source_id: int,
                            text: str) -> DiscussionContext:
        # A request fixes the text visible at the time. A later edit to the
        # original must not change earlier branches.
        await self.record_part(chat_id, topic_id, request_id, None,
                               DiscussionPost(TEXT_SOURCE_KIND, text, source_id=source_id))
        return DiscussionContext(request_id, request_id, TEXT_SOURCE_KIND, text, ())
