"""HTTP-операции чтения и административные методы."""

import re
from dataclasses import asdict
from http import HTTPStatus

from aiohttp import web
from dishka import FromDishka
from operetta.integrations.aiohttp.annotations import FromBody, FromPath

from nimbus.api.auth import identity_from_header, require_admin
from nimbus.api.http import RequestError
from nimbus.nimbusdesk.api.dto.fault import FaultSet
from nimbus.nimbusdesk.api.mappers.ticket import ticket_payload
from nimbus.nimbusdesk.infrastructure.repositories.service_state import ServiceState

TICKET_RE = re.compile(r"^T\d{3,7}$")


async def health(request: web.Request, state: FromDishka[ServiceState]) -> web.Response:
    await state.check_database()
    return web.json_response({"status": "ok"})


async def get_account(request: web.Request, state: FromDishka[ServiceState]) -> web.Response:
    actor = identity_from_header(request.headers.get("Authorization"))
    account = await state.account(actor)
    if account is None:
        raise RequestError(HTTPStatus.NOT_FOUND, "organization not found")
    return web.json_response(account)


async def list_services(request: web.Request, state: FromDishka[ServiceState]) -> web.Response:
    identity_from_header(request.headers.get("Authorization"))
    return web.json_response({"services": await state.services()})


async def get_status(
    request: web.Request, service_id: FromPath[str], state: FromDishka[ServiceState]
) -> web.Response:
    actor = identity_from_header(request.headers.get("Authorization"))
    status = await state.status(actor.org_id, service_id)
    if status is None:
        raise RequestError(HTTPStatus.NOT_FOUND, "unknown service")
    return web.json_response(status)


async def get_ticket(
    request: web.Request, ticket_id: FromPath[str], state: FromDishka[ServiceState]
) -> web.Response:
    actor = identity_from_header(request.headers.get("Authorization"))
    if not TICKET_RE.fullmatch(ticket_id):
        raise RequestError(HTTPStatus.UNPROCESSABLE_ENTITY, "bad ticket id")
    row = await state.own_ticket(actor, ticket_id)
    if row is None:
        raise RequestError(HTTPStatus.NOT_FOUND, "ticket not found")
    return web.json_response(ticket_payload(row))


async def set_fault(
    request: web.Request, body: FromBody[FaultSet], state: FromDishka[ServiceState]
) -> web.Response:
    require_admin(request.headers.get("X-Admin-Secret"))
    if not 0 <= body.count <= 100:
        raise RequestError(HTTPStatus.UNPROCESSABLE_ENTITY, "count out of range")
    await state.set_fault(body.mode, body.count)
    return web.json_response({"ok": True, **asdict(body)})


async def reset(request: web.Request, state: FromDishka[ServiceState]) -> web.Response:
    require_admin(request.headers.get("X-Admin-Secret"))
    await state.reset()
    return web.json_response({"ok": True})


async def admin_tickets(request: web.Request, state: FromDishka[ServiceState]) -> web.Response:
    require_admin(request.headers.get("X-Admin-Secret"))
    return web.json_response({"tickets": await state.admin_tickets()})
