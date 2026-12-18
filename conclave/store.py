import json
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any

import aiosqlite

from conclave.models import Author, Kind, Mandate, Mode, Role

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS seats (
    id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL REFERENCES rooms(id),
    name TEXT NOT NULL,
    mode TEXT NOT NULL,
    mandate TEXT NOT NULL,
    owner_token TEXT NOT NULL UNIQUE,
    agent_token TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id),
    seat_id TEXT,
    author TEXT NOT NULL,
    kind TEXT NOT NULL,
    visibility TEXT NOT NULL,
    text TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_room ON events(room_id, id);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL,
    seat_id TEXT NOT NULL,
    text TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS bridges (
    id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL REFERENCES rooms(id),
    seat_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    meeting_url TEXT NOT NULL,
    external_id TEXT NOT NULL,
    token TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL
);
"""

ROOM = "room"


@dataclass
class Seat:
    id: str
    room_id: str
    name: str
    mode: Mode
    mandate: Mandate

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "mode": self.mode}


class Store:
    def __init__(self, path: str):
        self.path = path
        self.db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self.db = await aiosqlite.connect(self.path)
        self.db.row_factory = aiosqlite.Row
        await self.db.executescript(SCHEMA)
        await self.db.commit()

    async def close(self) -> None:
        if self.db:
            await self.db.close()

    async def create_room(self, title: str) -> str:
        room_id = uuid.uuid4().hex[:12]
        await self.db.execute(
            "INSERT INTO rooms (id, title, created_at) VALUES (?, ?, ?)", (room_id, title, time.time())
        )
        await self.db.commit()
        return room_id

    async def get_room(self, room_id: str) -> dict[str, Any] | None:
        async with self.db.execute("SELECT id, title, created_at FROM rooms WHERE id = ?", (room_id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def add_seat(self, room_id: str, name: str, mode: Mode, mandate: Mandate) -> tuple[Seat, str, str]:
        seat = Seat(uuid.uuid4().hex[:12], room_id, name, mode, mandate)
        owner_token, agent_token = "own_" + secrets.token_urlsafe(24), "agt_" + secrets.token_urlsafe(24)
        await self.db.execute(
            "INSERT INTO seats (id, room_id, name, mode, mandate, owner_token, agent_token, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (seat.id, room_id, name, mode, mandate.model_dump_json(), owner_token, agent_token, time.time()),
        )
        await self.db.commit()
        return seat, owner_token, agent_token

    @staticmethod
    def _seat(row) -> Seat:
        return Seat(row["id"], row["room_id"], row["name"], Mode(row["mode"]), Mandate.model_validate_json(row["mandate"]))

    async def seats(self, room_id: str) -> list[Seat]:
        async with self.db.execute("SELECT * FROM seats WHERE room_id = ? ORDER BY created_at", (room_id,)) as cur:
            return [self._seat(r) for r in await cur.fetchall()]

    async def seat_by_token(self, token: str) -> tuple[Seat, Role] | None:
        async with self.db.execute(
            "SELECT * FROM seats WHERE owner_token = ? OR agent_token = ?", (token, token)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        return self._seat(row), Role.OWNER if row["owner_token"] == token else Role.AGENT

    async def update_seat(self, seat_id: str, mode: Mode | None, mandate: Mandate | None) -> None:
        if mode is not None:
            await self.db.execute("UPDATE seats SET mode = ? WHERE id = ?", (mode, seat_id))
        if mandate is not None:
            await self.db.execute("UPDATE seats SET mandate = ? WHERE id = ?", (mandate.model_dump_json(), seat_id))
        await self.db.commit()

    async def add_event(
        self,
        room_id: str,
        seat_id: str | None,
        author: Author,
        kind: Kind,
        text: str,
        visibility: str = ROOM,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        cur = await self.db.execute(
            "INSERT INTO events (room_id, seat_id, author, kind, visibility, text, meta, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (room_id, seat_id, author, kind, visibility, text, json.dumps(meta or {}), now),
        )
        await self.db.commit()
        return {
            "id": cur.lastrowid, "room_id": room_id, "seat_id": seat_id, "author": str(author),
            "kind": str(kind), "visibility": visibility, "text": text, "meta": meta or {}, "created_at": now,
        }

    async def events(self, room_id: str, viewer_seat_id: str, after: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM events WHERE room_id = ? AND id > ? AND (visibility = ? OR visibility = ?) "
            "ORDER BY id LIMIT ?",
            (room_id, after, ROOM, viewer_seat_id, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [{**dict(r), "meta": json.loads(r["meta"])} for r in rows]

    async def recent_room_messages(self, room_id: str, n: int) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT seat_id, author, created_at FROM events WHERE room_id = ? AND visibility = ? AND kind = ? "
            "ORDER BY id DESC LIMIT ?",
            (room_id, ROOM, Kind.MESSAGE, n),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def add_approval(self, room_id: str, seat_id: str, text: str, reason: str) -> str:
        approval_id = uuid.uuid4().hex[:10]
        await self.db.execute(
            "INSERT INTO approvals (id, room_id, seat_id, text, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (approval_id, room_id, seat_id, text, reason, time.time()),
        )
        await self.db.commit()
        return approval_id

    async def approvals(self, seat_id: str, status: str | None = "pending") -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM approvals WHERE seat_id = ?", [seat_id]
        if status:
            sql, args = sql + " AND status = ?", args + [status]
        async with self.db.execute(sql + " ORDER BY created_at", args) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def resolve_approval(self, approval_id: str, seat_id: str, status: str) -> dict[str, Any] | None:
        cur = await self.db.execute(
            "UPDATE approvals SET status = ? WHERE id = ? AND seat_id = ? AND status = 'pending'",
            (status, approval_id, seat_id),
        )
        await self.db.commit()
        if cur.rowcount == 0:
            return None
        async with self.db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)) as c:
            return dict(await c.fetchone())

    async def add_bridge(self, room_id: str, seat_id: str, provider: str, meeting_url: str,
                         external_id: str, token: str, bridge_id: str) -> None:
        await self.db.execute(
            "INSERT INTO bridges (id, room_id, seat_id, provider, meeting_url, external_id, token, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (bridge_id, room_id, seat_id, provider, meeting_url, external_id, token, time.time()),
        )
        await self.db.commit()

    async def bridge(self, bridge_id: str) -> dict[str, Any] | None:
        async with self.db.execute("SELECT * FROM bridges WHERE id = ?", (bridge_id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def active_bridges(self, room_id: str) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM bridges WHERE room_id = ? AND status = 'active' ORDER BY created_at", (room_id,)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def end_bridge(self, bridge_id: str) -> None:
        await self.db.execute("UPDATE bridges SET status = 'ended' WHERE id = ?", (bridge_id,))
        await self.db.commit()
