from collections.abc import AsyncIterator

from aiohttp import web
from dishka import Provider, Scope, provide
from psycopg_pool import AsyncConnectionPool

from nimbus.api.auth import AdminAccess, identity_from_header, require_admin
from nimbus.config import Identity
from nimbus.nimbusdesk.application.ports.ticket_writes import TicketWrites
from nimbus.nimbusdesk.application.usecases.create_ticket import CreateTicket
from nimbus.nimbusdesk.infrastructure.repositories.service_state import ServiceState
from nimbus.nimbusdesk.infrastructure.repositories.tickets import PostgresTicketWrites
from nimbus.storage.db import database_pool


class NimbusDeskProvider(Provider):
    writes = provide(PostgresTicketWrites, provides=TicketWrites, scope=Scope.APP)
    create_ticket = provide(CreateTicket, scope=Scope.APP)
    service_state = provide(ServiceState, scope=Scope.APP)

    @provide(scope=Scope.APP)
    async def pool(self) -> AsyncIterator[AsyncConnectionPool]:
        async with database_pool() as pool:
            yield pool

    @provide(scope=Scope.REQUEST)
    def actor(self, request: web.Request) -> Identity:
        return identity_from_header(request.headers.get("Authorization"))

    @provide(scope=Scope.REQUEST)
    def admin(self, request: web.Request) -> AdminAccess:
        require_admin(request.headers.get("X-Admin-Secret"))
        return AdminAccess()
