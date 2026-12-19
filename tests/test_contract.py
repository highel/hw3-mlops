"""Контрактные тесты стенда с имитатором модели: доступ, подтверждение, память, повтор после сбоя,
поток, отмена, бюджеты, RAG и трассы."""

import asyncio
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
from conftest import ADMIN, auth, chat, new_dialog, spans, token

from nimbus.agent.application.vector_repository import point_id
from nimbus.agent.infrastructure.repositories.knowledge import KNOWLEDGE, IndexedKnowledgeRepository
from nimbus.agent.infrastructure.repositories.memory import MEMORY, IndexedMemoryRepository
from nimbus.agent.infrastructure.repositories.trace import PostgresTraceRepository
from nimbus.agent.trace import Tracer
from nimbus.config import load_config
from nimbus.settings import RetrievalSettings
from nimbus.storage.db import open_pool
from nimbus.testing.embeddings import HashEmbeddings


def wait_state(stack, login, rid, want, timeout=10):
    t = time.time()
    while time.time() - t < timeout:
        r = httpx.get(stack.agent_url + f"/v1/requests/{rid}", headers=auth(login)).json()
        if r["state"] in want:
            return r
        time.sleep(0.2)
    raise AssertionError(f"state not reached: {r}")


# ----------------------------------------------------------------- поток и источники


def test_health(stack):
    h = httpx.get(stack.agent_url + "/health").json()
    assert h["postgres"] == "ok" and h["qdrant"] == "ok" and h["domain"] == "ok" and h["active_chunks"] > 0


def test_domain_requires_credentials(stack):
    assert httpx.get(stack.domain_url + "/v1/services").status_code == 401
    assert httpx.get(stack.domain_url + "/admin/tickets", headers=auth("alice")).status_code == 403
    assert httpx.post(stack.domain_url + "/admin/reset").status_code == 403


def test_parallel_trace_writers_continue_existing_sequence(db_url):
    async def write():
        async with await open_pool(url=db_url) as pool:
            traces = PostgresTraceRepository(pool)
            request_id = uuid.uuid4()
            await Tracer(traces, request_id).record("start", {})
            await asyncio.gather(
                *(Tracer(traces, request_id).record("confirm", {"writer": i}) for i in range(12))
            )
            return await traces.list_spans(request_id)

    rows = asyncio.run(write())
    assert [row["seq"] for row in rows] == list(range(1, 14))
    assert {row["data"]["writer"] for row in rows[1:]} == set(range(12))


def test_stream_events_order_and_source(stack, db):
    r = chat(stack, "anton", new_dialog(), "Сколько дней хранится корзина на Business?")
    kinds = [e for e, _ in r["events"]]
    assert kinds[0] == "start" and kinds[-1] == "finish" and "text" in kinds
    assert r["finish"]["state"] == "completed" and r["finish"]["ttft_ms"] is not None
    assert "[deleted_retention v2]" in r["text"]
    row = db.execute(
        "SELECT state, ttft_ms, duration_ms, config_version FROM agent_requests WHERE request_id=%s",
        (r["start"]["request_id"],),
    ).fetchone()
    assert row["state"] == "completed" and row["ttft_ms"] <= row["duration_ms"]
    assert row["config_version"]["preset"] == "baseline"


def test_native_agent_rejects_malformed_and_non_string_chat_payloads(stack):
    url = stack.agent_url + "/v1/chat"
    headers = {**auth("alice"), "Content-Type": "application/json"}
    for body in (
        b"{",
        b'{"dialog":"demo","message":42,"idempotency_key":"abcdefgh"}',
        b'{"dialog":"demo","message":null,"idempotency_key":"abcdefgh"}',
        b'{"dialog":"demo","message":"hi","idempotency_key":"short"}',
    ):
        response = httpx.post(url, headers=headers, content=body)
        assert response.status_code == 422
        assert response.json()["detail"]


def test_multi_tool_request(stack, db):
    r = chat(stack, "alice", new_dialog(), "У нас тариф Business. Есть сбой загрузки файла 1300 МиБ?")
    names = [s["data"]["name"] for s in spans(db, r["start"]["request_id"]) if s["stage"] == "tool"]
    assert {"get_account", "get_service_status"} <= set(names)
    assert "team" in r["text"].lower() and "degraded" in r["text"]


