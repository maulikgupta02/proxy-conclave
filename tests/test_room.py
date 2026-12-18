import httpx
import pytest

from conclave.server import Settings, create_app


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CONCLAVE_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("CONCLAVE_AGENT_COOLDOWN", "0")
    app = create_app(Settings())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield c


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def seat(client, room, name, mode, **mandate):
    r = await client.post(f"/rooms/{room}/seats", json={"name": name, "mode": mode, "mandate": mandate})
    assert r.status_code == 200
    return r.json()


async def new_room(client):
    return (await client.post("/rooms", json={"title": "t"})).json()["id"]


async def room_texts(client, token):
    return [e["text"] for e in (await client.get("/events", headers=auth(token))).json() if e["visibility"] == "room"]


async def test_adviser_cannot_speak_but_can_whisper_privately(client):
    room = await new_room(client)
    a = await seat(client, room, "A", "adviser")
    b = await seat(client, room, "B", "human")
    r = await client.post("/say", json={"text": "hi"}, headers=auth(a["agent_token"]))
    assert r.status_code == 403
    r = await client.post("/whisper", json={"text": "they are bluffing"}, headers=auth(a["agent_token"]))
    assert r.status_code == 200
    seen_by_a = [e["text"] for e in (await client.get("/events", headers=auth(a["owner_token"]))).json()]
    seen_by_b = [e["text"] for e in (await client.get("/events", headers=auth(b["owner_token"]))).json()]
    assert "they are bluffing" in seen_by_a
    assert "they are bluffing" not in seen_by_b


async def test_human_seat_agent_is_locked_out(client):
    room = await new_room(client)
    a = await seat(client, room, "A", "human")
    assert (await client.post("/say", json={"text": "x"}, headers=auth(a["agent_token"]))).status_code == 403
    assert (await client.post("/whisper", json={"text": "x"}, headers=auth(a["agent_token"]))).status_code == 403


async def test_proxy_posts_plain_message(client):
    room = await new_room(client)
    a = await seat(client, room, "A", "proxy")
    r = await client.post("/say", json={"text": "Shall we start with scope?"}, headers=auth(a["agent_token"]))
    assert r.json()["status"] == "posted"
    assert r.json()["event"]["author"] == "proxy"


async def test_never_disclose_is_blocked(client):
    room = await new_room(client)
    a = await seat(client, room, "A", "proxy", never_disclose=["Project Falcon"])
    r = await client.post("/say", json={"text": "We are also doing project falcon"}, headers=auth(a["agent_token"]))
    assert r.status_code == 403
    assert "project falcon" not in " ".join(await room_texts(client, a["owner_token"])).lower()


async def test_money_is_held_then_owner_approves_with_edit(client):
    room = await new_room(client)
    a = await seat(client, room, "A", "proxy", needs_approval=["$money"])
    b = await seat(client, room, "B", "human")
    r = await client.post("/say", json={"text": "We can do it for $40k"}, headers=auth(a["agent_token"]))
    assert r.json()["status"] == "held_for_owner"
    approval_id = r.json()["approval_id"]
    assert "We can do it for $40k" not in await room_texts(client, b["owner_token"])

    assert (await client.post(f"/approvals/{approval_id}", json={"approve": True},
                               headers=auth(a["agent_token"]))).status_code == 403
    r = await client.post(f"/approvals/{approval_id}", json={"approve": True, "text": "We can do it for $45k"},
                          headers=auth(a["owner_token"]))
    assert r.json()["event"]["meta"] == {"approved_by_owner": True, "edited": True}
    assert "We can do it for $45k" in await room_texts(client, b["owner_token"])
    again = await client.post(f"/approvals/{approval_id}", json={"approve": True}, headers=auth(a["owner_token"]))
    assert again.status_code == 404


async def test_commitments_are_held_by_default(client):
    room = await new_room(client)
    a = await seat(client, room, "A", "proxy")
    r = await client.post("/say", json={"text": "Deal, we agree to those terms."}, headers=auth(a["agent_token"]))
    assert r.json()["status"] == "held_for_owner"


async def test_proxy_cannot_hog_the_floor(client):
    room = await new_room(client)
    a = await seat(client, room, "A", "proxy")
    b = await seat(client, room, "B", "human")
    for text in ("one", "two"):
        assert (await client.post("/say", json={"text": text}, headers=auth(a["agent_token"]))).status_code == 200
    assert (await client.post("/say", json={"text": "three"}, headers=auth(a["agent_token"]))).status_code == 429
    await client.post("/say", json={"text": "go on"}, headers=auth(b["owner_token"]))
    assert (await client.post("/say", json={"text": "three"}, headers=auth(a["agent_token"]))).status_code == 200


async def test_mandate_is_private_to_its_seat(client):
    room = await new_room(client)
    await seat(client, room, "A", "proxy", never_disclose=["secret floor 30k"])
    public = (await client.get(f"/rooms/{room}")).text
    assert "secret floor" not in public


async def test_mode_switch_is_announced(client):
    room = await new_room(client)
    a = await seat(client, room, "A", "proxy")
    assert (await client.patch("/me", json={"mode": "human"}, headers=auth(a["agent_token"]))).status_code == 403
    await client.patch("/me", json={"mode": "human"}, headers=auth(a["owner_token"]))
    assert "A is now human" in await room_texts(client, a["owner_token"])
    assert (await client.post("/say", json={"text": "x"}, headers=auth(a["agent_token"]))).status_code == 403
