"""Recall.ai connector: one bot API for Google Meet, Zoom, Microsoft Teams and Webex.

Needs RECALL_API_KEY. Optional: RECALL_REGION (default us-west-2) and RECALL_WEBHOOK_SECRET
(the workspace `whsec_...` secret, which turns on signature checks).
"""

import base64
import hashlib
import hmac
import os
import time

import httpx

from conclave.connectors.base import MARKER, Connector, ConnectorError, Inbound

EVENTS = ["transcript.data", "participant_events.chat_message"]


class RecallConnector(Connector):
    name = "recall"

    def __init__(self, api_key: str | None = None, region: str | None = None,
                 webhook_secret: str | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.api_key = api_key or os.environ.get("RECALL_API_KEY", "")
        if not self.api_key:
            raise ConnectorError("RECALL_API_KEY is not set")
        self.base = f"https://{region or os.environ.get('RECALL_REGION', 'us-west-2')}.recall.ai/api/v1"
        self.webhook_secret = webhook_secret if webhook_secret is not None else os.environ.get("RECALL_WEBHOOK_SECRET", "")
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, headers={"Authorization": f"Token {self.api_key}"},
                                 timeout=30, transport=self.transport)

    async def _post(self, path: str, json: dict | None = None) -> dict:
        async with self._client() as client:
            resp = await client.post(path, json=json)
        if resp.is_error:
            raise ConnectorError(f"recall {path} -> {resp.status_code}: {resp.text[:300]}")
        return resp.json() if resp.content else {}

    async def join(self, meeting_url: str, bot_name: str, webhook_url: str) -> str:
        body = {
            "meeting_url": meeting_url,
            "bot_name": bot_name[:100],
            "recording_config": {
                "transcript": {"provider": {"recallai_streaming": {"mode": "prioritize_low_latency", "language_code": "en"}}},
                "realtime_endpoints": [{"type": "webhook", "url": webhook_url, "events": EVENTS}],
            },
        }
        return (await self._post("/bot/", body))["id"]

    async def send_chat(self, external_id: str, text: str) -> None:
        await self._post(f"/bot/{external_id}/send_chat_message/", {"to": "everyone", "message": text})

    async def leave(self, external_id: str) -> None:
        await self._post(f"/bot/{external_id}/leave_call/")

    def verify(self, headers: dict[str, str], body: bytes) -> bool:
        if not self.webhook_secret:
            return True
        msg_id, stamp, sigs = (headers.get(k, "") for k in ("webhook-id", "webhook-timestamp", "webhook-signature"))
        if not (msg_id and stamp and sigs):
            return False
        try:
            if abs(time.time() - int(stamp)) > 300:
                return False
            key = base64.b64decode(self.webhook_secret.removeprefix("whsec_"))
        except ValueError:
            return False
        expected = base64.b64encode(hmac.new(key, f"{msg_id}.{stamp}.".encode() + body, hashlib.sha256).digest()).decode()
        return any(hmac.compare_digest(expected, s.split(",", 1)[-1]) for s in sigs.split() if s.startswith("v1,"))

    def parse(self, payload: dict) -> Inbound | None:
        event = payload.get("event")
        data = payload.get("data") or {}
        inner = data.get("data") or {}
        bot_id = (data.get("bot") or {}).get("id", "")
        speaker = (inner.get("participant") or {}).get("name") or "someone in the call"
        if event == "transcript.data":
            text = " ".join(w.get("text", "") for w in inner.get("words") or []).strip()
            kind = "transcript"
        elif event == "participant_events.chat_message":
            text = ((inner.get("data") or {}).get("text") or "").strip()
            if text.startswith(MARKER):
                return None
            kind = "chat"
        else:
            return None
        return Inbound(bot_id, kind, speaker, text) if text and bot_id else None
