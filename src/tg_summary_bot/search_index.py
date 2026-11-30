"""SQLite candidate retrieval across all saved history, without model work."""

from __future__ import annotations

import re
import time
from datetime import datetime

import aiosqlite


STOP_WORDS = frozenset("найди найти поищи отыщи разыщи ищи выполни сделай проведи запусти поиск сообщение сообщения сообщением где я мои мой мне мы ты он она это что как когда про для по на в с и или было был была говорил писал рассказывал давал пожалуйста".split())


def terms(text: str) -> list[str]:
    words = re.findall(r"[^\W_]+", text.casefold().replace("ё", "е"))
    return list(dict.fromkeys(w for w in words if w not in STOP_WORDS and len(w) >= 2))[:12]


def prefix(word: str) -> str:
    # Broad candidate recall only; the model must still judge relevance.
    return word[:-2] if len(word) >= 6 and re.fullmatch(r"[а-я]+", word) else word


async def init_search_index(db: aiosqlite.Connection) -> bool:
    await db.execute("""CREATE INDEX IF NOT EXISTS idx_messages_search_replies
        ON messages(chat_id, reply_to_message_id, message_id) WHERE reply_to_message_id IS NOT NULL""")
    trigger_names = ('messages_search_insert', 'messages_search_delete', 'messages_search_update')
    await db.execute('SAVEPOINT search_index_init')
    try:
        await db.execute('CREATE VIRTUAL TABLE temp.search_fts_probe USING fts5(text)')
    except aiosqlite.OperationalError as exc:
        if 'no such module: fts5' not in str(exc).lower():
            raise
        # Missing triggers are the durable rebuild marker. Do not touch the
        # inaccessible virtual table on this SQLite build.
        for name in trigger_names:
            await db.execute(f'DROP TRIGGER IF EXISTS {name}')
        await db.execute('RELEASE search_index_init')
        return False
    await db.execute('DROP TABLE temp.search_fts_probe')
    async with db.execute("""SELECT count(*) FROM sqlite_master
            WHERE (type='trigger' AND name IN (?,?,?)) OR (type='table' AND name='messages_search_fts')""",
            trigger_names) as cursor:
        schema_count, = await cursor.fetchone()
    await db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS messages_search_fts USING fts5(text, tokenize='unicode61')")
    for name, event, body in (
        ('insert', 'AFTER INSERT', "INSERT INTO messages_search_fts(rowid,text) VALUES(new.rowid,replace(replace(new.text,'ё','е'),'Ё','Е'));"),
        ('delete', 'AFTER DELETE', "DELETE FROM messages_search_fts WHERE rowid=old.rowid;"),
        ('update', 'AFTER UPDATE', "DELETE FROM messages_search_fts WHERE rowid=old.rowid; INSERT INTO messages_search_fts(rowid,text) VALUES(new.rowid,replace(replace(new.text,'ё','е'),'Ё','Е'));"),
    ):
        await db.execute(f"CREATE TRIGGER IF NOT EXISTS messages_search_{name} {event} ON messages BEGIN {body} END")
    if schema_count != 4:
        await db.execute("DELETE FROM messages_search_fts")
        await db.execute("INSERT INTO messages_search_fts(rowid,text) SELECT rowid,replace(replace(text,'ё','е'),'Ё','Е') FROM messages")
    await db.execute('RELEASE search_index_init')
    return True


