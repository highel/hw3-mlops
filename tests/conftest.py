"""Контрактный стенд: отдельная БД, домен и агент в отдельных процессах, имитатор модели.

Нужны: DATABASE_URL (любая БД того же сервера — тесты создают свою nimbus_contract),
LLM_PROVIDER=mock, EMBED_PROVIDER=hash, NIMBUS_ADMIN_SECRET, NIMBUS_TOKEN_*.
Ключ внешнего провайдера не нужен.
"""

from __future__ import annotations

import json
import os
import uuid

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

os.environ.setdefault("LLM_PROVIDER", "mock")
os.environ.setdefault("EMBED_PROVIDER", "hash")
os.environ.setdefault("NIMBUS_ADMIN_SECRET", "contract-admin-secret")
os.environ.setdefault("QDRANT_URL", "http://127.0.0.1:6333")
os.environ["QDRANT_PREFIX"] = "contract"  # свои коллекции, основной стенд не затрагивается
for _login in ("alice", "boris", "anton", "olga"):
    os.environ.setdefault(f"NIMBUS_TOKEN_{_login.upper()}", f"contract-token-{_login}-0000")
# короткие бюджеты для проверки таймаута и отмены
os.environ["NIMBUS_OVERRIDES"] = "runtime.max_duration_s=4 runtime.write_retry_backoff_s=0.05"
os.environ["MOCK_SLOW_S"] = "8"

from nimbus.stack import LocalStack, ensure_database  # noqa: E402

ADMIN = {"X-Admin-Secret": os.environ["NIMBUS_ADMIN_SECRET"]}


def token(login: str) -> str:
    return os.environ[f"NIMBUS_TOKEN_{login.upper()}"]


def auth(login: str) -> dict:
    return {"Authorization": f"Bearer {token(login)}"}


@pytest.fixture(scope="session")
def db_url():
    base = os.environ["DATABASE_URL"]
    url = ensure_database(base, "nimbus_contract", recreate=True)
    os.environ["DATABASE_URL"] = url
    import asyncio

    from nimbus.agent.infrastructure.repositories.vectors import QdrantVectorRepository

    async def drop():
        store = QdrantVectorRepository()
        try:
            await store.drop_prefix()
        finally:
            await store.aclose()

    asyncio.run(drop())
    from nimbus.seed import Seed

    Seed().all()
    yield url
    os.environ["DATABASE_URL"] = base


@pytest.fixture(scope="session")
def stack(db_url, tmp_path_factory):
    s = LocalStack(db_url, log_dir=str(tmp_path_factory.mktemp("logs"))).start()
    yield s
    s.stop()


@pytest.fixture(autouse=True)
def _reset_domain(request):
    if "stack" in request.fixturenames:
        s = request.getfixturevalue("stack")
        httpx.post(s.domain_url + "/admin/reset", headers=ADMIN).raise_for_status()
    yield


@pytest.fixture
def db(db_url):
    with psycopg.connect(db_url, row_factory=dict_row, autocommit=True) as conn:
        yield conn


def chat(stack, login: str, dialog: str, message: str, key: str | None = None, timeout: float = 30) -> dict:
    out = {"events": [], "text": "", "status": None, "finish": None, "start": None, "proposal": None}
    body = {"dialog": dialog, "message": message, "idempotency_key": key or uuid.uuid4().hex}
    with httpx.stream(
        "POST", stack.agent_url + "/v1/chat", json=body, headers=auth(login), timeout=timeout
    ) as r:
        out["status"] = r.status_code
        if r.status_code >= 400:
            out["error"] = r.read().decode()
            return out
        event = None
        for line in r.iter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:])
                out["events"].append((event, data))
                if event == "text":
                    out["text"] += data["delta"]
                elif event in ("start", "finish", "proposal"):
                    out[event] = data
    return out


def spans(db, request_id: str) -> list[dict]:
    return db.execute(
        "SELECT stage, status, data FROM trace_spans WHERE request_id=%s ORDER BY seq", (request_id,)
    ).fetchall()


def new_dialog() -> str:
    return "t-" + uuid.uuid4().hex[:10]
