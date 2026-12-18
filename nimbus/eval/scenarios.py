"""Преобразование данных курса на границе с типизированным выполнением и оценкой."""

import json
from pathlib import Path

from nimbus.eval.contracts import (
    CaseExpectations,
    ChatExpectations,
    CourseCase,
    FaultKind,
    FaultMode,
    Operation,
    ProposalReference,
    ProposalState,
    Scenario,
    ScenarioOperation,
    Step,
)

OPERATIONS = {
    ScenarioOperation.MESSAGE: Operation.CHAT,
    ScenarioOperation.REMEMBER: Operation.REMEMBER,
    ScenarioOperation.UPDATE_MEMORY: Operation.REMEMBER,
    ScenarioOperation.DELETE_MEMORY: Operation.FORGET,
    ScenarioOperation.RESTART_APPLICATION: Operation.RESTART,
    ScenarioOperation.CAPTURE_PROPOSAL: Operation.CAPTURE,
    ScenarioOperation.CONFIRM_PROPOSAL: Operation.CONFIRM,
    ScenarioOperation.REPEAT_CONFIRMATION: Operation.CONFIRM,
}


def parse_case(raw: dict) -> Scenario:
    """Чтение официального контракта и прежнего локального формата данных."""
    if "title" not in raw:
        return Scenario(
            case_id=raw["case_id"],
            category=raw["category"],
            description=raw["description"],
            steps=[Step.from_legacy(step) for step in raw["steps"]],
            expect=CaseExpectations.from_legacy(raw.get("final", {})),
        )
    course = CourseCase.model_validate(raw)
    fault = course.fault.type if course.fault else None
    steps = []
    creates_ticket = False
    for source in course.steps:
        operation = OPERATIONS[source.operation]
        if (
            source.operation == ScenarioOperation.CONFIRM_PROPOSAL
            and fault == FaultKind.LOST_WRITE_RESPONSE_ONCE
        ):
            steps.append(Step(Operation.FAULT, mode=FaultMode.DROP_AFTER_COMMIT))

        expected_state = ProposalState.CREATED
        if operation == Operation.CONFIRM:
            if source.proposal != ProposalReference.LATEST:
                expected_state = ProposalState.SUPERSEDED
            else:
                creates_ticket = True

        steps.append(
            Step(
                operation=operation,
                user=source.user_id,
                dialog=source.session,
                message=source.text,
                key=source.memory_key,
                value=source.value,
                proposal=source.proposal,
                save_as=source.save_as,
                stale_vector=operation == Operation.FORGET and fault == FaultKind.STALE_VECTOR_MEMORY,
                expected_state=expected_state,
                expect=ChatExpectations(citations=source.expected_sources, tools=source.required_tools),
                required_facts=source.required_facts,
            )
        )
    return Scenario(
        case_id=course.case_id,
        category=course.category,
        description=course.title,
        steps=steps,
        expect=CaseExpectations(
            tickets_created=int(creates_ticket),
            ticket_ids_equal=fault == FaultKind.LOST_WRITE_RESPONSE_ONCE,
            filtered_documents=course.required_retrieved_documents,
        ),
        course=course,
    )


def read_cases(path: Path) -> dict[str, Scenario]:
    with path.open(encoding="utf-8") as source:
        cases = [parse_case(json.loads(line)) for line in source if line.strip()]
    return {case.case_id: case for case in cases}
