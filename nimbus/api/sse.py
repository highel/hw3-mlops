"""Кодирование событий агента для транспорта aiohttp."""

import json
from collections.abc import AsyncIterator
from contextlib import aclosing

from aiohttp import web


async def sse_response(
    request: web.Request, events: AsyncIterator[bytes], **headers: str
) -> web.StreamResponse:
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream", **headers})
    async with aclosing(events):
        try:
            await response.prepare(request)
            async for event in events:
                await response.write(event)
            await response.write_eof()
        except ConnectionResetError:
            pass
    return response


def sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n".encode()
