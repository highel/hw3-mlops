"""Репозиторий состояния учебного экземпляра NimbusDesk."""

from psycopg_pool import AsyncConnectionPool

from nimbus.config import Identity, load_service_state
from nimbus.nimbusdesk.infrastructure.seed import seed_domain


class ServiceState:
    def __init__(self, pool: AsyncConnectionPool):
        self._pool = pool

    async def check_database(self) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("SELECT 1")

    async def account(self, actor: Identity) -> dict | None:
        async with self._pool.connection() as conn:
            org = await (
                await conn.execute("SELECT * FROM domain.organizations WHERE org_id=%s", (actor.org_id,))
            ).fetchone()
            user = await (
                await conn.execute("SELECT login, role FROM domain.users WHERE user_id=%s", (actor.user_id,))
            ).fetchone()
        if org is None:
            return None
        return {
            "org_id": org["org_id"],
            "organization": org["name"],
            "plan": org["plan"],
            "region": org["region"],
            "seats": org["seats"],
            "seats_used": org["seats_used"],
            "storage_used_gib": org["storage_used_gib"],
            "billing_status": org["billing_status"],
            "renewal_date": org["renewal_date"].isoformat() if org["renewal_date"] else None,
            "storage_limit_gib": org["storage_limit_gib"],
            "tenant_id": org["org_id"],
            "user": user,
        }

    async def services(self) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute("SELECT service_id, name FROM domain.services ORDER BY 1")
            ).fetchall()

    async def status(self, org_id: str, service_id: str) -> dict | None:
        async with self._pool.connection() as conn:
            row = await (
                await conn.execute(
                    """SELECT s.service_id, sv.name, s.status, s.incident_id, s.message, s.updated_at, o.region
                       FROM domain.organizations o
                       JOIN domain.service_status s ON s.region = o.region
                       JOIN domain.services sv ON sv.service_id = s.service_id
                       WHERE o.org_id=%s AND s.service_id=%s""",
                    (org_id, service_id),
                )
            ).fetchone()
        if row is not None and row["updated_at"] is not None:
            row["updated_at"] = row["updated_at"].isoformat()
        return row

    async def own_ticket(self, actor: Identity, ticket_id: str) -> dict | None:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT * FROM domain.tickets WHERE ticket_id=%s AND org_id=%s AND user_id=%s",
                    (ticket_id, actor.org_id, actor.user_id),
                )
            ).fetchone()

    async def set_fault(self, mode: str, count: int) -> None:
        async with self._pool.connection() as conn:
            if mode == "off":
                await conn.execute("DELETE FROM domain.faults WHERE name='tickets'")
            else:
                await conn.execute(
                    "INSERT INTO domain.faults VALUES ('tickets', %s, %s) "
                    "ON CONFLICT (name) DO UPDATE SET mode=EXCLUDED.mode, remaining=EXCLUDED.remaining",
                    (mode, count),
                )

    async def reset(self) -> None:
        await seed_domain(self._pool, load_service_state(), drop_created=True)

    async def admin_tickets(self) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT ticket_id, user_id, org_id, subject, idempotency_key, seeded FROM domain.tickets ORDER BY 1"
                )
            ).fetchall()
