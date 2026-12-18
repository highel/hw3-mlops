from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class FaultSet:
    mode: Literal["off", "drop_after_commit", "delay_after_commit", "fail_before_commit"]
    count: int = 1
