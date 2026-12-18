"""Исходящий порт сервиса NimbusDesk."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class DomainFailureKind(StrEnum):
    NOT_FOUND_OR_FORBIDDEN = "not_found_or_forbidden"
    FORBIDDEN = "forbidden"
    REJECTED = "rejected"
    DEPENDENCY_ERROR = "dependency_error"


class DomainFailure(Exception):
    def __init__(self, kind: DomainFailureKind, detail: str, response_status: int | None = None):
        super().__init__(detail)
        self.kind = kind
        self.response_status = response_status

    @property
    def retryable(self) -> bool:
        return self.kind == DomainFailureKind.DEPENDENCY_ERROR


@dataclass(frozen=True)
class TicketWriteReceipt:
    ticket_id: str
    replayed: bool
    response_status: int


class NimbusDeskClient(Protocol):
    async def available(self) -> bool: ...
    async def account(self, token: str) -> dict: ...
    async def service_status(self, token: str, service_id: str) -> dict: ...
    async def ticket(self, token: str, ticket_id: str) -> dict: ...
    async def create_ticket(
        self, token: str, key: str, subject: str, description: str
    ) -> TicketWriteReceipt: ...
