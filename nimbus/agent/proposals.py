"""Подтверждение проекта обращения и идемпотентная запись в NimbusDesk.

Порядок: проверить владельца, идентификатор и хэш содержимого -> зафиксировать подтверждение
(state=confirmed) -> HTTP-запись с ключом идемпотентности proposal-<id> и повторами при
таймауте/5xx -> state=created с ticket_id. Если ответ потерян после фактической записи, повтор
(внутренний или повторная команда confirm) отправляет тот же ключ и получает прежний ticket_id.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum

from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_incrementing

from nimbus.agent.application.domain_client import DomainFailure, NimbusDeskClient
from nimbus.agent.application.ports import ProposalRepository, TraceRepository
from nimbus.agent.contracts import AuthenticatedActor, ProposalState
from nimbus.agent.trace import Tracer
from nimbus.config import Identity
from nimbus.settings import AgentSettings


class ConfirmationFailure(StrEnum):
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class ConfirmError(Exception):
    def __init__(self, failure: ConfirmationFailure, body: dict, upstream_status: int | None = None):
        super().__init__(body.get("error"))
        self.failure, self.body, self.upstream_status = failure, body, upstream_status


async def get_proposal(repository: ProposalRepository, identity: Identity, proposal_id: str) -> dict:
    try:
        pid = uuid.UUID(proposal_id)
    except ValueError as e:
        raise ConfirmError(ConfirmationFailure.NOT_FOUND, {"error": "proposal not found"}) from e
    row = await repository.get_owned(pid, identity.user_id)
    if row is None:
        raise ConfirmError(ConfirmationFailure.NOT_FOUND, {"error": "proposal not found"})
    return row


def public(row: dict) -> dict:
    return {
        "proposal_id": str(row["proposal_id"]),
        "subject": row["subject"],
        "description": row["description"],
        "content_hash": row["content_hash"],
        "state": row["state"],
        "ticket_id": row["ticket_id"],
        "dialog": row["dialog_id"].split(":", 1)[1],
    }


@dataclass
class ConfirmProposal:
    repository: ProposalRepository
    domain: NimbusDeskClient
    settings: AgentSettings
    traces: TraceRepository
    actor: AuthenticatedActor

    async def execute(self, proposal_id: str, content_hash: str) -> dict:
        row = await get_proposal(self.repository, self.actor.identity, proposal_id)
        if content_hash != row["content_hash"]:
            raise ConfirmError(
                ConfirmationFailure.CONFLICT,
                {"error": "content changed: confirm the current proposal text", "state": row["state"]},
            )
        if row["state"] == ProposalState.PENDING:
            if await self.repository.confirm_pending(row["proposal_id"]):
                row["state"] = ProposalState.CONFIRMED
            else:
                # Параллельное подтверждение или замена проекта.
                row = await get_proposal(self.repository, self.actor.identity, proposal_id)
        if row["state"] == ProposalState.CREATED:
            return {**public(row), "replayed": True}
        if row["state"] != ProposalState.CONFIRMED:
            raise ConfirmError(
                ConfirmationFailure.CONFLICT,
                {
                    "error": "proposal was replaced by a newer one; confirm the new proposal",
                    "state": row["state"],
                },
            )
        return await self._write(row, proposal_id)

    async def _write(self, row: dict, proposal_id: str) -> dict:
        tracer = Tracer(self.traces, row["request_id"])
        # state = confirmed: подтверждение уже зафиксировано, запись разрешена
        key = f"proposal-{row['proposal_id']}"
        attempts = []
        rt = self.settings.runtime

        async def write_once():
            attempt = len(attempts) + 1
            try:
                ticket = await self.domain.create_ticket(
                    self.actor.token, key, row["subject"], row["description"]
                )
            except DomainFailure as error:
                if error.response_status is not None:
                    attempts.append({"attempt": attempt, "status": error.response_status})
                else:
                    attempts.append({"attempt": attempt, "error": str(error)})
                raise
            attempts.append({"attempt": attempt, "status": ticket.response_status})
            return ticket

        retry = AsyncRetrying(
            stop=stop_after_attempt(rt.write_retries),
            wait=wait_incrementing(start=rt.write_retry_backoff_s, increment=rt.write_retry_backoff_s),
            retry=retry_if_exception(lambda error: isinstance(error, DomainFailure) and error.retryable),
            reraise=True,
        )
        try:
            ticket = await retry(write_once)
        except DomainFailure as error:
            if not error.retryable:
                await self.repository.record_error(row["proposal_id"], f"http {error.response_status}")
                raise ConfirmError(
                    ConfirmationFailure.REJECTED,
                    {"error": f"NimbusDesk rejected the ticket: {error}", "state": ProposalState.CONFIRMED},
                    error.response_status,
                ) from error
            await self.repository.record_error(row["proposal_id"], str(attempts[-1])[:200], len(attempts))
            await tracer.record(
                "confirm",
                {
                    "proposal_id": proposal_id,
                    "idempotency_key": key,
                    "attempts": attempts,
                    "result": "unknown",
                },
                status="error",
            )
            raise ConfirmError(
                ConfirmationFailure.UNKNOWN,
                {
                    "error": "NimbusDesk did not confirm the write; repeat the confirm command — it will not create a duplicate",
                    "state": "unknown",
                    "proposal_id": proposal_id,
                    "attempts": attempts,
                },
            ) from error

        await self.repository.mark_created(row["proposal_id"], ticket.ticket_id, len(attempts))
        await tracer.record(
            "confirm",
            {
                "proposal_id": proposal_id,
                "idempotency_key": key,
                "attempts": attempts,
                "ticket_id": ticket.ticket_id,
                "replayed_by_domain": ticket.replayed,
            },
        )
        return {
            **public({**row, "state": ProposalState.CREATED, "ticket_id": ticket.ticket_id}),
            "replayed": ticket.replayed,
            "attempts": attempts,
        }
