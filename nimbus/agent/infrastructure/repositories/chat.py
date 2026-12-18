"""Репозиторий запросов и диалогов в PostgreSQL."""

from uuid import UUID

import psycopg
from operetta.ddd import ConflictError
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from nimbus.agent.contracts import NewChatRequest, RequestState, RunResult


class PostgresChatRepository:
    def __init__(self, pool: AsyncConnectionPool):
        self._pool = pool

    async def find_previous(self, dialog_id: str, user_id: str, name: str, key: str) -> dict | None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO dialogs (dialog_id, user_id, name) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (dialog_id, user_id, name),
            )
            return await (
                await conn.execute(
                    "SELECT * FROM agent_requests WHERE user_id=%s AND idempotency_key=%s",
                    (user_id, key),
                )
            ).fetchone()

    async def begin(self, request: NewChatRequest, stale_request_s: int) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE agent_requests SET state=%s, reason='abandoned (process restart)', finished_at=now() "
                "WHERE dialog_id=%s AND state=%s AND created_at < now() - make_interval(secs => %s)",
                (RequestState.FAILED, request.dialog_id, RequestState.RUNNING, stale_request_s),
            )
            try:
                await conn.execute(
                    """INSERT INTO agent_requests (request_id, user_id, dialog_id, idempotency_key, message_hash, message,
                           state, config_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        request.request_id,
                        request.user_id,
                        request.dialog_id,
                        request.idempotency_key,
                        request.message_hash,
                        request.message,
                        RequestState.RUNNING,
                        Jsonb(request.config_version),
                    ),
                )
            except psycopg.errors.UniqueViolation as e:
                if e.diag.constraint_name == "agent_requests_one_running":
                    raise ConflictError("another request in this dialog is running") from e
                raise ConflictError("idempotency key conflict") from e

    async def finish(
        self, request_id: UUID, dialog_id: str, message: str, result: RunResult, duration_ms: int, usage: dict
    ) -> bool:
        async with self._pool.connection() as conn, conn.transaction():
            updated = await conn.execute(
                """UPDATE agent_requests SET state=%s, reason=%s, finished_at=now(), ttft_ms=%s, duration_ms=%s,
                       usage=%s, final_text=%s, sources=%s, proposal_id=%s
                       WHERE request_id=%s AND state=%s""",
                (
                    result.state,
                    result.reason,
                    result.ttft_ms,
                    duration_ms,
                    Jsonb(usage),
                    result.text or None,
                    Jsonb(result.sources),
                    result.proposal["proposal_id"] if result.proposal else None,
                    request_id,
                    RequestState.RUNNING,
                ),
            )
            if updated.rowcount == 0:
                return False
            if result.state == RequestState.COMPLETED:
                await conn.execute(
                    "INSERT INTO messages (dialog_id, request_id, role, content) VALUES (%s,%s,'user',%s)",
                    (dialog_id, request_id, message),
                )
                await conn.execute(
                    "INSERT INTO messages (dialog_id, request_id, role, content) VALUES (%s,%s,'assistant',%s)",
                    (dialog_id, request_id, result.text),
                )
        return True

    async def get_owned(self, request_id: UUID, user_id: str) -> dict | None:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT * FROM agent_requests WHERE request_id=%s AND user_id=%s", (request_id, user_id)
                )
            ).fetchone()

    async def messages(self, dialog_id: str, limit: int | None = None) -> list[dict]:
        async with self._pool.connection() as conn:
            if limit is None:
                return await (
                    await conn.execute(
                        "SELECT role, content, created_at FROM messages WHERE dialog_id=%s ORDER BY message_id",
                        (dialog_id,),
                    )
                ).fetchall()
            return await (
                await conn.execute(
                    "SELECT role, content, created_at FROM (SELECT * FROM messages WHERE dialog_id=%s "
                    "ORDER BY message_id DESC LIMIT %s) t ORDER BY message_id",
                    (dialog_id, limit),
                )
            ).fetchall()
