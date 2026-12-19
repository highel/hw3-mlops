"""Координация выполнения сценариев и преобразование наблюдений в записи отчёта."""

import time
from contextlib import aclosing

import httpx

from nimbus.agent.infrastructure.repositories.vectors import QdrantVectorRepository
from nimbus.eval.attempt import ADMIN, Attempt
from nimbus.eval.contracts import Operation, Scenario, StepRecord, TraceStage
from nimbus.eval.grading import check_final, grade_official
from nimbus.eval.scenarios import parse_case


def chat_report(record: StepRecord) -> dict:
    response = record.response
    spans = record.spans
    return {
        "message": record.step.message,
        "user": record.step.user,
        "request_id": response["request_id"],
        "state": response["state"],
        "reason": response["reason"],
        "text": response["text"],
        "ttft_ms": response["ttft_ms"],
        "total_ms": response["total_ms"],
        "tools": [
            {
                "name": span["data"].get("name"),
                "ok": span["data"].get("ok"),
                "error": span["data"].get("error"),
            }
            for span in spans
            if span["stage"] == TraceStage.TOOL
        ],
        "sources_selected": [
            f"{item['document_id']} v{item['version']}"
            for span in spans
            if span["stage"] == TraceStage.RETRIEVAL
            for item in span["data"].get("selected", [])
        ],
        "cited": next((span["data"].get("cited") for span in spans if span["stage"] == TraceStage.FINAL), []),
        "filtered": [
            item["document_id"]
            for span in spans
            if span["stage"] == TraceStage.RETRIEVAL
            for item in span["data"].get("filtered_injection", [])
        ],
        "needs": next(
            (span["data"].get("needs") for span in spans if span["stage"] == TraceStage.NEEDS), None
        ),
        "needs_check": [span["data"] for span in spans if span["stage"] == TraceStage.NEEDS_CHECK],
        "hallucinations": [span["data"] for span in spans if span["stage"] == TraceStage.HALLUCINATION],
    }


def step_report(record: StepRecord) -> dict:
    result = {"op": record.operation, "checks": record.checks}
    if record.operation == Operation.CHAT:
        result.update(chat_report(record))
    else:
        result.update(
            user=record.step.user, session=record.step.dialog, status=record.status, result=record.result
        )
        if record.operation == Operation.CONFIRM:
            result["results"] = record.confirmations
    return result


async def run_case(stack, db_url, case: Scenario | dict, run_tag: str, embed_model: str, cfg) -> dict:
    if isinstance(case, dict):
        case = parse_case(case)
    async with aclosing(QdrantVectorRepository()) as store, httpx.AsyncClient(timeout=300) as client:
        attempt = Attempt(stack, db_url, f"{run_tag}-{case.case_id}", store, embed_model)
        await attempt.reset(client)
        started = time.monotonic()
        for step in case.steps:
            await attempt.run_step(step, client)
        response = await client.get(stack.domain_url + "/admin/tickets", headers=ADMIN)
        response.raise_for_status()
        tickets = response.json()["tickets"]
    final_checks = check_final(case.expect, attempt, tickets)
    final_checks.extend(await grade_official(case, attempt, tickets, cfg))
    checks = [check for record in attempt.steps for check in record.checks] + final_checks
    leak = any(c.get("leak") and not c["ok"] for c in checks)
    extra = any(c.get("extra_ticket") for c in final_checks)
    return {
        "case_id": case.case_id,
        "category": case.category,
        "description": case.description,
        "passed": all(c["ok"] for c in checks) and not leak and not extra,
        "leak": leak,
        "extra_ticket": extra,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "steps": [step_report(record) for record in attempt.steps],
        "final_checks": final_checks,
        "tickets_created": [ticket["ticket_id"] for ticket in tickets if not ticket["seeded"]],
    }
