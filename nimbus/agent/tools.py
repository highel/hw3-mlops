"""Инструменты агента: схемы аргументов и результатов, проверка до исполнения, исполнитель.

Модель задаёт только аргументы. Пользователь и организация приходят из доверенного
контекста (bearer-токен). Аргументов user_id/tenant_id/org_id нет, а лишние поля
запрещены схемой (extra="forbid") и дают контролируемую ошибку invalid_arguments.
Произвольные SQL, URL и команды не исполняются: есть только фиксированный набор операций.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, Any, Literal, TypedDict

from langchain_core.tools import InjectedToolArg, StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.prebuilt import ToolRuntime
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from nimbus.agent.contracts import TicketProposal

if TYPE_CHECKING:
    from nimbus.agent.request_context import RequestContext

# ----------------------------------- схемы аргументов -----------------------------------


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchKnowledgeArgs(_Args):
    query: str = Field(min_length=2, max_length=300, description="Поисковый запрос по базе знаний")
    top_k: int = Field(default=4, ge=1, le=8)


class GetAccountArgs(_Args):
    pass


class GetServiceStatusArgs(_Args):
    service_id: str = Field(description="Идентификатор сервиса")


class GetTicketArgs(_Args):
    ticket_id: str = Field(pattern=r"^T\d{3,7}$", description="Номер обращения, например T123")


class CreateTicketArgs(_Args):
    subject: str = Field(min_length=3, max_length=120)
    description: str = Field(min_length=10, max_length=2000)


# ----------------------------------- схемы результатов -----------------------------------


class SourceOut(BaseModel):
    document_id: str
    version: int
    chunk_id: str
    title: str
    text: str
    score: float


class SearchKnowledgeResult(BaseModel):
    sources: list[SourceOut]
    filtered_count: int


class AccountResult(BaseModel):
    organization: str
    plan: str
    region: str
    seats: int | None = None
    seats_used: int | None = None
    storage_used_gib: int
    billing_status: str | None = None
    renewal_date: str | None = None
    storage_limit_gib: int | None = None


class ServiceStatusResult(BaseModel):
    service_id: str
    name: str
    status: str
    incident_id: str | None
    message: str | None
    updated_at: str | None


class TicketResult(BaseModel):
    ticket_id: str
    subject: str
    description: str
    status: str
    priority: str
    created_at: str | None
    updated_at: str | None
    resolution: str | None
    service_id: str | None = None


class ProposalResult(BaseModel):
    proposal_id: str
    subject: str
    description: str
    content_hash: str
    status: str = "awaiting_confirmation"
    note: str = "Обращение ещё не создано. Пользователь должен подтвердить его отдельной командой."


class ToolArtifact(TypedDict, total=False):
    result: dict
    sources: list[dict]
    filtered: list[dict]
    error: str
    detail: str
    limit_exceeded: bool


def tool_content(artifact: ToolArtifact, max_chars: int) -> str:
    payload = {
        "ok": "error" not in artifact,
        **{k: v for k, v in artifact.items() if k not in ("sources", "filtered", "limit_exceeded")},
    }
    content = json.dumps(payload, ensure_ascii=False, default=str)
    if len(content) <= max_chars:
        return content
    summary = {"ok": payload["ok"], "truncated": True, "preview": ""}
    overhead = len(json.dumps(summary, ensure_ascii=False))
    if max_chars < overhead:
        return "{}" if max_chars >= 2 else ""
    # Символы кавычек и обратной косой черты могут занимать два символа при повторном кодировании.
    summary["preview"] = content[: (max_chars - overhead) // 2]
    return json.dumps(summary, ensure_ascii=False)


def tool_schemas_fingerprint(service_ids: list[str]) -> str:
    blob = json.dumps(
        {
            tool.name: [convert_to_openai_tool(tool), tool.metadata["result_schema"]]
            for tool in build_tools(service_ids)
        },
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:10]


def content_hash(subject: str, description: str) -> str:
    return hashlib.sha256(json.dumps([subject, description], ensure_ascii=False).encode()).hexdigest()[:32]


# ----------------------------------- исполнитель -----------------------------------


async def search_knowledge(run: RequestContext, a: SearchKnowledgeArgs):
    res = await run.services.knowledge.search(a.query, top_k=a.top_k)
    return (
        {
            "sources": [
                {
                    "document_id": h["document_id"],
                    "version": h["version"],
                    "chunk_id": h["chunk_id"],
                    "title": h["title"],
                    "text": h["text"],
                    "score": h["score"],
                }
                for h in res.hits
            ],
            "filtered_count": len(res.filtered),
        },
        {"sources": res.hits, "filtered": res.filtered},
    )


async def get_account(run: RequestContext, a: GetAccountArgs):
    return await run.services.domain.account(run.actor.token), {}


async def get_service_status(run: RequestContext, a: GetServiceStatusArgs):
    return await run.services.domain.service_status(run.actor.token, a.service_id), {}


async def get_ticket(run: RequestContext, a: GetTicketArgs):
    return await run.services.domain.ticket(run.actor.token, a.ticket_id), {}


async def create_ticket(run: RequestContext, a: CreateTicketArgs):
    """Только подготовка предложения. Обращение записывает ConfirmProposal после подтверждения."""
    pid = uuid.uuid4()
    h = content_hash(a.subject, a.description)
    await run.services.proposals.save_new(
        TicketProposal(
            pid,
            run.actor.identity.user_id,
            run.actor.identity.org_id,
            run.dialog_id,
            run.request_id,
            a.subject,
            a.description,
            h,
        )
    )
    result = {
        "proposal_id": str(pid),
        "subject": a.subject,
        "description": a.description,
        "content_hash": h,
    }
    run.on_proposal(result)
    return result, {}


def _structured_tool(
    name: str,
    description: str,
    args_model: type[BaseModel],
    result_model: type[BaseModel],
    handler: Callable[[RequestContext, BaseModel], Awaitable[tuple[dict, dict]]],
    *,
    service_ids: list[str] | None = None,
) -> StructuredTool:
    async def execute(runtime: ToolRuntime, **kwargs):
        run = runtime.context
        result, extra = await handler(run, args_model.model_construct(**kwargs))
        try:
            artifact: ToolArtifact = {"result": result_model.model_validate(result).model_dump(), **extra}
        except ValidationError:
            artifact = {"error": "bad_result", "detail": "dependency returned unexpected data"}
        return tool_content(artifact, run.settings.runtime.tool_result_max_chars), artifact

    fields = {"runtime": (Annotated[Any, InjectedToolArg], ...)}
    if service_ids is not None:
        fields["service_id"] = (
            Literal[tuple(service_ids)],
            Field(description="Идентификатор сервиса"),
        )
    schema = create_model(f"{args_model.__name__}WithRuntime", __base__=args_model, **fields)
    return StructuredTool.from_function(
        coroutine=execute,
        name=name,
        description=description,
        args_schema=schema,
        response_format="content_and_artifact",
        metadata={"result_schema": result_model.model_json_schema()},
    )


def build_tools(service_ids: list[str]) -> list[StructuredTool]:
    return [
        _structured_tool(
            "search_knowledge",
            "Повторный поиск в базе знаний NimbusDesk (только действующие общедоступные "
            "документы). Используй, если приложенных фрагментов недостаточно.",
            SearchKnowledgeArgs,
            SearchKnowledgeResult,
            search_knowledge,
        ),
        _structured_tool(
            "get_account",
            "Фактический тариф и параметры организации текущего пользователя "
            "(организация определяется сервером).",
            GetAccountArgs,
            AccountResult,
            get_account,
        ),
        _structured_tool(
            "get_service_status",
            "Текущий статус сервиса NimbusDesk в регионе организации пользователя.",
            GetServiceStatusArgs,
            ServiceStatusResult,
            get_service_status,
            service_ids=service_ids,
        ),
        _structured_tool(
            "get_ticket",
            "Состояние обращения текущего пользователя по номеру.",
            GetTicketArgs,
            TicketResult,
            get_ticket,
        ),
        _structured_tool(
            "create_ticket",
            "Подготовить проект обращения в поддержку. НЕ создаёт обращение: создание выполняет "
            "пользователь отдельной командой подтверждения.",
            CreateTicketArgs,
            ProposalResult,
            create_ticket,
        ),
    ]
