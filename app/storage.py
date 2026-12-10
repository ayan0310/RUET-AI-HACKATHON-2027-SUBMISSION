"""SQLite locally, PostgreSQL in deployment. Every processed event commits once."""
import asyncio
import json
import sqlite3
from pathlib import Path


class SQLiteStorage:
    def __init__(self, path="data/night-watch.sqlite3"):
        self.path = path
        self.db = None
        self.lock = asyncio.Lock()

    async def open(self):
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, revision INTEGER NOT NULL, snapshot TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS compilations (key TEXT PRIMARY KEY, body TEXT NOT NULL)")
        self.db.commit()

    async def close(self):
        if self.db is not None:
            self.db.close()

    async def load(self, session_id):
        async with self.lock:
            row = self.db.execute("SELECT snapshot FROM sessions WHERE id=?", (session_id,)).fetchone()
            return json.loads(row[0]) if row else None

    async def save(self, state, expected_revision):
        async with self.lock:
            body = json.dumps(state, ensure_ascii=False)
            with self.db:
                row = self.db.execute("SELECT revision FROM sessions WHERE id=?", (state["session_id"],)).fetchone()
                if row is None:
                    if expected_revision != 0:
                        raise RuntimeError("Session revision conflict")
                    self.db.execute("INSERT INTO sessions VALUES (?,?,?)", (state["session_id"], state["revision"], body))
                elif row[0] != expected_revision:
                    raise RuntimeError("Session revision conflict")
                else:
                    self.db.execute("UPDATE sessions SET revision=?,snapshot=? WHERE id=?",
                                    (state["revision"], body, state["session_id"]))

    async def get_compilation(self, key):
        async with self.lock:
            row = self.db.execute("SELECT body FROM compilations WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

    async def put_compilation(self, key, body):
        async with self.lock:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO compilations VALUES (?,?)", (key, json.dumps(body, ensure_ascii=False)))


class PostgresStorage:
    def __init__(self, url):
        self.url = url
        self.pool = None

    async def open(self):
        import asyncpg
        self.pool = await asyncpg.create_pool(self.url, min_size=1, max_size=5, command_timeout=3)
        async with self.pool.acquire() as conn:
            await conn.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, revision BIGINT NOT NULL, snapshot JSONB NOT NULL)")
            await conn.execute("CREATE TABLE IF NOT EXISTS compilations (key TEXT PRIMARY KEY, body JSONB NOT NULL)")

    async def close(self):
        if self.pool:
            await self.pool.close()

    async def load(self, session_id):
        value = await self.pool.fetchval("SELECT snapshot FROM sessions WHERE id=$1", session_id)
        return json.loads(value) if value else None

    async def save(self, state, expected_revision):
        if expected_revision == 0:
            result = await self.pool.fetchval("""
                INSERT INTO sessions (id, revision, snapshot) VALUES ($1,$2,$3::jsonb)
                ON CONFLICT (id) DO NOTHING RETURNING revision
                """, state["session_id"], state["revision"], json.dumps(state, ensure_ascii=False))
        else:
            result = await self.pool.fetchval("""
                UPDATE sessions SET revision=$2,snapshot=$3::jsonb
                WHERE id=$1 AND revision=$4 RETURNING revision
                """, state["session_id"], state["revision"], json.dumps(state, ensure_ascii=False), expected_revision)
        if result is None:
            raise RuntimeError("Session revision conflict")

    async def get_compilation(self, key):
        value = await self.pool.fetchval("SELECT body FROM compilations WHERE key=$1", key)
        return json.loads(value) if value else None

    async def put_compilation(self, key, body):
        await self.pool.execute("INSERT INTO compilations VALUES ($1,$2::jsonb) ON CONFLICT DO NOTHING",
                                key, json.dumps(body, ensure_ascii=False))
