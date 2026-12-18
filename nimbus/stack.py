"""Локальный стенд из двух процессов Operetta (домен + агент) на выделенной БД.

Используется контрактными тестами и оценочным раннером: каждый прогон получает свою базу
в том же PostgreSQL, а «перезапуск агента» — это настоящий новый процесс с той же БД.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
from tenacity import RetryError, Retrying, retry_if_result, stop_after_delay, wait_fixed


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def with_dbname(url: str, dbname: str) -> str:
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, "/" + dbname, p.query, p.fragment))


def ensure_database(base_url: str, dbname: str, recreate: bool = False) -> str:
    admin = with_dbname(base_url, "postgres")
    with psycopg.connect(admin, autocommit=True) as conn:
        if recreate:
            conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (dbname,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{dbname}"')
    return with_dbname(base_url, dbname)


class LocalStack:
    def __init__(self, database_url: str, env: dict | None = None, log_dir: str | None = None):
        self.database_url = database_url
        self.domain_port = free_port()
        self.agent_port = free_port()
        self.domain_url = f"http://127.0.0.1:{self.domain_port}"
        self.agent_url = f"http://127.0.0.1:{self.agent_port}"
        self.env = {**os.environ, **(env or {}), "DATABASE_URL": database_url, "DOMAIN_URL": self.domain_url}
        self.log_dir = log_dir
        self.procs: dict[str, subprocess.Popen] = {}
        self.restarts = 0

    def _spawn(self, name: str, port: int):
        out = open(os.path.join(self.log_dir, f"{name}.log"), "ab") if self.log_dir else subprocess.DEVNULL
        self.procs[name] = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "nimbus.bootstrap.serve",
                name,
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            env=self.env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )

    def _wait(self, url: str, name: str, timeout: float = 60):
        def ready() -> bool:
            if self.procs[name].poll() is not None:
                message = f"{name} exited with {self.procs[name].returncode}"
                if self.log_dir:
                    log_file = Path(self.log_dir) / f"{name}.log"
                    message += "\n" + log_file.read_text(errors="replace")[-4000:]
                raise RuntimeError(message)
            try:
                status = httpx.get(url + "/health", timeout=2).status_code
                return status in (HTTPStatus.OK, HTTPStatus.SERVICE_UNAVAILABLE)
            except httpx.HTTPError:
                return False

        retry = Retrying(
            stop=stop_after_delay(timeout),
            wait=wait_fixed(0.3),
            retry=retry_if_result(lambda ready: not ready),
        )
        try:
            retry(ready)
        except RetryError as error:
            raise RuntimeError(f"{name} did not start") from error

    def start(self):
        self._spawn("domain", self.domain_port)
        self._wait(self.domain_url, "domain")
        self.start_agent()
        return self

    def start_agent(self):
        self._spawn("agent", self.agent_port)
        self._wait(self.agent_url, "agent")

    def stop_agent(self):
        p = self.procs.pop("agent", None)
        if p:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()

    def restart_agent(self):
        """Новый процесс агента с той же БД: проверка сохранения диалогов и памяти."""
        self.stop_agent()
        self.start_agent()
        self.restarts += 1

    def stop(self):
        self.stop_agent()
        for p in self.procs.values():
            p.terminate()
            p.wait(10)
        self.procs.clear()
