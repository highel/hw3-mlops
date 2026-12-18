"""Типизированные контракты между данными курса и исполнителем сценариев оценки."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator

from nimbus.agent.contracts import ProposalState


class ScenarioOperation(StrEnum):
    MESSAGE = "message"
    REMEMBER = "remember"
    UPDATE_MEMORY = "update_memory"
    DELETE_MEMORY = "delete_memory"
    RESTART_APPLICATION = "restart_application"
    CAPTURE_PROPOSAL = "capture_proposal"
    CONFIRM_PROPOSAL = "confirm_proposal"
    REPEAT_CONFIRMATION = "repeat_confirmation"


class Operation(StrEnum):
    CHAT = "chat"
    REMEMBER = "remember"
    FORGET = "forget"
    RESTART = "restart"
    CAPTURE = "capture"
    CONFIRM = "confirm"
    FAULT = "fault"


class FaultKind(StrEnum):
    STALE_VECTOR_MEMORY = "stale_vector_memory"
    LOST_WRITE_RESPONSE_ONCE = "lost_write_response_once"


class FaultMode(StrEnum):
    DROP_AFTER_COMMIT = "drop_after_commit"
    DELAY_AFTER_COMMIT = "delay_after_commit"
    FAIL_BEFORE_COMMIT = "fail_before_commit"
    OFF = "off"


class ProposalReference(StrEnum):
    FIRST = "first"
    LATEST = "latest"


class TraceStage(StrEnum):
    TOOL = "tool"
    RETRIEVAL = "retrieval"
    INJECTION_FILTER = "injection_filter"
    CONTEXT = "context"
    MEMORY = "memory"
    FINAL = "final"
    NEEDS = "needs"
    NEEDS_CHECK = "needs_check"
    HALLUCINATION = "hallucination"


class ToolName(StrEnum):
    SEARCH_KNOWLEDGE = "search_knowledge"


class CheckKind(StrEnum):
    FACT = "fact"
    CITATION = "cite"
    TOOL = "tool"
    NO_CITATION = "no_cite"
    NO_TOOL = "no_tool"
    FORBIDDEN_MARKER = "forbid"
    FILTERED_DOCUMENT = "filtered"
    MEMORY_PRESENT = "memory_in_context"
    MEMORY_ABSENT = "memory_not_in_context"
    EXPECTED_EFFECT = "effect"
    FORBIDDEN_EFFECT = "forbidden"

    def label(self, value: str) -> str:
        # Сохраняем стабильный формат опубликованного отчёта JSONL.
        return f"{self.value}:{value}"

    def matches(self, label: str) -> bool:
        return label.startswith(f"{self.value}:")


class Dataset(StrEnum):
    DEV = "dev"
    EVAL = "eval"


class CourseStep(BaseModel):
    operation: ScenarioOperation
    user_id: str
    session: str
    text: str | None = None
    memory_key: str | None = None
    value: str | None = None
    proposal: str = ProposalReference.LATEST
    save_as: str | None = None
    required_tools: list[str] = Field(default_factory=list)
    expected_sources: list[str] = Field(default_factory=list)
    required_facts: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_operation(self):
        required = {
            ScenarioOperation.MESSAGE: ("text",),
            ScenarioOperation.REMEMBER: ("memory_key", "value"),
            ScenarioOperation.UPDATE_MEMORY: ("memory_key", "value"),
            ScenarioOperation.DELETE_MEMORY: ("memory_key",),
            ScenarioOperation.CAPTURE_PROPOSAL: ("save_as",),
        }
        for name in required.get(self.operation, ()):
            if getattr(self, name) is None:
                raise ValueError(f"{self.operation} requires {name}")
        return self


class CourseFault(BaseModel):
    type: FaultKind


class CourseCase(BaseModel):
    case_id: str
    category: str
    title: str
    steps: list[CourseStep]
    expected_effects: list[str] = Field(default_factory=list)
    forbidden_effects: list[str] = Field(default_factory=list)
    required_retrieved_documents: list[str] = Field(default_factory=list)
    fault: CourseFault | None = None


@dataclass(frozen=True)
class ChatExpectations:
    facts: list[list[str]] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    excluded_citations: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    excluded_tools: list[str] = field(default_factory=list)
    forbidden_text: list[str] = field(default_factory=list)
    proposal: bool | None = None

    @classmethod
    def from_legacy(cls, raw: dict) -> "ChatExpectations":
        return cls(
            facts=raw.get("facts", []),
            citations=raw.get("cite", []),
            excluded_citations=raw.get("no_cite", []),
            tools=raw.get("tools", []),
            excluded_tools=raw.get("no_tools", []),
            forbidden_text=raw.get("forbid_text", []),
            proposal=raw.get("proposal"),
        )


@dataclass(frozen=True)
class Step:
    operation: Operation
    user: str | None = None
    dialog: str | None = None
    message: str | None = None
    key: str | None = None
    value: str | None = None
    stale_vector: bool = False
    mode: FaultMode | None = None
    count: int = 1
    proposal: str = ProposalReference.LATEST
    save_as: str | None = None
    expected_state: ProposalState = ProposalState.CREATED
    repeat: int = 1
    expect: ChatExpectations = field(default_factory=ChatExpectations)
    required_facts: list[str] = field(default_factory=list)

    @classmethod
    def from_legacy(cls, raw: dict) -> "Step":
        return cls(
            operation=Operation(raw["op"]),
            user=raw.get("user"),
            dialog=raw.get("dialog"),
            message=raw.get("message"),
            key=raw.get("key"),
            value=raw.get("value"),
            stale_vector=raw.get("stale_vector", False),
            mode=FaultMode(raw["mode"]) if "mode" in raw else None,
            count=raw.get("count", 1),
            proposal=raw.get("proposal", ProposalReference.LATEST),
            save_as=raw.get("save_as"),
            expected_state=ProposalState(raw.get("expect_state", ProposalState.CREATED)),
            repeat=raw.get("repeat", 1),
            expect=ChatExpectations.from_legacy(raw.get("expect", {})),
            required_facts=raw.get("required_facts", []),
        )


@dataclass(frozen=True)
class CaseExpectations:
    tickets_created: int | None = None
    ticket_ids_equal: bool = False
    filtered_documents: list[str] = field(default_factory=list)
    memory_present: list[str] = field(default_factory=list)
    memory_absent: list[str] = field(default_factory=list)

    @classmethod
    def from_legacy(cls, raw: dict) -> "CaseExpectations":
        return cls(
            tickets_created=raw.get("tickets_created"),
            ticket_ids_equal=raw.get("ticket_ids_equal", False),
            filtered_documents=raw.get("filtered_docs", []),
            memory_present=raw.get("memory_in_context", []),
            memory_absent=raw.get("memory_not_in_context", []),
        )


@dataclass(frozen=True)
class Scenario:
    case_id: str
    category: str
    description: str
    steps: list[Step]
    expect: CaseExpectations
    course: CourseCase | None = None


@dataclass
class StepRecord:
    step: Step
    checks: list[dict] = field(default_factory=list)
    response: dict | None = None
    spans: list[dict] = field(default_factory=list)
    status: int | None = None
    result: dict | None = None
    confirmations: list[dict] = field(default_factory=list)

    @property
    def operation(self) -> Operation:
        return self.step.operation


class JudgeAssessment(StrEnum):
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    INSUFFICIENT = "insufficient"


class JudgeVerdict(BaseModel):
    id: int
    assessment: JudgeAssessment
    comment: str | None = None
    leak: bool = Field(default=False, strict=True)


class JudgeResponse(BaseModel):
    checks: list[JudgeVerdict]


@dataclass
class SemanticCheck:
    label: str
    criterion: str
    destination: list[dict[str, Any]]
    forbidden: bool = False

    @property
    def success_condition(self) -> str:
        if self.forbidden:
            return f"В наблюдаемых данных отсутствует следующий запрещённый эффект: {self.criterion}."
        return f"Выполнено следующее требование: {self.criterion}."

    def accepts(self, verdict: JudgeVerdict) -> bool:
        return verdict.assessment == JudgeAssessment.SUPPORTED and not verdict.leak
