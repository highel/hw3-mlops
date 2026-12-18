from dataclasses import asdict

from nimbus.config import Identity
from nimbus.nimbusdesk.api.dto.ticket import CreateTicketBody
from nimbus.nimbusdesk.application.commands.create_ticket import CreateTicketCommand
from nimbus.nimbusdesk.application.results.create_ticket import CreateTicketResult
from nimbus.nimbusdesk.domain.value_objects.ticket_draft import TicketDraft


def ticket_payload(row: dict) -> dict:
    return {
        "ticket_id": row["ticket_id"],
        "subject": row["subject"],
        "description": row["description"],
        "status": row["status"],
        "priority": row["priority"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        "resolution": row["resolution"],
        "service_id": row.get("service_id"),
    }


class CreateTicketMapper:
    @staticmethod
    def from_dto(body: CreateTicketBody, actor: Identity, key: str) -> CreateTicketCommand:
        return CreateTicketCommand(
            actor.user_id, actor.org_id, key, TicketDraft(body.subject, body.description, body.priority)
        )

    @staticmethod
    def to_dto(result: CreateTicketResult) -> dict:
        return {**ticket_payload(asdict(result.ticket)), "replayed": result.replayed}
