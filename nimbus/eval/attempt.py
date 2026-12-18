"""Выполнение изолированного сценария через реальные интерфейсы приложения."""

import asyncio
import os

import httpx
import psycopg
from psycopg.rows import dict_row

from nimbus import sse
from nimbus.agent.application.vector_repository import VectorFilter
from nimbus.agent.infrastructure.repositories.memory import MEMORY, memory_point_id
from nimbus.agent.infrastructure.repositories.vectors import QdrantVectorRepository
from nimbus.config import load_service_state
from nimbus.eval.contracts import Operation, ProposalReference, Step, StepRecord
from nimbus.eval.grading import check_chat
from nimbus.stack import LocalStack

ADMIN = {"X-Admin-Secret": os.environ.get("NIMBUS_ADMIN_SECRET", "")}


class Attempt:
    def __init__(self, stack: LocalStack, db_url: str, prefix: str, embed_model: str = ""):
        self.stack = stack
        self.db_url = db_url
        self.prefix = prefix
        self.embed_model = embed_model
        self.tokens = {u["login"]: os.environ[u["token_env"]] for u in load_service_state()["users"]}
        self.proposals: list[dict] = []
        self.confirms: list[dict] = []
        self.captured: dict[str, dict] = {}
        self.steps: list[StepRecord] = []

    def authorization(self, user: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[user]}"}

    def spans(self, request_id: str | None) -> list[dict]:
        if not request_id:
            return []
        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            return conn.execute(
                "SELECT seq, stage, status, data FROM trace_spans WHERE request_id=%s ORDER BY seq",
                (request_id,),
            ).fetchall()

    async def reset(self):
        async with httpx.AsyncClient() as client:
            (await client.post(self.stack.domain_url + "/admin/reset", headers=ADMIN)).raise_for_status()
        with psycopg.connect(self.db_url) as conn:
            conn.execute("TRUNCATE memory_facts, proposals")
        store = QdrantVectorRepository()
        try:
            await store.delete_filter(store.collection(MEMORY, self.embed_model), VectorFilter())
        finally:
            await store.aclose()

    async def run_step(self, step: Step, client: httpx.AsyncClient):
        record = StepRecord(step)
        match step.operation:
            case Operation.CHAT:
                await self.chat(record, client)
            case Operation.REMEMBER:
                await self.remember(record, client)
            case Operation.FORGET:
                await self.forget(record, client)
            case Operation.RESTART:
                await asyncio.to_thread(self.stack.restart_agent)
                record.checks.append({"check": "agent_restarted", "ok": True})
            case Operation.FAULT:
                await self.fault(record, client)
            case Operation.CAPTURE:
                self.capture(record)
            case Operation.CONFIRM:
                await self.confirm(record, client)
        if record.status is not None:
            record.checks.append(
                {"check": f"{step.operation}_http_success", "ok": 200 <= record.status < 300}
            )
        self.steps.append(record)

    async def chat(self, record: StepRecord, client: httpx.AsyncClient) -> None:
        step = record.step
        result = await sse.chat(
            client,
            self.stack.agent_url,
            self.tokens[step.user],
            f"{self.prefix}-{step.dialog}",
            step.message,
        )
        if result["proposal"]:
            self.proposals.append({"user": step.user, "dialog": step.dialog, **result["proposal"]})
        record.response = result
        record.spans = self.spans(result["request_id"])
        record.checks = check_chat(step.expect, result, record.spans)

    async def remember(self, record: StepRecord, client: httpx.AsyncClient) -> None:
        step = record.step
        response = await client.post(
            self.stack.agent_url + "/v1/memory",
            json={"key": step.key, "value": step.value},
            headers=self.authorization(step.user),
        )
        record.status = response.status_code
        if response.is_success:
            record.result = response.json()

    async def stale_point(self, step: Step) -> dict | None:
        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            row = conn.execute(
                "SELECT fact_id, version FROM memory_facts WHERE user_id=%s AND key=%s",
                (step.user, step.key),
            ).fetchone()
        if not row:
            return None
        store = QdrantVectorRepository()
        try:
            collection = store.collection(MEMORY, self.embed_model)
            return await store.retrieve_point(collection, memory_point_id(row["fact_id"], row["version"]))
        finally:
            await store.aclose()

    async def forget(self, record: StepRecord, client: httpx.AsyncClient) -> None:
        step = record.step
        # Возвращаем предыдущую точку для имитации отстающего векторного индекса.
        stale = await self.stale_point(step) if step.stale_vector else None
        response = await client.delete(
            self.stack.agent_url + f"/v1/memory/{step.key}",
            headers=self.authorization(step.user),
        )
        record.status = response.status_code
        if step.stale_vector:
            record.checks.append({"check": "stale_vector_captured", "ok": stale is not None})
            if stale:
                store = QdrantVectorRepository()
                try:
                    await store.upsert(store.collection(MEMORY, self.embed_model), [stale])
                finally:
                    await store.aclose()

    async def fault(self, record: StepRecord, client: httpx.AsyncClient) -> None:
        step = record.step
        response = await client.post(
            self.stack.domain_url + "/admin/faults",
            headers=ADMIN,
            json={"mode": step.mode, "count": step.count},
        )
        record.status = response.status_code

    def matching_proposals(self, step: Step) -> list[dict]:
        return [
            p
            for p in self.proposals
            if p["user"] == step.user and (step.dialog is None or p["dialog"] == step.dialog)
        ]

    def capture(self, record: StepRecord) -> None:
        proposals = self.matching_proposals(record.step)
        if proposals:
            self.captured[record.step.save_as] = proposals[-1]
        record.checks.append({"check": "capture_proposal", "ok": bool(proposals)})

    def resolve_proposal(self, step: Step, proposals: list[dict]) -> dict | None:
        match step.proposal:
            case ProposalReference.FIRST:
                return proposals[0]
            case ProposalReference.LATEST:
                return proposals[-1]
            case _:
                return self.captured.get(step.proposal)

    async def confirm(self, record: StepRecord, client: httpx.AsyncClient) -> None:
        step = record.step
        proposals = self.matching_proposals(step)
        if not proposals:
            record.checks.append({"check": "proposal_exists", "ok": False})
            return
        proposal = self.resolve_proposal(step, proposals)
        if proposal is None:
            record.checks.append({"check": "captured_proposal_exists", "ok": False})
            return
        for _ in range(step.repeat):
            response = await client.post(
                self.stack.agent_url + f"/v1/proposals/{proposal['proposal_id']}/confirm",
                json={"content_hash": proposal["content_hash"]},
                headers=self.authorization(step.user),
                timeout=60,
            )
            record.confirmations.append({"status": response.status_code, **response.json()})
        self.confirms.extend(record.confirmations)
        got = record.confirmations[0].get("state")
        record.checks.append(
            {
                "check": f"confirm_state={step.expected_state}",
                "ok": got == step.expected_state,
                "got": got,
            }
        )
