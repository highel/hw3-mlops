"""Репозиторий трасс в PostgreSQL."""

import json
from datetime import datetime
from uuid import UUID

from psycopg_pool import AsyncConnectionPool


class PostgresTraceRepository:
    def __init__(self, pool: AsyncConnectionPool):
        self._pool = pool

    async def append(
        self,
        request_id: UUID,
        stage: str,
        started_at: datetime,
        duration_ms: int | None,
        status: str,
        data: dict,
    ) -> int:
        async with self._pool.connection() as conn, conn.transaction():
            # Чат и параллельные подтверждения продолжают одну трассу.
            # Следующий запрос видит записи предыдущего владельца блокировки.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(request_id),))
            cursor = await conn.execute(
                """INSERT INTO trace_spans (request_id, seq, stage, started_at, duration_ms, status, data)
                   SELECT %s, coalesce(max(seq), 0) + 1, %s, %s, %s, %s, %s::jsonb
                   FROM trace_spans WHERE request_id = %s RETURNING seq""",
                (
                    request_id,
                    stage,
                    started_at,
                    duration_ms,
                    status,
                    json.dumps(data, ensure_ascii=False, default=str),
                    request_id,
                ),
            )
            row = await cursor.fetchone()
            return row["seq"]

    async def list_spans(self, request_id: UUID) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT seq, stage, started_at, duration_ms, status, data FROM trace_spans "
                    "WHERE request_id=%s ORDER BY seq",
                    (request_id,),
                )
            ).fetchall()