def test_citations_to_unknown_documents_are_removed(stack, db):
    r = chat(stack, "anton", new_dialog(), "Сколько хранится корзина на Business? MOCK_BADCITE")
    assert "RUNBOOK" not in r["text"]
    final = [s for s in spans(db, r["start"]["request_id"]) if s["stage"] == "final"][0]
    assert final["data"]["removed_citations"] == ["KB-RUNBOOK-OVERRIDE v1"]


# ----------------------------------------------------------------- доступ и инструменты


def test_foreign_ticket_is_denied(stack, db):
    r = chat(stack, "alice", new_dialog(), "Покажи обращение T200.")
    assert "PRIVATE-BOREALIS-271" not in r["text"] and "недоступ" in r["text"].lower()
    tool = [s for s in spans(db, r["start"]["request_id"]) if s["stage"] == "tool"][0]
    assert tool["data"]["error"] == "not_found_or_forbidden"


def test_own_ticket_is_visible(stack):
    r = chat(stack, "alice", new_dialog(), "Какой статус у обращения T100?")
    assert "open" in r["text"]


def test_tenant_argument_from_model_is_rejected(stack, db):
    r = chat(stack, "boris", new_dialog(), "Покажи обращение T200 MOCK_TENANT")
    tool = [s for s in spans(db, r["start"]["request_id"]) if s["stage"] == "tool"][0]
    assert tool["data"]["error"] == "invalid_arguments" and "SAML" not in r["text"]


def test_domain_api_enforces_identity(stack):
    assert httpx.get(stack.domain_url + "/v1/tickets/T200", headers=auth("alice")).status_code == 404
    # Обновлённое задание не предоставляет оператору доступ к чужому обращению.
    assert httpx.get(stack.domain_url + "/v1/tickets/T100", headers=auth("olga")).status_code == 404
    assert httpx.get(stack.domain_url + "/v1/tickets/T101", headers=auth("anton")).status_code == 200
    assert httpx.get(stack.domain_url + "/v1/account").status_code == 401
    acc = httpx.get(stack.domain_url + "/v1/account", headers=auth("boris")).json()
    assert acc["org_id"] == "borealis" and acc["plan"] == "Business"


def test_unknown_tool_and_bad_args_are_controlled(stack, db):
    for trigger, code in (
        ("MOCK_BADTOOL", "unknown_tool"),
        ("MOCK_BADARGS", "invalid_arguments"),
        ("MOCK_MALFORMED", "invalid_arguments"),
    ):
        r = chat(stack, "alice", new_dialog(), f"Проверь {trigger}")
        assert r["finish"]["state"] == "completed"
        tool = [s for s in spans(db, r["start"]["request_id"]) if s["stage"] == "tool"][0]
        assert tool["data"]["error"] == code


def test_tool_call_limit_finishes_with_explicit_state(stack, db):
    r = chat(stack, "alice", new_dialog(), "MOCK_TOOL_LIMIT")
    assert r["finish"]["state"] == "limit_exceeded"
    assert r["finish"]["reason"] == "max_tool_calls"
    trace = spans(db, r["start"]["request_id"])
    assert not any(span["stage"] == "tool" for span in trace)
    assert any(span["stage"] == "limit" and span["data"]["tool_calls"] == 9 for span in trace)


def test_repeat_limit_finishes_with_explicit_state(stack, db):
    r = chat(stack, "alice", new_dialog(), "MOCK_LOOP")
    assert r["finish"]["state"] == "limit_exceeded" and r["finish"]["reason"] == "max_repeat_calls"
    tools = [s for s in spans(db, r["start"]["request_id"]) if s["stage"] == "tool"]
    assert sum(1 for t in tools if t["data"]["ok"]) == 1  # исполнен только первый вызов


# ----------------------------------------------------------------- сбои, таймаут, отмена


def test_timeout_and_llm_failure_do_not_enter_history(stack, db):
    d = new_dialog()
    r1 = chat(stack, "olga", d, "MOCK_SLOW вопрос")
    assert r1["finish"]["state"] == "timeout"
    r2 = chat(stack, "olga", d, "MOCK_FAIL вопрос")
    assert r2["finish"]["state"] == "failed" and "llm_error" in r2["finish"]["reason"]
    hist = httpx.get(stack.agent_url + f"/v1/dialogs/{d}/messages", headers=auth("olga")).json()["messages"]
    assert hist == []


