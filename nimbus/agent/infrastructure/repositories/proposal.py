"""Репозиторий проектов обращений в PostgreSQL."""

from uuid import UUID

from psycopg_pool import AsyncConnectionPool

from nimbus.agent.contracts import ProposalState, TicketProposal


class PostgresProposalRepository:
    def __init__(self, pool: AsyncConnectionPool):
        self._pool = pool

    async def pending(self, user_id: str, dialog_id: str) -> dict | None:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT proposal_id, subject, description FROM proposals WHERE user_id=%s AND dialog_id=%s "
                    "AND state=%s ORDER BY created_at DESC LIMIT 1",
                    (user_id, dialog_id, ProposalState.PENDING),
                )
            ).fetchone()

    async def get_owned(self, proposal_id: UUID, user_id: str) -> dict | None:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT * FROM proposals WHERE proposal_id=%s AND user_id=%s", (proposal_id, user_id)
                )
            ).fetchone()

    async def save_new(self, proposal: TicketProposal) -> None:
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE proposals SET state=%s WHERE user_id=%s AND dialog_id=%s AND state=%s",
                (ProposalState.SUPERSEDED, proposal.user_id, proposal.dialog_id, ProposalState.PENDING),
            )
            await conn.execute(
                """INSERT INTO proposals (proposal_id, user_id, org_id, dialog_id, request_id, subject, description,
                       content_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    proposal.proposal_id,
                    proposal.user_id,
                    proposal.org_id,
                    proposal.dialog_id,
                    proposal.request_id,
                    proposal.subject,
                    proposal.description,
                    proposal.content_hash,
                ),
            )

    async def confirm_pending(self, proposal_id: UUID) -> bool:
        async with self._pool.connection() as conn:
            result = await conn.execute(
                "UPDATE proposals SET state=%s, confirmed_at=now() WHERE proposal_id=%s AND state=%s",
                (ProposalState.CONFIRMED, proposal_id, ProposalState.PENDING),
            )
            return result.rowcount > 0

    async def mark_created(self, proposal_id: UUID, ticket_id: str, attempts: int) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE proposals SET state=%s, ticket_id=%s, completed_at=now(), "
                "attempts=attempts+%s, last_error=NULL WHERE proposal_id=%s",
                (ProposalState.CREATED, ticket_id, attempts, proposal_id),
            )

    async def record_error(self, proposal_id: UUID, error: str, attempts: int = 0) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE proposals SET attempts=attempts+%s, last_error=%s WHERE proposal_id=%s",
                (attempts, error, proposal_id),
            )
