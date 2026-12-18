"""Трассировка: стадии запроса с общим request_id в таблице trace_spans.

Перед записью из данных вырезаются значения токенов и ключей (redact), а также поля
с именами вроде authorization/token/api_key.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from nimbus.agent.application.ports import TraceRepository
from nimbus.config import secret_values

log = logging.getLogger("nimbus.trace")
_SECRET_KEYS = {"authorization", "token", "api_key", "apikey", "password", "secret"}


def redact(obj, secrets: list[str] | None = None):
    secrets = secret_values() if secrets is None else secrets
    if isinstance(obj, dict):
        return {k: ("***" if k.lower() in _SECRET_KEYS else redact(v, secrets)) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [redact(v, secrets) for v in obj]
    if isinstance(obj, str):
        for s in secrets:
            if s in obj:
                obj = obj.replace(s, "***")
        return obj
    return obj


class Tracer:
    def __init__(self, repository: TraceRepository, request_id: uuid.UUID):
        self.repository = repository
        self.request_id = request_id
        self.seq = 0
        self.secrets = secret_values()

    async def record(
        self,
        stage: str,
        data: dict,
        status: str = "ok",
        started: float | None = None,
        duration_ms: int | None = None,
    ) -> None:
        self.seq += 1
        started_at = datetime.fromtimestamp(started, UTC) if started else datetime.now(UTC)
        payload = redact(data, self.secrets)
        try:
            await self.repository.append(
                self.request_id, self.seq, stage, started_at, duration_ms, status, payload
            )
        except Exception:  # трасса не должна ронять запрос
            log.exception("trace write failed")
        log.info(
            json.dumps(
                {
                    "request_id": str(self.request_id),
                    "seq": self.seq,
                    "stage": stage,
                    "status": status,
                    "duration_ms": duration_ms,
                },
                ensure_ascii=False,
            )
        )

    @asynccontextmanager
    async def span(self, stage: str, **data):
        t0 = time.time()
        box = dict(data)
        status = "ok"
        try:
            yield box
        except BaseException as e:
            status = "error"
            box["error"] = type(e).__name__
            raise
        finally:
            await self.record(
                stage, box, status=status, started=t0, duration_ms=int((time.time() - t0) * 1000)
            )


def brief_source(c: dict, with_text: bool = False) -> dict:
    out = {
        "chunk_id": c["chunk_id"],
        "document_id": c["document_id"],
        "version": c["version"],
        "similarity": c["similarity"],
        "lexical": c.get("lexical"),
        "score": c.get("score"),
    }
    if with_text:
        out["text"] = c["text"]
        out["title"] = c["title"]
    return out