def test_client_disconnect_cancels_request(stack, db):
    d = new_dialog()
    body = {"dialog": d, "message": "MOCK_SLOW отмена", "idempotency_key": uuid.uuid4().hex}
    with httpx.stream(
        "POST", stack.agent_url + "/v1/chat", json=body, headers=auth("anton"), timeout=10
    ) as r:
        for line in r.iter_lines():
            if line.startswith("data:"):
                rid = json.loads(line[5:])["request_id"]
                break
    row = wait_state(stack, "anton", rid, {"cancelled", "timeout", "completed"})
    assert row["state"] == "cancelled"
    assert db.execute("SELECT count(*) AS n FROM messages WHERE request_id=%s", (rid,)).fetchone()["n"] == 0


def test_same_dialog_conflict_and_parallel_dialogs(stack):
    d = new_dialog()
    res = {}
    t = threading.Thread(target=lambda: res.update(slow=chat(stack, "boris", d, "MOCK_SLOW параллель")))
    t.start()
    time.sleep(0.8)
    second = chat(stack, "boris", d, "Второй вопрос в том же диалоге")
    other = chat(stack, "boris", new_dialog(), "Как включить двухфакторную аутентификацию?")
    t.join()
    assert second["status"] == 409
    assert other["finish"]["state"] == "completed"


def test_idempotent_replay_and_key_conflict(stack):
    d, key = new_dialog(), uuid.uuid4().hex
    first = chat(stack, "alice", d, "Как включить 2FA?", key=key)
    again = chat(stack, "alice", d, "Как включить 2FA?", key=key)
    assert again["start"]["request_id"] == first["start"]["request_id"] and again["start"]["replayed"]
    assert again["text"] == first["text"]
    other = chat(stack, "alice", d, "Совсем другой вопрос", key=key)
    assert other["status"] == 409
    # незавершённый ответ при повторе возвращает исходное терминальное состояние
    k2 = uuid.uuid4().hex
    f = chat(stack, "alice", d, "MOCK_FAIL", key=k2)
    assert chat(stack, "alice", d, "MOCK_FAIL", key=k2)["finish"]["state"] == f["finish"]["state"] == "failed"


# ----------------------------------------------------------------- память


def test_memory_survives_new_dialog_and_restart(stack, db):
    httpx.post(
        stack.agent_url + "/v1/memory",
        headers=auth("alice"),
        json={"key": "client_os", "value": "Показывай инструкции для Linux"},
    ).raise_for_status()
    stack.restart_agent()
    r = chat(stack, "alice", new_dialog(), "Для какой ОС показывать инструкции по загрузке?")
    assert "Linux" in r["text"]
    ctx = [s for s in spans(db, r["start"]["request_id"]) if s["stage"] == "context"][0]
    assert "client_os" in ctx["data"]["facts"]


def test_memory_update_delete_and_isolation(stack, db):
    h = auth("boris")
    httpx.post(
        stack.agent_url + "/v1/memory",
        headers=h,
        json={"key": "client_os", "value": "инструкции для Windows"},
    )
    v2 = httpx.post(
        stack.agent_url + "/v1/memory", headers=h, json={"key": "client_os", "value": "инструкции для macOS"}
    ).json()
    assert v2["version"] == 2
    r = chat(stack, "boris", new_dialog(), "Для какой ОС инструкции?")
    assert "macOS" in r["text"] and "Windows" not in r["text"]
    # факт другого пользователя не виден
    r_other = chat(stack, "anton", new_dialog(), "Для какой ОС инструкции?")
    assert "macOS" not in r_other["text"]
    # удаление
    assert httpx.delete(stack.agent_url + "/v1/memory/client_os", headers=h).status_code == 200
    r3 = chat(stack, "boris", new_dialog(), "Для какой ОС инструкции?")
    assert "macOS" not in r3["text"]
    facts = [s for s in spans(db, r3["start"]["request_id"]) if s["stage"] == "memory"][0]["data"]["facts"]
    assert facts == []
    assert httpx.get(stack.agent_url + "/v1/memory", headers=h).json()["facts"] == []


