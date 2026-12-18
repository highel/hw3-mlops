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
        seq: int,
        stage: str,
        started_at: datetime,
        duration_ms: int | None,
        status: str,
        data: dict,
    ) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO trace_spans (request_id, seq, stage, started_at, duration_ms, status, data) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb)",
                (
                    request_id,
                    seq,
                    stage,
                    started_at,
                    duration_ms,
                    status,
                    json.dumps(data, ensure_ascii=False, default=str),
                ),
            )

    async def list_spans(self, request_id: UUID) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT seq, stage, started_at, duration_ms, status, data FROM trace_spans "
                    "WHERE request_id=%s ORDER BY seq",
                    (request_id,),
                )
            ).fetchall()

    async def last_sequence(self, request_id: UUID) -> int:
        async with self._pool.connection() as conn:
            row = await (
                await conn.execute(
                    "SELECT coalesce(max(seq),0) AS m FROM trace_spans WHERE request_id=%s", (request_id,)
                )
            ).fetchone()
        return row["m"]