async def retrieve_candidates(
    db: aiosqlite.Connection, *, fts: bool, chat_id: int, before_id: int,
    queries: list[str], sender_id: int | None, since: datetime | None, limit: int = 30,
) -> list[dict]:
    if not 1 <= limit <= 30 or not 1 <= len(queries) <= 7:
        raise ValueError('invalid candidate search bounds')
    groups = list(dict.fromkeys(tuple(prefix(w) for w in terms(q)) for q in queries))
    groups = [g for g in groups if g]
    if not groups:
        return []
    deadline = time.monotonic() + 10
    await db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
    def scope(alias: str) -> str:
        return f"""{alias}.chat_id=? AND {alias}.message_id<? AND (? IS NULL OR {alias}.created_at>=?)
            AND ({alias}.origin='legacy' OR ({alias}.origin='incoming'
            AND {alias}.kind IN ('text','caption','voice_transcript')))"""

    cutoff = since.isoformat() if since else None
    bounds = (chat_id, before_id, cutoff, cutoff)
    selectable = scope('m')
    params = bounds
    if sender_id is not None:
        selectable += ' AND m.sender_id=?'
        params += (sender_id,)
    # A different author's question is lookup-only. Require an eligible reply
    # from this user before letting that question compete for an anchor slot.
    parent_scope = f"""{scope('m')} AND m.sender_id IS NOT ? AND EXISTS (
        SELECT 1 FROM messages r WHERE r.reply_to_message_id=m.message_id
        AND {scope('r')} AND r.sender_id=?)"""
    parent_scores: dict[int, float] = {}
    scores: dict[int, float] = {}
    sources: dict[int, dict] = {}
    original_words = terms(queries[0])
    original = tuple(prefix(w) for w in original_words)
    normalized = queries[0].casefold().replace('ё', 'е')
    literals = [normalized, *re.findall(r'["«]([^"»]+)["»]', normalized)]
    phrases = {' ' + ' '.join(words) + ' ' for value in literals
               if (words := re.findall(r'[^\W_]+', value))}
    identifiers = {w for w in original_words if any(c.isdigit() for c in w)}
    protected: list[int] = []
    for group in groups:
        def score(text: str) -> int:
            words = re.findall(r'[^\W_]+', text.casefold().replace('ё', 'е'))
            coverage = sum(any(w.startswith(term) for w in words) for term in group)
            if group == original and coverage:
                # Outrank prefix-only matches (E74210 is not the code E7421).
                coverage += 32 * len(identifiers.intersection(words))
                joined = ' ' + ' '.join(words) + ' '
                coverage += 16 * any(phrase in joined for phrase in phrases)
            return coverage

        await db.create_function('search_candidate_score', 1, score)
        async def ranked(where: str, bindings: tuple, count: int, columns: str):
            if fts:
                match = ' OR '.join(f'"{word}"*' for word in group)
                sql = f"""SELECT {columns} FROM messages_search_fts JOIN messages m ON m.rowid=messages_search_fts.rowid
                    WHERE messages_search_fts MATCH ? AND {where}
                    ORDER BY search_candidate_score(m.text) DESC, bm25(messages_search_fts), m.message_id DESC LIMIT ?"""
                bindings = (match, *bindings)
            else:
                sql = f"""SELECT {columns} FROM messages m WHERE {where} AND search_candidate_score(m.text)>0
                    ORDER BY search_candidate_score(m.text) DESC,m.message_id DESC LIMIT ?"""
            async with db.execute(sql, (*bindings, count)) as cursor:
                return await cursor.fetchall()

        rows = await ranked(selectable, params, limit, 'm.*')
        for rank, row in enumerate(rows):
            mid = row['message_id']
            sources[mid] = dict(row)
            scores[mid] = scores.get(mid, 0) + 1 / (30 + rank)
            if group == original and rank < 5:
                protected.append(mid)
        if sender_id is not None:
            parents = await ranked(parent_scope, (*bounds, sender_id, *bounds, sender_id), 5, 'm.message_id')
            for rank, (mid,) in enumerate(parents):
                parent_scores[mid] = parent_scores.get(mid, 0) + 1 / (30 + rank)
    lexical = list(dict.fromkeys([*protected, *sorted(scores, key=lambda mid: (-scores[mid], -mid))]))
    # A short reply (e.g. just a URL) may share no terms with the query.
    # Share five reply slots between anchors; keep the same scope and total budget.
    anchors = lexical[:min(5, limit)]
    reply_lists = []
    parents = sorted(parent_scores, key=lambda mid: (-parent_scores[mid], -mid))[:5]
    for mid in [*parents, *anchors]:
        async with db.execute(f"""SELECT m.* FROM messages m WHERE {selectable}
                AND m.reply_to_message_id=? ORDER BY m.message_id LIMIT 3""", (*params, mid)) as cursor:
            replies = []
            for row in await cursor.fetchall():
                reply = row['message_id']
                if reply not in anchors:
                    sources[reply] = dict(row)
                    replies.append(reply)
            reply_lists.append(replies)
    promoted = [replies[i] for i in range(3) for replies in reply_lists if i < len(replies)][:5]
    ordered = dict.fromkeys([*anchors, *promoted, *lexical])
    return [sources[mid] for mid in list(ordered)[:limit]]