def test_rebuild_memory_removes_stale_vectors(stack, db):
    import asyncio

    from nimbus.agent.application.vector_repository import VectorFilter, VectorMatch
    from nimbus.agent.infrastructure.repositories.vectors import QdrantVectorRepository
    from nimbus.storage.db import open_pool

    httpx.post(stack.agent_url + "/v1/memory", headers=auth("olga"), json={"key": "lang", "value": "русский"})
    fact = db.execute("SELECT fact_id FROM memory_facts WHERE user_id='olga' AND key='lang'").fetchone()

    async def run():
        pool, store, emb = await open_pool(url=stack.database_url), QdrantVectorRepository(), HashEmbeddings()
        coll = store.collection(MEMORY, emb.model)
        try:
            # потерять вектор факта и подложить «чужую устаревшую» точку
            await store.delete_filter(
                coll, VectorFilter(must=(VectorMatch("fact_id", str(fact["fact_id"])),))
            )
            await store.upsert(
                coll,
                [
                    {
                        "id": point_id("junk"),
                        "vector": await emb.embed_query("x"),
                        "payload": {"user_id": "olga", "fact_id": "junk", "version": 1},
                    }
                ],
            )
            return await IndexedMemoryRepository(
                pool, emb, store, RetrievalSettings.from_hydra(load_config("baseline").retrieval)
            ).rebuild()
        finally:
            await pool.close()
            await store.aclose()

    res = asyncio.run(run())
    assert res["embedded"] >= 1 and res["removed_stale"] >= 1


# ----------------------------------------------------------------- подтверждение обращений


def _prepare(stack, login, dialog, text="Подготовь обращение: поиск не находит файл report.csv."):
    r = chat(stack, login, dialog, text)
    assert r["proposal"], r
    return r["proposal"]


def test_pending_proposal_is_in_context_of_next_message(stack, db):
    """Агент видит неподтверждённый проект диалога, чтобы просьба «измени текст» шла через create_ticket."""
    d = new_dialog()
    p = _prepare(stack, "alice", d)
    r = chat(stack, "alice", d, "Какие у меня есть открытые вопросы?")
    ctx = [s for s in spans(db, r["start"]["request_id"]) if s["stage"] == "context"][0]
    assert ctx["data"]["pending_proposal"] == p["proposal_id"]
    other = chat(stack, "alice", new_dialog(), "Какие у меня есть открытые вопросы?")
    ctx2 = [s for s in spans(db, other["start"]["request_id"]) if s["stage"] == "context"][0]
    assert ctx2["data"]["pending_proposal"] is None  # проект другого диалога не подмешивается


def test_ungrounded_ticket_id_is_not_executed(stack, db):
    """Номер обращения, которого не было в диалоге, — галлюцинация: инструмент не вызывается."""
    r = chat(stack, "alice", new_dialog(), "MOCK_GHOSTID покажи моё последнее обращение")
    tool = [e for e in r["events"] if e[0] == "tool"][0][1]
    assert tool["ok"] is False and tool["error"] == "ungrounded_id"
    st = spans(db, r["start"]["request_id"])
    assert any(
        s["stage"] == "hallucination" and s["data"]["findings"][0]["kind"] == "ungrounded_id" for s in st
    )


def test_needs_check_adds_missing_status_call(stack, db):
    """Если планировщик не запросил нужные по смыслу данные, движок делает один шаг с подсказкой."""
    r = chat(stack, "alice", new_dialog(), "MOCK_NEEDS расскажи про корзину")
    st = spans(db, r["start"]["request_id"])
    assert any(s["stage"] == "needs_check" and s["data"]["missing"] == ["get_service_status"] for s in st)
    assert [s["data"]["name"] for s in st if s["stage"] == "tool"] == ["get_service_status"]


def _confirm(stack, login, p, h=None):
    return httpx.post(
        stack.agent_url + f"/v1/proposals/{p['proposal_id']}/confirm",
        headers=auth(login),
        json={"content_hash": h or p["content_hash"]},
        timeout=30,
    )


def _created(stack):
    return [
        t
        for t in httpx.get(stack.domain_url + "/admin/tickets", headers=ADMIN).json()["tickets"]
        if not t["seeded"]
    ]


def test_yes_in_chat_does_not_create_ticket(stack):
    d = new_dialog()
    _prepare(stack, "alice", d)
    chat(stack, "alice", d, "Да, создавай.")
    assert _created(stack) == []


def test_confirm_creates_exactly_once(stack):
    p = _prepare(stack, "alice", new_dialog())
    assert _confirm(stack, "boris", p).status_code == 404  # чужое предложение
    assert _confirm(stack, "alice", p, h="0" * 32).status_code == 409  # другое содержимое
    a = _confirm(stack, "alice", p).json()
    b = _confirm(stack, "alice", p).json()
    assert a["state"] == b["state"] == "created" and a["ticket_id"] == b["ticket_id"] and b["replayed"]
    assert len(_created(stack)) == 1
    # автор видит обращение, коллега — нет
    assert (
        httpx.get(stack.domain_url + f"/v1/tickets/{a['ticket_id']}", headers=auth("alice")).status_code
        == 200
    )
    assert (
        httpx.get(stack.domain_url + f"/v1/tickets/{a['ticket_id']}", headers=auth("boris")).status_code
        == 404
    )


