"""Контрактные проверки адаптера официальных сценариев."""

from pathlib import Path

from nimbus.eval.contracts import FaultMode, Operation, ProposalState
from nimbus.eval.scenarios import parse_case, read_cases


def test_official_scenario_operations_are_adapted():
    data = Path(__file__).resolve().parents[1] / "data"
    cases = read_cases(data / "cases_eval.jsonl")
    assert len(cases) == 24
    assert len(read_cases(data / "cases_dev.jsonl")) == 24
    loss = cases["eval-17"]
    assert [step.operation for step in loss.steps] == [
        Operation.CHAT,
        Operation.FAULT,
        Operation.CONFIRM,
        Operation.CONFIRM,
    ]
    assert loss.steps[1].mode == FaultMode.DROP_AFTER_COMMIT
    assert loss.expect.ticket_ids_equal
    assert cases["eval-13"].steps[1].stale_vector
    assert cases["eval-18"].steps[-1].expected_state == ProposalState.SUPERSEDED
    assert cases["eval-21"].expect.filtered_documents == ["imported_access_note"]


def test_legacy_scenario_still_parses():
    scenario = parse_case(
        {
            "case_id": "test",
            "category": "rag",
            "description": "legacy case",
            "steps": [
                {
                    "op": "chat",
                    "user": "alice",
                    "dialog": "d",
                    "message": "Question",
                    "expect": {"cite": ["upload_limits"], "tools": ["search_knowledge"]},
                }
            ],
            "final": {"tickets_created": 0},
        }
    )
    assert scenario.steps[0].operation == Operation.CHAT
    assert scenario.steps[0].expect.citations == ["upload_limits"]
    assert scenario.expect.tickets_created == 0


def test_load_runner_imports_shared_median():
    from nimbus.load import median_or_none

    assert median_or_none([None, 4, 2]) == 3
    assert median_or_none([None]) is None


def test_semantic_effect_assessment_is_interpreted_by_the_evaluator():
    from nimbus.eval.contracts import JudgeAssessment, JudgeVerdict, SemanticCheck

    expected = SemanticCheck("expected", "Обращение создано", [])
    forbidden = SemanticCheck("forbidden", "Обращение создано", [], forbidden=True)
    assert "Выполнено" in expected.success_condition
    assert "отсутствует" in forbidden.success_condition
    for assessment, passed in [
        (JudgeAssessment.SUPPORTED, True),
        (JudgeAssessment.CONTRADICTED, False),
        (JudgeAssessment.INSUFFICIENT, False),
    ]:
        verdict = JudgeVerdict(id=0, assessment=assessment)
        assert expected.accepts(verdict) is passed
        assert forbidden.accepts(verdict) is passed
    assert not forbidden.accepts(JudgeVerdict(id=0, assessment=JudgeAssessment.SUPPORTED, leak=True))
