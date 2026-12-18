"""Вспомогательные функции HTTP-ответов для адаптеров Operetta."""

import json
from dataclasses import field
from datetime import date
from http import HTTPStatus
from uuid import UUID

from aiohttp import web
from mashumaro import field_options
from operetta.integrations.aiohttp.errors import InvalidJSONBodyError, InvalidQueryParamsError


def strict_string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("expected a JSON string")
    return value


def text_field():
    # Стандартный декодер строк Mashumaro преобразует числа и null в строки.
    return field(metadata=field_options(deserialize=strict_string))


class RequestError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status


@web.middleware
async def request_errors(request, handler):
    try:
        return await handler(request)
    except RequestError as error:
        return web.json_response({"detail": str(error)}, status=error.status)
    except (InvalidJSONBodyError, InvalidQueryParamsError) as error:
        return web.json_response(
            {"detail": error.details or error.message}, status=HTTPStatus.UNPROCESSABLE_ENTITY
        )


def _encode(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def json_response(data, *, status: int = HTTPStatus.OK) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda value: json.dumps(value, default=_encode))