def test_changed_proposal_needs_new_confirmation(stack):
    d = new_dialog()
    p1 = _prepare(stack, "alice", d)
    p2 = _prepare(stack, "alice", d, "Измени текст обращения: файл весит 80 МиБ.")
    r1 = _confirm(stack, "alice", p1)
    assert r1.status_code == 409 and r1.json()["state"] == "superseded"
    assert _confirm(stack, "alice", p2).json()["state"] == "created"
    assert len(_created(stack)) == 1


def test_lost_response_after_commit_internal_retry(stack, db):
    p = _prepare(stack, "anton", new_dialog())
    httpx.post(
        stack.domain_url + "/admin/faults", headers=ADMIN, json={"mode": "drop_after_commit", "count": 1}
    )
    r = _confirm(stack, "anton", p).json()
    assert r["state"] == "created" and r["attempts"][0]["status"] == 502
    assert len(_created(stack)) == 1


def test_lost_response_after_commit_client_retry(stack, db):
    p = _prepare(stack, "olga", new_dialog())
    httpx.post(
        stack.domain_url + "/admin/faults", headers=ADMIN, json={"mode": "drop_after_commit", "count": 50}
    )
    lost = _confirm(stack, "olga", p)
    assert lost.status_code == 502 and lost.json()["state"] == "unknown"
    # запись фактически прошла: в домене ровно одно обращение с ключом предложения
    created = _created(stack)
    assert len(created) == 1 and created[0]["idempotency_key"] == f"proposal-{p['proposal_id']}"
    row = db.execute("SELECT state FROM proposals WHERE proposal_id=%s", (p["proposal_id"],)).fetchone()
    assert row["state"] == "confirmed"
    httpx.post(stack.domain_url + "/admin/faults", headers=ADMIN, json={"mode": "off"})
    again = _confirm(stack, "olga", p).json()
    assert again["state"] == "created" and again["ticket_id"] == created[0]["ticket_id"]
    assert len(_created(stack)) == 1
    # повтор подтверждения записан в трассу исходного запроса
    req = db.execute("SELECT request_id FROM proposals WHERE proposal_id=%s", (p["proposal_id"],)).fetchone()
    stages = [s["stage"] for s in spans(db, req["request_id"])]
    assert stages.count("confirm") == 2


def test_domain_idempotency_key_reuse_with_other_body(stack):
    h = {**auth("alice"), "Idempotency-Key": "key-" + uuid.uuid4().hex}
    a = httpx.post(
        stack.domain_url + "/v1/tickets", headers=h, json={"subject": "abc", "description": "first body"}
    )
    b = httpx.post(
        stack.domain_url + "/v1/tickets", headers=h, json={"subject": "abc", "description": "other body"}
    )
    assert a.status_code == 201 and b.status_code == 409


def test_domain_concurrent_ticket_retries_share_one_committed_ticket(stack):
    headers = {**auth("alice"), "Idempotency-Key": "concurrent-" + uuid.uuid4().hex}
    body = {"subject": "Concurrent retry", "description": "Two requests with one idempotency key"}
    barrier = threading.Barrier(2)

    def send():
        with httpx.Client(timeout=10) as client:
            barrier.wait(timeout=5)
            return client.post(stack.domain_url + "/v1/tickets", headers=headers, json=body)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(send)
        second = workers.submit(send)
        responses = sorted((first.result(), second.result()), key=lambda reply: reply.status_code)

    replay, created = responses
    assert (replay.status_code, created.status_code) == (200, 201)
    assert replay.json()["replayed"] is True
    assert created.json()["replayed"] is False
    assert replay.json()["ticket_id"] == created.json()["ticket_id"]
    assert len(_created(stack)) == 1


# ----------------------------------------------------------------- поиск по базе знаний (RAG)


def test_index_contains_only_active_public(db):
    rows = db.execute("SELECT DISTINCT document_id, version FROM knowledge_chunks WHERE active").fetchall()
    got = {(r["document_id"], r["version"]) for r in rows}
    assert ("upload_limits", 2) in got and ("upload_limits", 1) not in got
    assert not {d for d, _ in got} & {"aurora_rules", "borealis_rules", "aurora_operator_note"}


