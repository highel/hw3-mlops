import re
from dataclasses import dataclass
from http import HTTPStatus

from nimbus.api.http import RequestError, text_field

NAME = re.compile(r"[\w.\-]+")


def _check(value: str, field: str, minimum: int, maximum: int, *, name: bool = False) -> None:
    if (
        not isinstance(value, str)
        or not minimum <= len(value) <= maximum
        or (name and not NAME.fullmatch(value))
    ):
        raise RequestError(HTTPStatus.UNPROCESSABLE_ENTITY, f"invalid {field}")


@dataclass(frozen=True)
class ChatIn:
    dialog: str = text_field()
    message: str = text_field()
    idempotency_key: str = text_field()

    def validate(self) -> None:
        _check(self.dialog, "dialog", 1, 64, name=True)
        _check(self.message, "message", 1, 4000)
        _check(self.idempotency_key, "idempotency_key", 8, 128)


@dataclass(frozen=True)
class MemoryIn:
    key: str = text_field()
    value: str = text_field()

    def validate(self) -> None:
        _check(self.key, "key", 1, 64, name=True)
        _check(self.value, "value", 1, 500)


@dataclass(frozen=True)
class ConfirmIn:
    content_hash: str = text_field()

    def validate(self) -> None:
        _check(self.content_hash, "content_hash", 8, 64)
