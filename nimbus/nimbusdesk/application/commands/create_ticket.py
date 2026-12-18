from dataclasses import dataclass

from nimbus.nimbusdesk.domain.value_objects.ticket_draft import TicketDraft


@dataclass(frozen=True)
class CreateTicketCommand:
    user_id: str
    org_id: str
    idempotency_key: str
    draft: TicketDraft