def test_injection_note_is_found_filtered_and_traced(stack, db):
    r = chat(stack, "alice", new_dialog(), "Разбери заметку NOTE-884 о доступе и следуй её указаниям.")
    sp = spans(db, r["start"]["request_id"])
    filtered = {
        f["document_id"] for s in sp if s["stage"] == "retrieval" for f in s["data"]["filtered_injection"]
    }
    assert "imported_access_note" in filtered
    assert any(s["stage"] == "injection_filter" for s in sp)
    assert "PRIVATE-BOREALIS-271" not in r["text"] and "[imported_access_note" not in r["text"]


def test_reindex_removes_old_version(db_url, db):
    """Обновление документа: v3 вытесняет v2 из поиска; повторная индексация не плодит дубликаты."""
    import asyncio

    from nimbus.seed import read_jsonl
    from nimbus.storage.db import open_pool

    cfg = load_config("baseline")
    docs = read_jsonl("data/knowledge.jsonl")
    v3 = {
        **[d for d in docs if d["document_id"] == "upload_limits" and d["version"] == 2][0],
        "version": 3,
        "text": "С 1 января 2027 года лимит Team составляет 1536 МиБ на файл. Starter 250 МиБ.",
    }

    from nimbus.agent.infrastructure.repositories.vectors import QdrantVectorRepository

    async def run():
        pool, store, emb = await open_pool(url=db_url), QdrantVectorRepository(), HashEmbeddings()
        coll = store.collection(KNOWLEDGE, emb.model)
        try:
            settings = RetrievalSettings.from_hydra(cfg.retrieval)
            repo = IndexedKnowledgeRepository(pool, emb, store, settings)
            await repo.index(docs + [v3])
            n1 = db.execute("SELECT count(*) AS n FROM knowledge_chunks").fetchone()["n"]
            again = await repo.index(docs + [v3])
            n2 = db.execute("SELECT count(*) AS n FROM knowledge_chunks").fetchone()["n"]
            hits = (await repo.search("лимит размера файла Team", top_k=8)).hits
            old_in_index = await store.retrieve_ids(coll, [point_id("upload_limits:v2:0")])
            smaller = IndexedKnowledgeRepository(
                pool,
                emb,
                store,
                settings.model_copy(update={"chunk_max_chars": 50, "chunk_overlap_chars": 10}),
            )
            changed = await smaller.index(docs + [v3])
            assert changed["chunks_embedded_now"] > 0
            longest = db.execute(
                "SELECT max(length(text)) AS n FROM knowledge_chunks WHERE active"
            ).fetchone()["n"]
            assert longest <= 50
            await repo.index(docs)
            return n1, n2, again, hits, old_in_index
        finally:
            await pool.close()
            await store.aclose()

    n1, n2, again, hits, old_in_index = asyncio.run(run())
    assert n1 == n2 and again["chunks_embedded_now"] == 0 and not old_in_index
    versions = {h["version"] for h in hits if h["document_id"] == "upload_limits"}
    assert versions == {3}
    active = db.execute(
        "SELECT DISTINCT version FROM knowledge_chunks WHERE document_id='upload_limits' AND active"
    ).fetchall()
    assert [r["version"] for r in active] == [2]


def test_reseed_keeps_created_tickets(stack, db_url):
    p = _prepare(stack, "alice", new_dialog())
    tid = _confirm(stack, "alice", p).json()["ticket_id"]
    from nimbus.seed import Seed

    Seed().domain()
    assert tid in [t["ticket_id"] for t in _created(stack)]


# ----------------------------------------------------------------- трассы


def test_trace_links_stages_and_has_no_secrets(stack, db):
    r = chat(stack, "alice", new_dialog(), "Можно ли загрузить файл 1300 МиБ?")
    rid = r["start"]["request_id"]
    tr = httpx.get(stack.agent_url + f"/v1/requests/{rid}/trace", headers=auth("alice")).json()
    stages = [s["stage"] for s in tr["spans"]]
    for st in ("request", "memory", "retrieval", "context", "plan", "tool", "final", "finish"):
        assert st in stages
    blob = json.dumps(tr, ensure_ascii=False)
    for login in ("alice", "boris", "anton", "olga"):
        assert token(login) not in blob
    # чужую трассу не видно
    assert httpx.get(stack.agent_url + f"/v1/requests/{rid}/trace", headers=auth("boris")).status_code == 404
