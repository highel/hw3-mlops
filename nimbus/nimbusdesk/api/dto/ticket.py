from dataclasses import dataclass
from typing import Literal

from nimbus.api.http import text_field


@dataclass(frozen=True)
class CreateTicketBody:
    subject: str = text_field()
    description: str = text_field()
    priority: Literal["low", "normal", "high"] = "normal"
