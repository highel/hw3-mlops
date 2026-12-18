from dataclasses import dataclass
from typing import Literal

from operetta.ddd import ValidationError

Priority = Literal["low", "normal", "high"]


@dataclass(frozen=True)
class TicketDraft:
    subject: str
    description: str
    priority: Priority

    def __post_init__(self) -> None:
        if not 3 <= len(self.subject) <= 200 or not 3 <= len(self.description) <= 4000:
            raise ValidationError("Ticket subject or description is outside the allowed length")
        if self.priority not in ("low", "normal", "high"):
            raise ValidationError("Unsupported ticket priority")
