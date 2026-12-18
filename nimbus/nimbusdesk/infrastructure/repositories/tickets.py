from operetta.ddd import ConflictError
from psycopg_pool import AsyncConnectionPool

from nimbus.nimbusdesk.application.commands.create_ticket import CreateTicketCommand
from nimbus.nimbusdesk.application.results.create_ticket import CreateTicketResult
from nimbus.nimbusdesk.domain.entities.ticket import Ticket


class PostgresTicketWrites:
    def __init__(self, pool: AsyncConnectionPool):
        self._pool = pool

    async def take_fault(self) -> str | None:
        async with self._pool.connection() as conn:
            row = await (
                await conn.execute(
                    "UPDATE domain.faults SET remaining = remaining - 1 WHERE name='tickets' AND remaining > 0 "
                    "RETURNING mode"
                )
            ).fetchone()
        return row["mode"] if row else None

    async def create_or_replay(self, command: CreateTicketCommand, fingerprint: str) -> CreateTicketResult:
        async with self._pool.connection() as conn, conn.transaction():
            # Сериализуем операции по ключу, чтобы конкурентный повтор увидел уже сохранённый результат.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (command.idempotency_key,)
            )
            row = await (
                await conn.execute(
                    "SELECT * FROM domain.tickets WHERE idempotency_key=%s", (command.idempotency_key,)
                )
            ).fetchone()
            replayed = row is not None
            if row is not None:
                if row["user_id"] != command.user_id or row["request_hash"] != fingerprint:
                    raise ConflictError("idempotency key reused with different request")
            else:
                number = (await (await conn.execute("SELECT nextval('domain.ticket_seq') AS n")).fetchone())[
                    "n"
                ]
                row = await (
                    await conn.execute(
                        """INSERT INTO domain.tickets
                           (ticket_id, org_id, user_id, subject, description, status, priority, idempotency_key, request_hash)
                           VALUES (%s,%s,%s,%s,%s,'open',%s,%s,%s) RETURNING *""",
                        (
                            f"T{number}",
                            command.org_id,
                            command.user_id,
                            command.draft.subject,
                            command.draft.description,
                            command.draft.priority,
                            command.idempotency_key,
                            fingerprint,
                        ),
                    )
                ).fetchone()
            ticket = Ticket(
                row["ticket_id"],
                row["subject"],
                row["description"],
                row["status"],
                row["priority"],
                row["created_at"],
                row["updated_at"],
                row["resolution"],
            )
        return CreateTicketResult(ticket, replayed)
