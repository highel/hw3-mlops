"""Состояния и события публичного протокола запросов агента."""

from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel

from nimbus.config import Identity


@dataclass(frozen=True)
class AuthenticatedActor:
    identity: Identity
    token: str = field(repr=False)


class RequestState(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    LIMIT_EXCEEDED = "limit_exceeded"


class ProposalState(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    CREATED = "created"
    SUPERSEDED = "superseded"


class ChatEvent(StrEnum):
    START = "start"
    TEXT = "text"
    TOOL = "tool"
    PROPOSAL = "proposal"
    SOURCES = "sources"
    FINISH = "finish"


class BudgetExceeded(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ToolNeed(StrEnum):
    ACCOUNT = "account"
    STATUS = "status"
    TICKET = "ticket"
    PROPOSAL = "proposal"


class NeedsResponse(BaseModel):
    needs: list[ToolNeed]


@dataclass
class RunResult:
    state: RequestState = RequestState.RUNNING
    reason: str | None = None
    text: str = ""
    ttft_ms: int | None = None
    usage: dict = field(default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0, "llm_calls": 0})
    sources: list[dict] = field(default_factory=list)
    proposal: dict | None = None


@dataclass(frozen=True)
class NewChatRequest:
    request_id: UUID
    user_id: str
    dialog_id: str
    idempotency_key: str
    message_hash: str
    message: str
    config_version: dict


@dataclass(frozen=True)
class TicketProposal:
    proposal_id: UUID
    user_id: str
    org_id: str
    dialog_id: str
    request_id: UUID
    subject: str
    description: str
    content_hash: str
