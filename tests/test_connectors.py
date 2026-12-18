import asyncio
import base64
import hashlib
import hmac
import json
import time

import httpx
import pytest

from conclave.connectors.base import MARKER, Connector, Inbound
from conclave.connectors.recall import RecallConnector
from conclave.server import Settings, create_app


class FakeConnector(Connector):
    name = "fake"

    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.joined: list[tuple[str, str]] = []
        self.left: list[str] = []

    async def join(self, meeting_url, bot_name, webhook_url):
        self.joined.append((meeting_url, webhook_url))
        return "bot-1"

    async def send_chat(self, external_id, text):
        self.sent.append((external_id, text))

    async def leave(self, external_id):
        self.left.append(external_id)

    def verify(self, headers, body):
        return True

    def parse(self, payload):
        return Inbound(payload["bot"], payload["kind"], payload["speaker"], payload["text"])


@pytest.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CONCLAVE_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("CONCLAVE_AGENT_COOLDOWN", "0")
    fake = FakeConnector()
    app = create_app(Settings(), connectors={"fake": lambda: fake})
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield c, fake


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def setup_bridge(client):
    room = (await client.post("/rooms", json={"title": "t"})).json()["id"]
    a = (await client.post(f"/rooms/{room}/seats", json={"name": "Asha", "mode": "proxy"})).json()
    r = await client.post("/bridges", json={"provider": "fake", "meeting_url": "https://meet.google.com/abc-defg-hij"},
                          headers=auth(a["owner_token"]))
    assert r.status_code == 200, r.text
    return a, r.json()["bridge_id"]


async def test_only_owner_can_connect_a_call(env):
    client, _ = env
    room = (await client.post("/rooms", json={"title": "t"})).json()["id"]
    a = (await client.post(f"/rooms/{room}/seats", json={"name": "A", "mode": "proxy"})).json()
    r = await client.post("/bridges", json={"provider": "fake", "meeting_url": "https://zoom.us/j/1"},
                          headers=auth(a["agent_token"]))
    assert r.status_code == 403


async def test_call_speech_comes_into_the_room(env):
    client, fake = env
    a, bridge_id = await setup_bridge(client)
    webhook = fake.joined[0][1]
    assert webhook.startswith("http://127.0.0.1:8700/connectors/fake/webhook/?bridge=")
    path = webhook.removeprefix("http://127.0.0.1:8700")
    r = await client.post(path, json={"bot": "bot-1", "kind": "transcript", "speaker": "Ravi", "text": "What's the timeline?"})
    assert r.status_code == 200
    events = (await client.get("/events", headers=auth(a["agent_token"]))).json()
    ext = [e for e in events if e["author"] == "external"]
    assert ext[0]["text"] == "What's the timeline?" and ext[0]["meta"]["speaker"] == "Ravi"
    assert fake.sent == []


async def test_bad_token_and_wrong_bot_are_rejected(env):
    client, fake = env
    a, bridge_id = await setup_bridge(client)
    bad = await client.post(f"/connectors/fake/webhook/?bridge={bridge_id}&token=nope",
                            json={"bot": "bot-1", "kind": "chat", "speaker": "x", "text": "hi"})
    assert bad.status_code == 401
    path = fake.joined[0][1].removeprefix("http://127.0.0.1:8700")
    await client.post(path, json={"bot": "other-bot", "kind": "chat", "speaker": "x", "text": "spoofed"})
    texts = [e["text"] for e in (await client.get("/events", headers=auth(a["owner_token"]))).json()]
    assert "spoofed" not in texts


async def test_room_messages_go_to_call_chat_labelled(env):
    client, fake = env
    a, _ = await setup_bridge(client)
    await client.post("/say", json={"text": "Shall we start?"}, headers=auth(a["agent_token"]))
    await client.post("/whisper", json={"text": "private"}, headers=auth(a["agent_token"]))
    await asyncio.sleep(0.05)
    assert fake.sent == [("bot-1", f"{MARKER} agent for Asha: Shall we start?")]


