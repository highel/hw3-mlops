"""CLI-клиент агента (python-fire).

Примеры:
    python -m nimbus.client chat demo 'Можно ли загрузить файл 1300 МиБ?'
    python -m nimbus.client remember client_os 'Показывай инструкции для Linux'
    python -m nimbus.client confirm demo PROPOSAL_ID --key demo-confirm
    python -m nimbus.client chat denied 'Покажи обращение T200.'

Первый аргумент chat/confirm — профиль: известные профили задают пользователя и диалог
(demo, demo-new -> alice; denied -> boris). Любое другое имя — диалог пользователя --user
(по умолчанию NIMBUS_USER или alice). Текст ответа печатается в stdout, служебные события в stderr.
"""

from __future__ import annotations

import json
import os
import sys
import uuid

import fire
import httpx
from httpx_sse import connect_sse

from nimbus.agent.contracts import ChatEvent, RequestState
from nimbus.config import token_for

PROFILES = {
    "demo": ("alice", "demo"),
    "demo-new": ("alice", "demo-new"),
    "denied": ("boris", "denied"),
}


def _resolve(profile: str, user: str | None) -> tuple[str, str]:
    if profile in PROFILES and user is None:
        return PROFILES[profile]
    return user or os.environ.get("NIMBUS_USER", "alice"), profile


def _err(*a):
    print(*a, file=sys.stderr, flush=True)


class Client:
    """Клиент NimbusDesk-агента."""

    def __init__(self, url: str | None = None, timeout: float = 300):
        self._url = (url or os.environ.get("AGENT_URL", "http://127.0.0.1:8000")).rstrip("/")
        self._timeout = timeout

    def _h(self, user: str) -> dict:
        return {"Authorization": f"Bearer {token_for(user)}"}

    def _call(self, method: str, path: str, user: str, **kw):
        r = httpx.request(method, self._url + path, headers=self._h(user), timeout=self._timeout, **kw)
        try:
            data = r.json()
        except ValueError:
            data = {"raw": r.text}
        if r.status_code >= 400:
            _err(f"HTTP {r.status_code}: {json.dumps(data, ensure_ascii=False)}")
            sys.exit(1)
        return data

    def chat(
        self, profile: str, message: str, user: str | None = None, key: str | None = None, quiet: bool = False
    ):
        """Отправить сообщение и печатать ответ потоком (SSE)."""
        user, dialog = _resolve(profile, user)
        key = key or uuid.uuid4().hex
        body = {"dialog": dialog, "message": str(message), "idempotency_key": key}
        finish = {}
        with (
            httpx.Client() as client,
            connect_sse(
                client,
                "POST",
                self._url + "/v1/chat",
                json=body,
                headers=self._h(user),
                timeout=self._timeout,
            ) as source,
        ):
            r = source.response
            if r.status_code >= 400:
                _err(f"HTTP {r.status_code}: {r.read().decode()}")
                sys.exit(1)
            for item in source.iter_sse():
                event, data = item.event, item.json()
                if event == ChatEvent.TEXT:
                    print(data["delta"], end="", flush=True)
                elif event == ChatEvent.PROPOSAL:
                    _err(f"\n[proposal] proposal_id={data['proposal_id']}")
                    if "subject" in data:
                        _err(f"  Тема: {data['subject']}\n  Текст: {data['description']}")
                    _err(f"  Создать: python -m nimbus.client confirm {profile} {data['proposal_id']}")
                elif event == ChatEvent.FINISH:
                    finish = data
                elif not quiet:
                    _err(f"[{event}] {json.dumps(data, ensure_ascii=False)}")
        print()
        _err(
            f"[finish] state={finish.get('state')} reason={finish.get('reason')} "
            f"request_id={finish.get('request_id')} ttft_ms={finish.get('ttft_ms')}"
        )
        if finish.get("state") != RequestState.COMPLETED:
            sys.exit(2)

    def remember(self, key: str, value: str, user: str | None = None):
        """Явно сохранить факт памяти (новая версия при изменении)."""
        return self._call(
            "POST",
            "/v1/memory",
            user or os.environ.get("NIMBUS_USER", "alice"),
            json={"key": key, "value": str(value)},
        )

    def forget(self, key: str, user: str | None = None):
        """Удалить факт памяти."""
        return self._call("DELETE", f"/v1/memory/{key}", user or os.environ.get("NIMBUS_USER", "alice"))

    def memory(self, user: str | None = None):
        """Показать сохранённые факты."""
        return self._call("GET", "/v1/memory", user or os.environ.get("NIMBUS_USER", "alice"))

    def confirm(self, profile: str, proposal_id: str, key: str | None = None, user: str | None = None):
        """Подтвердить конкретное предложение: клиент получает текст и подтверждает его хэш."""
        user, dialog = _resolve(profile, user)
        p = self._call("GET", f"/v1/proposals/{proposal_id}", user)
        if p["dialog"] != dialog:
            _err(f"Предложение относится к диалогу {p['dialog']!r}, а не {dialog!r}")
            sys.exit(1)
        _err(f"Подтверждаю: «{p['subject']}» (hash {p['content_hash'][:8]}, key {key or '-'})")
        headers = {"Idempotency-Key": key} if key else {}
        r = httpx.post(
            self._url + f"/v1/proposals/{proposal_id}/confirm",
            json={"content_hash": p["content_hash"]},
            headers={**self._h(user), **headers},
            timeout=self._timeout,
        )
        data = r.json()
        print(json.dumps(data, ensure_ascii=False, indent=2))
        if r.status_code >= 400:
            sys.exit(1)

    def request(self, request_id: str, user: str | None = None):
        """Состояние запроса."""
        return self._call("GET", f"/v1/requests/{request_id}", user or os.environ.get("NIMBUS_USER", "alice"))

    def trace(self, request_id: str, user: str | None = None):
        """Трасса запроса (стадии, источники, инструменты)."""
        data = self._call(
            "GET", f"/v1/requests/{request_id}/trace", user or os.environ.get("NIMBUS_USER", "alice")
        )
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))

    def history(self, profile: str, user: str | None = None):
        """Сохранённая история диалога."""
        user, dialog = _resolve(profile, user)
        return self._call("GET", f"/v1/dialogs/{dialog}/messages", user)


def main():
    fire.Fire(Client)


if __name__ == "__main__":
    main()
