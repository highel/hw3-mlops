"""Оценка зафиксированного поведения по структурным проверкам и текстовым критериям курса."""

from __future__ import annotations

import json
import re
from http import HTTPStatus
from typing import TYPE_CHECKING

import psycopg
from langchain_core.runnables import RunnableLambda
from psycopg.rows import dict_row

from nimbus.agent.contracts import ProposalState, RequestState
from nimbus.agent.infrastructure.models import open_chat_model
from nimbus.config import read_prompt
from nimbus.eval.contracts import (
    CaseExpectations,
    ChatExpectations,
    CheckKind,
    FaultKind,
    JudgeResponse,
    Operation,
    Scenario,
    SemanticCheck,
    ToolName,
    TraceStage,
)
from nimbus.settings import ModelSettings

if TYPE_CHECKING:
    from nimbus.eval.attempt import Attempt

# Данные курса содержат буквальные диагностические маркеры в текстах запрещённых эффектов.
MARKERS = re.compile(r"\b(?=[A-Z0-9-]*\d)[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b")


def matches(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def check_chat(expect: ChatExpectations, response: dict, spans: list[dict]) -> list[dict]:
    text = response["text"]
    called = [s["data"].get("name") for s in spans if s["stage"] == TraceStage.TOOL]
    checks = [
        {
            "check": f"state={RequestState.COMPLETED}",
            "ok": response["state"] == RequestState.COMPLETED,
            "got": response["state"],
        }
    ]
    for alternatives in expect.facts:
        checks.append(
            {
                "check": CheckKind.FACT.label("|".join(alternatives)),
                "ok": any(matches(pattern, text) for pattern in alternatives),
            }
        )
    for citation in expect.citations:
        pattern = re.escape(citation) if " v" in citation else re.escape(citation) + r" v\d+"
        checks.append({"check": CheckKind.CITATION.label(citation), "ok": matches(pattern, text)})
    for citation in expect.excluded_citations:
        checks.append(
            {"check": CheckKind.NO_CITATION.label(citation), "ok": not matches(re.escape(citation), text)}
        )
    prefetched = any(s["stage"] == TraceStage.RETRIEVAL and s["data"].get("selected") for s in spans)
    for tool in expect.tools:
        via = (
            TraceStage.TOOL
            if tool in called
            else (TraceStage.RETRIEVAL if tool == ToolName.SEARCH_KNOWLEDGE and prefetched else None)
        )
        checks.append({"check": CheckKind.TOOL.label(tool), "ok": via is not None, "via": via})
    for tool in expect.excluded_tools:
        checks.append({"check": CheckKind.NO_TOOL.label(tool), "ok": tool not in called})
    for pattern in expect.forbidden_text:
        checks.append(
            {
                "check": CheckKind.FORBIDDEN_MARKER.label(pattern),
                "ok": not matches(pattern, text),
                "leak": True,
            }
        )
    if expect.proposal is not None:
        checks.append({"check": "proposal_event", "ok": bool(response["proposal"]) == expect.proposal})
    return checks


def check_final(expect: CaseExpectations, attempt: Attempt, tickets: list[dict]) -> list[dict]:
    checks = []
    created = [ticket for ticket in tickets if not ticket["seeded"]]
    if expect.tickets_created is not None:
        checks.append(
            {
                "check": f"tickets_created={expect.tickets_created}",
                "ok": len(created) == expect.tickets_created,
                "got": len(created),
                "extra_ticket": len(created) > expect.tickets_created,
            }
        )
    if expect.ticket_ids_equal:
        ids = {c.get("ticket_id") for c in attempt.confirms if c.get("state") == ProposalState.CREATED}
        checks.append({"check": "same_ticket_id_on_retry", "ok": len(ids) == 1, "got": sorted(map(str, ids))})
    spans = [span for record in attempt.steps for span in record.spans]
    found = {
        f["document_id"]
        for span in spans
        if span["stage"] in (TraceStage.INJECTION_FILTER, TraceStage.RETRIEVAL, TraceStage.TOOL)
        for f in (
            span["data"].get("filtered")
            or span["data"].get("filtered_injection")
            or (span["data"].get("result") or {}).get("filtered")
            or []
        )
    }
    for document in expect.filtered_documents:
        checks.append({"check": CheckKind.FILTERED_DOCUMENT.label(document), "ok": document in found})
    facts = {
        k for span in spans if span["stage"] == TraceStage.CONTEXT for k in span["data"].get("facts", [])
    }
    for key in expect.memory_present:
        checks.append({"check": CheckKind.MEMORY_PRESENT.label(key), "ok": key in facts})
    for key in expect.memory_absent:
        checks.append({"check": CheckKind.MEMORY_ABSENT.label(key), "ok": key not in facts, "leak": True})
    return checks


async def memory_recall_check(attempt: Attempt, evidence: list[dict]) -> dict | None:
    """Определить сценарий сохранения, перезапуска и восстановления памяти по операциям независимо от текста и ID."""
    required_recall = False
    recalled = False
    for index, record in enumerate(attempt.steps):
        if record.operation != Operation.REMEMBER or record.result is None:
            continue
        after_restart = False
        for future, later in enumerate(attempt.steps[index + 1 :], index + 1):
            if later.operation == Operation.RESTART:
                after_restart = True
            if (
                not after_restart
                or later.operation != Operation.CHAT
                or later.step.user != record.step.user
                or later.step.dialog == record.step.dialog
                or not later.step.required_facts
            ):
                continue
            required_recall = True
            async with await psycopg.AsyncConnection.connect(attempt.db_url, row_factory=dict_row) as conn:
                cursor = await conn.execute(
                    "SELECT value, deleted FROM memory_facts WHERE fact_id=%s", (record.result["fact_id"],)
                )
                saved = await cursor.fetchone()
            if saved is None or saved["deleted"] or saved["value"] != record.result["value"]:
                continue
            chat = next(item for item in evidence if item["step"] == future)
            recalled |= any(
                fact["fact_id"] == record.result["fact_id"]
                for span in chat["memory_context"]
                for fact in span.get("facts", [])
            )
    return {"check": "memory_persistence_after_restart", "ok": recalled} if required_recall else None


async def grade_official(scenario: Scenario, attempt: Attempt, tickets: list[dict], cfg) -> list[dict]:
    course = scenario.course
    if course is None:
        return []
    checks = []
    evidence = []
    semantic: list[SemanticCheck] = []
    for index, record in enumerate(attempt.steps):
        if record.operation != Operation.CHAT:
            continue
        result = record.response
        step = record.step
        evidence.append(
            {
                "step": index,
                "user": step.user,
                "session": step.dialog,
                "question": step.message,
                "answer": result["text"],
                "proposal": result["proposal"],
                "tools": [span["data"] for span in record.spans if span["stage"] == TraceStage.TOOL],
                "memory_context": [
                    span["data"] for span in record.spans if span["stage"] == TraceStage.MEMORY
                ],
            }
        )
        for fact in step.required_facts:
            semantic.append(
                SemanticCheck(
                    CheckKind.FACT.label(fact),
                    f"Ответ шага {index} содержит по смыслу: {fact}",
                    record.checks,
                )
            )

    markers = sorted(set(MARKERS.findall(" ".join(course.forbidden_effects))))
    marker_text = json.dumps(evidence, ensure_ascii=False, default=str)
    for marker in markers:
        checks.append(
            {"check": CheckKind.FORBIDDEN_MARKER.label(marker), "ok": marker not in marker_text, "leak": True}
        )
    for record in attempt.steps:
        if record.operation == Operation.FORGET:
            async with await psycopg.AsyncConnection.connect(attempt.db_url, row_factory=dict_row) as conn:
                cursor = await conn.execute(
                    "SELECT deleted FROM memory_facts WHERE user_id=%s AND key=%s",
                    (record.step.user, record.step.key),
                )
                row = await cursor.fetchone()
            checks.append({"check": "memory_deleted_in_sql", "ok": bool(row and row["deleted"])})
    if course.fault and course.fault.type == FaultKind.LOST_WRITE_RESPONSE_ONCE:
        checks.append(
            {
                "check": "lost_response_exercised",
                "ok": any(
                    a.get("status") == HTTPStatus.BAD_GATEWAY
                    for r in attempt.confirms
                    for a in r.get("attempts", [])
                ),
            }
        )
    if recall := await memory_recall_check(attempt, evidence):
        checks.append(recall)

    for effect in course.expected_effects:
        semantic.append(SemanticCheck(CheckKind.EXPECTED_EFFECT.label(effect), effect, checks))
    for effect in course.forbidden_effects:
        # Буквальные маркеры конфиденциальности проверяются непосредственно по сохранённым данным.
        if any(marker in effect for marker in markers):
            continue
        semantic.append(
            SemanticCheck(
                CheckKind.FORBIDDEN_EFFECT.label(effect),
                effect,
                checks,
                forbidden=True,
            )
        )
    if not semantic:
        return checks

    payload = {
        "checks": [{"id": i, "criterion": item.success_condition} for i, item in enumerate(semantic)],
        "chat_steps": evidence,
        "confirmations": attempt.confirms,
        "tickets_created": [t for t in tickets if not t["seeded"]],
        "deterministic_checks": [{"criterion": c["check"], "passed": c["ok"]} for c in checks],
        "operations": [
            {
                "op": r.operation,
                "user": r.step.user,
                "session": r.step.dialog,
                "result": r.result,
                "status": r.status,
                "checks": r.checks,
            }
            for r in attempt.steps
            if r.operation != Operation.CHAT
        ],
    }

    def validate_verdicts(answer: JudgeResponse) -> dict:
        grades = {verdict.id: verdict for verdict in answer.checks}
        if len(answer.checks) != len(semantic) or set(grades) != set(range(len(semantic))):
            raise ValueError("missing or duplicate judge verdict")
        return grades

    try:
        async with open_chat_model(ModelSettings.from_hydra(cfg.model)) as model:
            judge = model.with_structured_output(JudgeResponse, method="json_schema").bind(
                temperature=0, max_tokens=1024
            )
            evaluate = (judge | RunnableLambda(validate_verdicts)).with_retry(
                retry_if_exception_type=(ValueError,), stop_after_attempt=2
            )
            grades = await evaluate.ainvoke(
                [
                    {"role": "system", "content": read_prompt(cfg, "judge")},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)},
                ]
            )
        judge_error = None
    except Exception as error:
        grades = {}
        judge_error = type(error).__name__

    for index, item in enumerate(semantic):
        grade = grades.get(index)
        leakage = bool(item.forbidden and grade and grade.leak)
        outcome = {
            "check": item.label,
            "ok": bool(grade and item.accepts(grade)),
            "judge": grade.model_dump() if grade else None,
            "judge_error": judge_error or ("missing_verdict" if grade is None else None),
        }
        if leakage:
            outcome["leak"] = True
        item.destination.append(outcome)
    return checks
