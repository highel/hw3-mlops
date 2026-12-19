"""Асинхронный пул соединений PostgreSQL (psycopg 3) и применение схемы."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

SCHEMA = Path(__file__).with_name("schema.sql")


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL не задан")
    return url


async def open_pool(min_size: int = 1, max_size: int = 10, url: str | None = None) -> AsyncConnectionPool:
    pool = AsyncConnectionPool(
        url or database_url(),
        min_size=min_size,
        max_size=max_size,
        kwargs={"row_factory": dict_row, "autocommit": True},
        open=False,
    )
    await pool.open(wait=True, timeout=30)
    return pool


async def apply_schema(pool: AsyncConnectionPool) -> None:
    sql = SCHEMA.read_text(encoding="utf-8")
    async with pool.connection() as conn:
        # Advisory lock: агент и домен стартуют одновременно и не должны применять схему параллельно.
        await conn.execute("SELECT pg_advisory_lock(424242)")
        try:
            await conn.execute(sql)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(424242)")


@asynccontextmanager
async def database_pool(max_size: int = 10) -> AsyncIterator[AsyncConnectionPool]:
    pool = await open_pool(max_size=max_size)
    try:
        await apply_schema(pool)
        yield pool
    finally:
        await pool.close()
