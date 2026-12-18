"""HTTP API агента: чат через SSE, память, подтверждение обращений, состояние и трассы запросов.

SSE-события: start (request_id), tool (служебное), proposal (проект обращения),
text (фрагмент ответа), sources (служебное), finish (итоговое состояние).
"""

import logging
import uuid
from http import HTTPStatus

from aiohttp import web
from dishka import FromDishka
from langchain_openai import ChatOpenAI
from operetta.integrations.aiohttp.annotations import FromBody, FromPath, FromQuery

from nimbus.agent import proposals
from nimbus.agent.chat import ChatService, dialog_id
from nimbus.agent.contracts import AuthenticatedActor
from nimbus.agent.state import AgentState
from nimbus.agent.trace import Tracer
from nimbus.api.agent_dto import ChatIn, ConfirmIn, MemoryIn
from nimbus.api.agent_errors import confirmation_status
from nimbus.api.http import RequestError, json_response
from nimbus.api.sse import sse, sse_response
from nimbus.config import Identity

log = logging.getLogger("nimbus.agent")


# ------------------------------------------------------------------- состояние


async def health(
    request: web.Request, s: FromDishka[AgentState], deep: FromQuery[bool] = False
) -> web.Response:
    out = {"config_version": s.config_version["id"], "preset": s.settings.preset_name}
    try:
        out["active_chunks"] = await s.knowledge.active_count()
        out["postgres"] = "ok"
    except Exception as e:  # noqa: BLE001
        out["postgres"] = f"error: {type(e).__name__}"
    q = await s.vectors.health()
    out["qdrant"] = "ok" if q["ok"] else f"error: {q.get('error')}"
    try:
        out["domain"] = "ok" if await s.domain.available() else "unavailable"
    except Exception as e:  # noqa: BLE001
        out["domain"] = f"error: {type(e).__name__}"
    # Модель показывается отдельно: сервис работает и без неё (ответы тогда завершаются failed).
    try:
        if isinstance(s.llm, ChatOpenAI):
            await s.llm.root_async_client.models.list(timeout=5)
        out["llm"] = {"ok": True}
    except Exception as error:
        out["llm"] = {"ok": False, "error": type(error).__name__}
    if deep:
        out["embeddings"] = await s.embedder.available()
    ok = out.get("postgres") == "ok" and out.get("domain") == "ok" and out.get("qdrant") == "ok"
    return json_response(out, status=HTTPStatus.OK if ok else HTTPStatus.SERVICE_UNAVAILABLE)


# ------------------------------------------------------------------- чат


async def chat(
    request: web.Request, body: FromBody[ChatIn], service: FromDishka[ChatService]
) -> web.StreamResponse:
    body.validate()
    async with service.open(body.dialog, body.message, body.idempotency_key) as stream:
        headers = {}
        if stream.request_id is not None:
            headers = {"Cache-Control": "no-cache", "X-Request-Id": str(stream.request_id)}
        return await sse_response(
            request, (sse(event, data) async for event, data in stream.events), **headers
        )


# ------------------------------------------------------------------- запросы и трассы


async def _own_request(s, ident: Identity, request_id: str) -> dict:
    try:
        rid = uuid.UUID(request_id)
    except ValueError as e:
        raise RequestError(HTTPStatus.NOT_FOUND, "not found") from e
    row = await s.chats.get_owned(rid, ident.user_id)
    if row is None:
        raise RequestError(HTTPStatus.NOT_FOUND, "not found")
    return row


async def get_request(
    request: web.Request,
    request_id: FromPath[str],
    s: FromDishka[AgentState],
    actor: FromDishka[AuthenticatedActor],
) -> web.Response:
    ident = actor.identity
    row = await _own_request(s, ident, request_id)
    keep = [
        "request_id",
        "state",
        "reason",
        "created_at",
        "finished_at",
        "ttft_ms",
        "duration_ms",
        "usage",
        "sources",
        "proposal_id",
        "config_version",
    ]
    return json_response({k: row[k] for k in keep} | {"dialog": row["dialog_id"].split(":", 1)[1]})


async def get_trace(
    request: web.Request,
    request_id: FromPath[str],
    s: FromDishka[AgentState],
    actor: FromDishka[AuthenticatedActor],
) -> web.Response:
    ident = actor.identity
    row = await _own_request(s, ident, request_id)
    spans = await s.traces.list_spans(row["request_id"])
    return json_response({"request_id": request_id, "state": row["state"], "spans": spans})


async def get_messages(
    request: web.Request,
    name: FromPath[str],
    s: FromDishka[AgentState],
    actor: FromDishka[AuthenticatedActor],
) -> web.Response:
    ident = actor.identity
    rows = await s.chats.messages(dialog_id(ident, name))
    return json_response({"dialog": name, "messages": rows})


# ------------------------------------------------------------------- память


async def remember(
    request: web.Request,
    body: FromBody[MemoryIn],
    s: FromDishka[AgentState],
    actor: FromDishka[AuthenticatedActor],
) -> web.Response:
    body.validate()
    ident = actor.identity
    return json_response(await s.memory.save(ident.user_id, body.key, body.value))


async def memory_list(
    request: web.Request, s: FromDishka[AgentState], actor: FromDishka[AuthenticatedActor]
) -> web.Response:
    ident = actor.identity
    return json_response({"facts": await s.memory.list_facts(ident.user_id)})


async def forget(
    request: web.Request, key: FromPath[str], s: FromDishka[AgentState], actor: FromDishka[AuthenticatedActor]
) -> web.Response:
    ident = actor.identity
    if not await s.memory.delete(ident.user_id, key):
        raise RequestError(HTTPStatus.NOT_FOUND, "fact not found")
    return json_response({"deleted": key})


# ------------------------------------------------------------------- проекты обращений


async def proposal_get(
    request: web.Request,
    proposal_id: FromPath[str],
    s: FromDishka[AgentState],
    actor: FromDishka[AuthenticatedActor],
) -> web.Response:
    ident = actor.identity
    try:
        return json_response(proposals.public(await proposals.get_proposal(s.proposals, ident, proposal_id)))
    except proposals.ConfirmError as e:
        raise RequestError(confirmation_status(e), e.body["error"]) from e


async def proposal_confirm(
    request: web.Request,
    proposal_id: FromPath[str],
    body: FromBody[ConfirmIn],
    s: FromDishka[AgentState],
    actor: FromDishka[AuthenticatedActor],
) -> web.Response:
    body.validate()
    ident, token = actor.identity, actor.token
    row = await proposals.get_proposal(s.proposals, ident, proposal_id)
    # продолжаем трассу запроса, в котором предложение было подготовлено
    tracer = Tracer(s.traces, row["request_id"])
    tracer.seq = await s.traces.last_sequence(row["request_id"])
    result = await proposals.confirm(
        s.proposals, s.domain, s.settings.runtime, ident, token, proposal_id, body.content_hash, tracer
    )
    return json_response(result)


def routes():
    return [
        web.get("/health", health),
        web.post("/v1/chat", chat),
        web.get("/v1/requests/{request_id}", get_request),
        web.get("/v1/requests/{request_id}/trace", get_trace),
        web.get("/v1/dialogs/{name}/messages", get_messages),
        web.post("/v1/memory", remember),
        web.get("/v1/memory", memory_list),
        web.delete("/v1/memory/{key}", forget),
        web.get("/v1/proposals/{proposal_id}", proposal_get),
        web.post("/v1/proposals/{proposal_id}/confirm", proposal_confirm),
    ]
