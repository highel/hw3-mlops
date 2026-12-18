from typing import Protocol

from nimbus.nimbusdesk.application.commands.create_ticket import CreateTicketCommand
from nimbus.nimbusdesk.application.results.create_ticket import CreateTicketResult


class TicketWrites(Protocol):
    async def create_or_replay(self, command: CreateTicketCommand, fingerprint: str) -> CreateTicketResult:
        """Атомарно создать обращение или вернуть результат идентичного запроса."""
        ...

    async def take_fault(self) -> str | None:
        """Использовать один запланированный имитируемый сбой."""
        ...
