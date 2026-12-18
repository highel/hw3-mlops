from dataclasses import dataclass

from nimbus.nimbusdesk.domain.entities.ticket import Ticket


@dataclass(frozen=True)
class CreateTicketResult:
    ticket: Ticket
    replayed: bool
