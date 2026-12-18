from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, eq=False)
class Ticket:
    ticket_id: str
    subject: str
    description: str
    status: str
    priority: str
    created_at: datetime
    updated_at: datetime
    resolution: str | None