async def test_held_message_reaches_call_only_after_approval(env):
    client, fake = env
    a, _ = await setup_bridge(client)
    r = await client.post("/say", json={"text": "We agree to $40k"}, headers=auth(a["agent_token"]))
    await asyncio.sleep(0.05)
    assert fake.sent == []
    await client.post(f"/approvals/{r.json()['approval_id']}", json={"approve": True}, headers=auth(a["owner_token"]))
    await asyncio.sleep(0.05)
    assert len(fake.sent) == 1


async def test_disconnect_leaves_and_stops_relay(env):
    client, fake = env
    a, bridge_id = await setup_bridge(client)
    assert (await client.delete(f"/bridges/{bridge_id}", headers=auth(a["owner_token"]))).status_code == 200
    assert fake.left == ["bot-1"]
    await client.post("/say", json={"text": "anyone?"}, headers=auth(a["owner_token"]))
    await asyncio.sleep(0.05)
    assert fake.sent == []


async def test_recall_request_shapes():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.headers["authorization"],
                     json.loads(request.content) if request.content else None))
        return httpx.Response(201, json={"id": "b-9"})

    rc = RecallConnector(api_key="k", region="eu-central-1", webhook_secret="", transport=httpx.MockTransport(handler))
    assert await rc.join("https://meet.google.com/x", "conclave · A", "https://h/w/?bridge=1&token=t") == "b-9"
    await rc.send_chat("b-9", "hello")
    await rc.leave("b-9")
    create, chat, leave = seen
    assert create[1] == "https://eu-central-1.recall.ai/api/v1/bot/" and create[2] == "Token k"
    assert create[3]["recording_config"]["realtime_endpoints"][0]["events"] == [
        "transcript.data", "participant_events.chat_message"]
    assert chat[1].endswith("/bot/b-9/send_chat_message/") and chat[3] == {"to": "everyone", "message": "hello"}
    assert leave[1].endswith("/bot/b-9/leave_call/")


def test_recall_parse():
    rc = RecallConnector(api_key="k", webhook_secret="")
    transcript = {"event": "transcript.data", "data": {"bot": {"id": "b"}, "data": {
        "participant": {"name": "Ravi"}, "words": [{"text": "Hello"}, {"text": "there"}]}}}
    assert rc.parse(transcript) == Inbound("b", "transcript", "Ravi", "Hello there")
    chat = {"event": "participant_events.chat_message", "data": {"bot": {"id": "b"}, "data": {
        "participant": {"name": "Ravi"}, "data": {"text": "link?", "to": "everyone"}}}}
    assert rc.parse(chat) == Inbound("b", "chat", "Ravi", "link?")
    echo = {"event": "participant_events.chat_message", "data": {"bot": {"id": "b"}, "data": {
        "participant": {"name": "conclave"}, "data": {"text": f"{MARKER} A: hi"}}}}
    assert rc.parse(echo) is None
    assert rc.parse({"event": "participant_events.join", "data": {}}) is None


def test_recall_signature():
    key = b"0123456789abcdef0123456789abcdef"
    rc = RecallConnector(api_key="k", webhook_secret="whsec_" + base64.b64encode(key).decode())
    body, msg_id, stamp = b'{"event":"x"}', "msg_1", str(int(time.time()))
    sig = base64.b64encode(hmac.new(key, f"{msg_id}.{stamp}.".encode() + body, hashlib.sha256).digest()).decode()
    good = {"webhook-id": msg_id, "webhook-timestamp": stamp, "webhook-signature": f"v1,{sig}"}
    assert rc.verify(good, body)
    assert not rc.verify(good, b'{"event":"tampered"}')
    assert not rc.verify({**good, "webhook-timestamp": str(int(time.time()) - 3600)}, body)
