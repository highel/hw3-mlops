"""Программный SSE-клиент для оценки, нагрузки и тестов."""

from __future__ import annotations

import time
import uuid

import httpx
from httpx_sse import aconnect_sse

from nimbus.agent.contracts import ChatEvent


async def chat(
    client: httpx.AsyncClient,
    url: str,
    token: str,
    dialog: str,
    message: str,
    key: str | None = None,
    timeout: float = 300,
) -> dict:
    """Выполняет запрос и возвращает события, текст и клиентские замеры.

    ttft_ms — время до первого НЕПУСТОГО события text; None, если текста не было.
    """
    t0 = time.monotonic()
    out = {
        "events": [],
        "text": "",
        "request_id": None,
        "state": None,
        "reason": None,
        "http_status": None,
        "ttft_ms": None,
        "total_ms": None,
        "proposal": None,
    }
    body = {"dialog": dialog, "message": message, "idempotency_key": key or uuid.uuid4().hex}
    try:
        async with aconnect_sse(
            client,
            "POST",
            url.rstrip("/") + "/v1/chat",
            json=body,
            timeout=timeout,
            headers={"Authorization": f"Bearer {token}"},
        ) as source:
            r = source.response
            out["http_status"] = r.status_code
            if r.status_code >= 400:
                out["state"] = f"http_{r.status_code}"
                out["reason"] = (await r.aread()).decode(errors="replace")[:300]
            else:
                async for item in source.aiter_sse():
                    event, data = item.event, item.json()
                    out["events"].append({"event": event, "data": data})
                    if event == ChatEvent.START:
                        out["request_id"] = data["request_id"]
                    elif event == ChatEvent.TEXT:
                        if out["ttft_ms"] is None and data["delta"].strip():
                            out["ttft_ms"] = int((time.monotonic() - t0) * 1000)
                        out["text"] += data["delta"]
                    elif event == ChatEvent.PROPOSAL:
                        out["proposal"] = data
                    elif event == ChatEvent.FINISH:
                        out["state"], out["reason"] = data["state"], data.get("reason")
    except httpx.HTTPError as e:
        out["state"], out["reason"] = "client_error", type(e).__name__
    out["total_ms"] = int((time.monotonic() - t0) * 1000)
    return out
