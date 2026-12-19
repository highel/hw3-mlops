"""Проверка bearer-токена. Идентичность берётся только из токена."""

from __future__ import annotations

import hmac
import os
from http import HTTPStatus

from nimbus.api.http import RequestError
from nimbus.config import Identity, token_map


def identity_from_header(authorization: str | None = None) -> Identity:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise RequestError(HTTPStatus.UNAUTHORIZED, "missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    for known, ident in token_map().items():
        if hmac.compare_digest(known, token):
            return ident
    raise RequestError(HTTPStatus.UNAUTHORIZED, "invalid token")


def require_admin(x_admin_secret: str | None = None) -> None:
    secret = os.environ.get("NIMBUS_ADMIN_SECRET", "")
    if not secret or not x_admin_secret or not hmac.compare_digest(secret, x_admin_secret):
        raise RequestError(HTTPStatus.FORBIDDEN, "admin secret required")


class AdminAccess:
    """Доступ к административным операциям после проверки секрета запроса."""
