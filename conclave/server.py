import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from conclave import guard
from conclave.models import Author, CreateRoom, Decide, JoinRoom, Kind, Mode, Role, Say, UpdateSeat
from conclave.store import ROOM, Seat, Store

WEB = Path(__file__).parent / "web"


class Settings:
    def __init__(self) -> None:
        self.db_path = os.environ.get("CONCLAVE_DB", "conclave.db")
        self.max_consecutive = int(os.environ.get("CONCLAVE_MAX_CONSECUTIVE", "2"))
        self.agent_cooldown = float(os.environ.get("CONCLAVE_AGENT_COOLDOWN", "2"))
        self.public_url = os.environ.get("CONCLAVE_PUBLIC_URL", "http://127.0.0.1:8700")


class Hub:
    """Fans each new event out to the open sockets allowed to see it."""

    def __init__(self) -> None:
        self.rooms: dict[str, dict[WebSocket, str]] = {}

    def add(self, room_id: str, ws: WebSocket, seat_id: str) -> None:
        self.rooms.setdefault(room_id, {})[ws] = seat_id

    def remove(self, room_id: str, ws: WebSocket) -> None:
        self.rooms.get(room_id, {}).pop(ws, None)

    async def publish(self, event: dict[str, Any]) -> None:
        for ws, seat_id in list(self.rooms.get(event["room_id"], {}).items()):
            if event["visibility"] in (ROOM, seat_id):
                try:
                    await ws.send_json(event)
                except Exception:
                    self.remove(event["room_id"], ws)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    store = Store(settings.db_path)
    hub = Hub()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await store.open()
        yield
        await store.close()

    app = FastAPI(title="proxy-conclave", version="0.1.0", lifespan=lifespan)
    app.state.store, app.state.hub, app.state.settings = store, hub, settings

    async def emit(*args: Any, **kwargs: Any) -> dict[str, Any]:
        event = await store.add_event(*args, **kwargs)
        await hub.publish(event)
        return event

    async def caller(authorization: str = Header(default="")) -> tuple[Seat, Role]:
        token = authorization.removeprefix("Bearer ").strip()
        found = await store.seat_by_token(token) if token else None
        if not found:
            raise HTTPException(401, "missing or unknown seat token")
        return found

    def owner_only(role: Role) -> None:
        if role is not Role.OWNER:
            raise HTTPException(403, "only the seat's owner can do this")

    async def floor_check(seat: Seat) -> None:
        recent = await store.recent_room_messages(seat.room_id, settings.max_consecutive)
        mine = [m for m in recent if m["seat_id"] == seat.id and m["author"] == Author.PROXY]
        if recent and mine and recent[0] is mine[0] and time.time() - mine[0]["created_at"] < settings.agent_cooldown:
            raise HTTPException(429, f"cooldown: wait {settings.agent_cooldown:g}s between proxy messages")
        if len(recent) == settings.max_consecutive and len(mine) == settings.max_consecutive:
            raise HTTPException(429, "you have the floor too long: wait for someone else to speak")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(WEB / "index.html")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/rooms")
    async def create_room(body: CreateRoom) -> dict[str, str]:
        return {"id": await store.create_room(body.title)}

    @app.get("/rooms/{room_id}")
    async def get_room(room_id: str) -> dict[str, Any]:
        room = await store.get_room(room_id)
        if not room:
            raise HTTPException(404, "no such room")
        return {**room, "seats": [s.public() for s in await store.seats(room_id)]}

    @app.post("/rooms/{room_id}/seats")
    async def join(room_id: str, body: JoinRoom) -> dict[str, Any]:
        if not await store.get_room(room_id):
            raise HTTPException(404, "no such room")
        seat, owner_token, agent_token = await store.add_seat(room_id, body.name, body.mode, body.mandate)
        await emit(room_id, seat.id, Author.SYSTEM, Kind.JOIN, f"{seat.name} joined as {seat.mode}")
        return {
            "seat_id": seat.id,
            "owner_token": owner_token,
            "agent_token": agent_token,
            "mcp_config": {
                "mcpServers": {
                    "conclave": {
                        "command": "conclave",
                        "args": ["mcp"],
                        "env": {"CONCLAVE_URL": settings.public_url, "CONCLAVE_AGENT_TOKEN": agent_token},
                    }
                }
            },
        }

    @app.get("/me")
    async def me(who: tuple[Seat, Role] = Depends(caller)) -> dict[str, Any]:
        seat, role = who
        room = await store.get_room(seat.room_id)
        return {
            "room": room, "role": role, "seat": seat.public(), "mandate": seat.mandate.model_dump(),
            "seats": [s.public() for s in await store.seats(seat.room_id)],
        }

    @app.patch("/me")
    async def update_seat(body: UpdateSeat, who: tuple[Seat, Role] = Depends(caller)) -> dict[str, str]:
        seat, role = who
        owner_only(role)
        await store.update_seat(seat.id, body.mode, body.mandate)
        if body.mode is not None and body.mode != seat.mode:
            await emit(seat.room_id, seat.id, Author.SYSTEM, Kind.MODE_CHANGE, f"{seat.name} is now {body.mode}")
        if body.mandate is not None:
            await emit(seat.room_id, seat.id, Author.SYSTEM, Kind.NOTICE, "mandate updated", visibility=seat.id)
        return {"status": "ok"}

    @app.get("/events")
    async def events(after: int = 0, who: tuple[Seat, Role] = Depends(caller)) -> list[dict[str, Any]]:
        seat, _ = who
        return await store.events(seat.room_id, seat.id, after)

    @app.post("/say")
    async def say(body: Say, who: tuple[Seat, Role] = Depends(caller)) -> dict[str, Any]:
        seat, role = who
        if role is Role.OWNER:
            event = await emit(seat.room_id, seat.id, Author.HUMAN, Kind.MESSAGE, body.text)
            return {"status": "posted", "event": event}
        if seat.mode is Mode.HUMAN:
            raise HTTPException(403, "this seat is human-only: its agent may not act")
        if seat.mode is Mode.ADVISER:
            raise HTTPException(403, "advisers cannot speak in the room: use whisper to reach your owner")
        await floor_check(seat)
        verdict = guard.check(body.text, seat.mandate)
        if verdict.action == "block":
            await emit(seat.room_id, seat.id, Author.SYSTEM, Kind.NOTICE,
                       f"blocked a proxy message: {verdict.reason}", visibility=seat.id)
            raise HTTPException(403, f"blocked by mandate: {verdict.reason}")
        if verdict.action == "hold":
            approval_id = await store.add_approval(seat.room_id, seat.id, body.text, verdict.reason)
            await emit(seat.room_id, seat.id, Author.PROXY, Kind.APPROVAL_REQUEST, body.text,
                       visibility=seat.id, meta={"approval_id": approval_id, "reason": verdict.reason})
            return {"status": "held_for_owner", "approval_id": approval_id, "reason": verdict.reason}
        event = await emit(seat.room_id, seat.id, Author.PROXY, Kind.MESSAGE, body.text)
        return {"status": "posted", "event": event}

    @app.post("/whisper")
    async def whisper(body: Say, who: tuple[Seat, Role] = Depends(caller)) -> dict[str, Any]:
        seat, role = who
        if role is Role.AGENT and seat.mode is Mode.HUMAN:
            raise HTTPException(403, "this seat is human-only: its agent may not act")
        author = Author.HUMAN if role is Role.OWNER else Author(seat.mode.value)
        event = await emit(seat.room_id, seat.id, author, Kind.WHISPER, body.text, visibility=seat.id)
        return {"status": "sent", "event": event}

    @app.get("/approvals")
    async def approvals(status: str | None = Query("pending"), who: tuple[Seat, Role] = Depends(caller)):
        seat, _ = who
        return await store.approvals(seat.id, status)

    @app.post("/approvals/{approval_id}")
    async def decide(approval_id: str, body: Decide, who: tuple[Seat, Role] = Depends(caller)) -> dict[str, Any]:
        seat, role = who
        owner_only(role)
        approval = await store.resolve_approval(approval_id, seat.id, "approved" if body.approve else "rejected")
        if not approval:
            raise HTTPException(404, "no pending approval with that id on your seat")
        if not body.approve:
            await emit(seat.room_id, seat.id, Author.HUMAN, Kind.APPROVAL_DECISION,
                       f"rejected: {body.reason or 'no reason given'}", visibility=seat.id,
                       meta={"approval_id": approval_id, "approved": False})
            return {"status": "rejected"}
        text = body.text or approval["text"]
        event = await emit(seat.room_id, seat.id, Author.PROXY, Kind.MESSAGE, text,
                           meta={"approved_by_owner": True, "edited": text != approval["text"]})
        await emit(seat.room_id, seat.id, Author.HUMAN, Kind.APPROVAL_DECISION, "approved", visibility=seat.id,
                   meta={"approval_id": approval_id, "approved": True})
        return {"status": "posted", "event": event}

    @app.websocket("/ws")
    async def ws(socket: WebSocket, token: str = Query(...), after: int = 0) -> None:
        found = await store.seat_by_token(token)
        if not found:
            await socket.close(code=4401)
            return
        seat, _ = found
        await socket.accept()
        hub.add(seat.room_id, socket, seat.id)
        try:
            for event in await store.events(seat.room_id, seat.id, after):
                await socket.send_json(event)
            while True:
                await socket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            hub.remove(seat.room_id, socket)

    return app


app = create_app()
