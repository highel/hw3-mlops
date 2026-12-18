from http import HTTPStatus

from aiohttp import web
from dishka import FromDishka
from operetta.integrations.aiohttp.annotations import FromBody

from nimbus.api.auth import identity_from_header
from nimbus.api.http import RequestError
from nimbus.nimbusdesk.api.dto.ticket import CreateTicketBody
from nimbus.nimbusdesk.api.mappers.ticket import CreateTicketMapper
from nimbus.nimbusdesk.application.usecases.create_ticket import CreateTicket


async def create_ticket(
    request: web.Request, body: FromBody[CreateTicketBody], use_case: FromDishka[CreateTicket]
) -> web.Response:
    actor = identity_from_header(request.headers.get("Authorization"))
    key = request.headers.get("Idempotency-Key", "")
    if not 8 <= len(key) <= 200:
        raise RequestError(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid idempotency key")
    result = await use_case.execute(CreateTicketMapper.from_dto(body, actor, key))
    return web.json_response(
        CreateTicketMapper.to_dto(result), status=HTTPStatus.OK if result.replayed else HTTPStatus.CREATED
    )
