"""HTTP-операции чтения и административные методы."""

import re
from dataclasses import asdict
from http import HTTPStatus

from aiohttp import web
from dishka import FromDishka
from operetta.integrations.aiohttp.annotations import FromBody, FromPath

from nimbus.api.auth import AdminAccess
from nimbus.api.http import RequestError
from nimbus.config import Identity
from nimbus.nimbusdesk.api.dto.fault import FaultSet
from nimbus.nimbusdesk.api.mappers.ticket import ticket_payload
from nimbus.nimbusdesk.infrastructure.repositories.service_state import ServiceState

TICKET_RE = re.compile(r"^T\d{3,7}$")


async def health(request: web.Request, state: FromDishka[ServiceState]) -> web.Response:
    await state.check_database()
    return web.json_response({"status": "ok"})


async def get_account(
    request: web.Request, actor: FromDishka[Identity], state: FromDishka[ServiceState]
) -> web.Response:
    account = await state.account(actor)
    if account is None:
        raise RequestError(HTTPStatus.NOT_FOUND, "organization not found")
    return web.json_response(account)


async def list_services(
    request: web.Request, _actor: FromDishka[Identity], state: FromDishka[ServiceState]
) -> web.Response:
    return web.json_response({"services": await state.services()})


async def get_status(
    request: web.Request,
    actor: FromDishka[Identity],
    service_id: FromPath[str],
    state: FromDishka[ServiceState],
) -> web.Response:
    status = await state.status(actor.org_id, service_id)
    if status is None:
        raise RequestError(HTTPStatus.NOT_FOUND, "unknown service")
    return web.json_response(status)


async def get_ticket(
    request: web.Request,
    actor: FromDishka[Identity],
    ticket_id: FromPath[str],
    state: FromDishka[ServiceState],
) -> web.Response:
    if not TICKET_RE.fullmatch(ticket_id):
        raise RequestError(HTTPStatus.UNPROCESSABLE_ENTITY, "bad ticket id")
    row = await state.own_ticket(actor, ticket_id)
    if row is None:
        raise RequestError(HTTPStatus.NOT_FOUND, "ticket not found")
    return web.json_response(ticket_payload(row))


async def set_fault(
    request: web.Request,
    _admin: FromDishka[AdminAccess],
    body: FromBody[FaultSet],
    state: FromDishka[ServiceState],
) -> web.Response:
    if not 0 <= body.count <= 100:
        raise RequestError(HTTPStatus.UNPROCESSABLE_ENTITY, "count out of range")
    await state.set_fault(body.mode, body.count)
    return web.json_response({"ok": True, **asdict(body)})


async def reset(
    request: web.Request, _admin: FromDishka[AdminAccess], state: FromDishka[ServiceState]
) -> web.Response:
    await state.reset()
    return web.json_response({"ok": True})


async def admin_tickets(
    request: web.Request, _admin: FromDishka[AdminAccess], state: FromDishka[ServiceState]
) -> web.Response:
    return web.json_response({"tickets": await state.admin_tickets()})
