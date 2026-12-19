"""Прикладной сервис чата и жизненный цикл запросов независимо от HTTP/SSE."""

import asyncio
import hashlib
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum

from langgraph.graph.state import CompiledStateGraph
from operetta.ddd import ConflictError

from nimbus.agent.contracts import AuthenticatedActor, ChatEvent, NewChatRequest, RequestState
from nimbus.agent.pipeline import stream_request
from nimbus.agent.request_context import RequestContext
from nimbus.agent.state import ChatCapacity, PipelineServices
from nimbus.config import Identity

ChatMessage = tuple[ChatEvent, dict]


class ChatRejection(StrEnum):
    CONFLICT = "conflict"
    USER_LIMIT = "user_limit"
    CAPACITY = "capacity"


class ChatRejected(Exception):
    def __init__(self, reason: ChatRejection, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass
class ChatStream:
    request_id: uuid.UUID | None
    events: AsyncIterator[ChatMessage]


def dialog_id(ident: Identity, name: str) -> str:
    # Имя диалога клиента живёт в пространстве пользователя: чужой диалог недостижим.
    return f"{ident.user_id}:{name}"


async def _replay(row: dict):
    """Повтор того же сообщения с тем же ключом: сохранённый терминальный результат."""
    yield ChatEvent.START, {"request_id": str(row["request_id"]), "replayed": True}
    if row["proposal_id"]:
        yield ChatEvent.PROPOSAL, {"proposal_id": str(row["proposal_id"])}
    if row["state"] == RequestState.COMPLETED and row["final_text"]:
        yield ChatEvent.TEXT, {"delta": row["final_text"]}
    yield (
        ChatEvent.FINISH,
        {
            "request_id": str(row["request_id"]),
            "state": row["state"],
            "reason": row["reason"],
            "replayed": True,
        },
    )


class ChatService:
    def __init__(
        self,
        services: PipelineServices,
        workflow: CompiledStateGraph,
        capacity: ChatCapacity,
        actor: AuthenticatedActor,
    ):
        self.services = services
        self.workflow = workflow
        self.capacity = capacity
        self.actor = actor

    @asynccontextmanager
    async def open(self, dialog: str, message: str, idempotency_key: str) -> AsyncIterator[ChatStream]:
        services = self.services
        identity = self.actor.identity
        did = dialog_id(identity, dialog)
        fingerprint = hashlib.sha256(f"{did}\n{message}".encode()).hexdigest()[:32]
        previous = await self.services.chats.find_previous(did, identity.user_id, dialog, idempotency_key)
        if previous:
            if previous["message_hash"] != fingerprint:
                raise ChatRejected(
                    ChatRejection.CONFLICT, "idempotency key already used with a different message"
                )
            if previous["state"] == RequestState.RUNNING:
                raise ChatRejected(ChatRejection.CONFLICT, "request with this key is still running")
            yield ChatStream(None, _replay(previous))
            return

        if self.capacity.per_user[identity.user_id] >= services.settings.runtime.max_concurrent_per_user:
            raise ChatRejected(ChatRejection.USER_LIMIT, "too many concurrent requests for this user")
        if self.capacity.global_sem.locked():
            raise ChatRejected(ChatRejection.CAPACITY, "service is at capacity, retry later")

        # Резервируем место до обращения к БД, чтобы параллельные запросы учитывали лимит.
        await self.capacity.global_sem.acquire()
        self.capacity.per_user[identity.user_id] += 1
        try:
            request_id = uuid.uuid4()
            try:
                await self.services.chats.begin(
                    NewChatRequest(
                        request_id,
                        identity.user_id,
                        did,
                        idempotency_key,
                        fingerprint,
                        message,
                        services.config_version,
                    ),
                    services.settings.runtime.stale_request_s,
                )
            except ConflictError as error:
                raise ChatRejected(ChatRejection.CONFLICT, str(error)) from error

            run = RequestContext(
                services=services,
                actor=self.actor,
                dialog_id=did,
                request_id=request_id,
                message=message,
            )
            try:
                async with aclosing(self._stream(dialog, run)) as events:
                    yield ChatStream(request_id, events)
            finally:
                # HTTP-ответ может завершиться ошибкой до начала чтения потока.
                if run.result.state == RequestState.RUNNING:
                    run.result.state = RequestState.CANCELLED
                    run.result.reason = "client disconnected"
                    await asyncio.shield(self._finish(run))
        finally:
            self.capacity.per_user[identity.user_id] -= 1
            self.capacity.global_sem.release()

    async def _stream(self, dialog: str, run: RequestContext):
        try:
            yield (
                ChatEvent.START,
                {
                    "request_id": str(run.request_id),
                    "dialog": dialog,
                    "config_version": run.services.config_version["id"],
                },
            )
            async with aclosing(stream_request(self.workflow, run)) as events:
                async for event in events:
                    yield event
        finally:
            if run.result.state == RequestState.RUNNING:
                run.result.state = RequestState.CANCELLED
                run.result.reason = "client disconnected"
            await asyncio.shield(self._finish(run))
        result = run.result
        yield (
            ChatEvent.FINISH,
            {
                "request_id": str(run.request_id),
                "state": result.state,
                "reason": result.reason,
                "ttft_ms": result.ttft_ms,
                "usage": result.usage,
                "config_version": run.services.config_version["id"],
            },
        )

    async def _finish(self, run: RequestContext):
        result = run.result
        duration = int((time.monotonic() - run.t0) * 1000)
        usage = dict(result.usage)
        model = run.settings.model
        usage["cost_usd"] = round(
            usage["prompt_tokens"] / 1e6 * float(model.price_input_per_m)
            + usage["completion_tokens"] / 1e6 * float(model.price_output_per_m),
            6,
        )
        if not await self.services.chats.finish(
            run.request_id, run.dialog_id, run.message, result, duration, usage
        ):
            return
        await run.tracer.record(
            ChatEvent.FINISH,
            {
                "state": result.state,
                "reason": result.reason,
                "ttft_ms": result.ttft_ms,
                "duration_ms": duration,
                "usage": usage,
                "sources": result.sources,
                "config_version": run.services.config_version["id"],
            },
            status="ok" if result.state == RequestState.COMPLETED else "error",
        )
