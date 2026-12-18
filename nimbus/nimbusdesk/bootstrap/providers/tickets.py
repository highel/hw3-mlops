from collections.abc import AsyncIterator

from dishka import Provider, Scope, provide
from psycopg_pool import AsyncConnectionPool

from nimbus.nimbusdesk.application.ports.ticket_writes import TicketWrites
from nimbus.nimbusdesk.application.usecases.create_ticket import CreateTicket
from nimbus.nimbusdesk.infrastructure.repositories.service_state import ServiceState
from nimbus.nimbusdesk.infrastructure.repositories.tickets import PostgresTicketWrites
from nimbus.storage.db import apply_schema, open_pool


class NimbusDeskProvider(Provider):
    writes = provide(PostgresTicketWrites, provides=TicketWrites, scope=Scope.APP)
    create_ticket = provide(CreateTicket, scope=Scope.APP)
    service_state = provide(ServiceState, scope=Scope.APP)

    @provide(scope=Scope.APP)
    async def pool(self) -> AsyncIterator[AsyncConnectionPool]:
        pool = await open_pool()
        try:
            await apply_schema(pool)
            yield pool
        finally:
            await pool.close()
