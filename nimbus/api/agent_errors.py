"""Преобразование прикладных ошибок агента в HTTP-ответы."""

from http import HTTPStatus

from aiohttp import web

from nimbus.agent.chat import ChatRejected, ChatRejection
from nimbus.agent.proposals import ConfirmationFailure, ConfirmError


def confirmation_status(error) -> int:
    return {
        ConfirmationFailure.NOT_FOUND: HTTPStatus.NOT_FOUND,
        ConfirmationFailure.CONFLICT: HTTPStatus.CONFLICT,
        ConfirmationFailure.REJECTED: error.upstream_status or HTTPStatus.BAD_REQUEST,
        ConfirmationFailure.UNKNOWN: HTTPStatus.BAD_GATEWAY,
    }[error.failure]


@web.middleware
async def agent_errors(request, handler):
    try:
        return await handler(request)
    except ChatRejected as error:
        status = {
            ChatRejection.CONFLICT: HTTPStatus.CONFLICT,
            ChatRejection.USER_LIMIT: HTTPStatus.TOO_MANY_REQUESTS,
            ChatRejection.CAPACITY: HTTPStatus.SERVICE_UNAVAILABLE,
        }[error.reason]
        return web.json_response({"detail": str(error)}, status=status)
    except ConfirmError as error:
        return web.json_response(error.body, status=confirmation_status(error))
