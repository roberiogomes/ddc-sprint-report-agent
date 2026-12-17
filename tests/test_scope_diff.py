"""Testes unitários para o cálculo determinístico de diff de escopo."""

from __future__ import annotations

from src.scope_diff import compute_scope_diff, is_issue_done


def _make_issue(
    key: str,
    summary: str = "Sample task",
    status_category_key: str = "done",
    status_category: str = "Done",
    story_points: float | None = None,
) -> dict:
    return {
        "key": key,
        "summary": summary,
        "status_category_key": status_category_key,
        "status_category": status_category,
        "story_points": story_points,
    }


def test_compute_scope_diff_with_baseline() -> None:
    start_issues = [
        _make_issue("DDC-101", "Done planned", "done", "Done", story_points=5),
        _make_issue("DDC-102", "Carried over", "indeterminate", "In Progress", story_points=3),
        _make_issue("DDC-103", "Removed mid-sprint", "new", "To Do", story_points=2),
    ]
    final_issues = [
        _make_issue("DDC-101", "Done planned", "done", "Done", story_points=5),
        _make_issue("DDC-102", "Carried over", "indeterminate", "In Progress", story_points=3),
        _make_issue("DDC-104", "Added urgent bug", "done", "Done", story_points=1),
        _make_issue("DDC-105", "Added still open", "new", "To Do", story_points=2),
    ]

    result = compute_scope_diff(start_issues, final_issues)

    assert result.baseline_available is True
    assert result.planned_count == 3
    assert result.final_count == 4
    assert [i["key"] for i in result.completed] == ["DDC-101", "DDC-104"]
    assert [i["key"] for i in result.added] == ["DDC-104", "DDC-105"]
    assert [i["key"] for i in result.removed] == ["DDC-103"]
    assert [i["key"] for i in result.carried_over] == ["DDC-102", "DDC-105"]
    assert result.completion_rate_pct == 50.0
    assert result.metrics == {
        "baseline_available": True,
        "total_planned": 3,
        "total_final": 4,
        "delivered": 2,
        "added": 2,
        "removed": 1,
        "carried_over": 2,
        "completion_rate_pct": 50.0,
        "story_points": {
            "planned": 10.0,
            "final": 11.0,
            "delivered": 6.0,
            "added": 3.0,
            "removed": 2.0,
            "carried_over": 5.0,
        },
    }


def test_compute_scope_diff_degraded_mode_without_snapshot() -> None:
    final_issues = [
        _make_issue("DDC-201", "Finished", "done", "Done"),
        _make_issue("DDC-202", "Blocked", "indeterminate", "In Progress"),
    ]

    result = compute_scope_diff(start_issues=None, final_issues=final_issues)

    assert result.baseline_available is False
    assert result.planned_count is None
    assert result.final_count == 2
    assert result.added == []
    assert result.removed == []
    assert [i["key"] for i in result.completed] == ["DDC-201"]
    assert [i["key"] for i in result.carried_over] == ["DDC-202"]
    assert result.metrics["added"] is None
    assert result.metrics["removed"] is None
    assert result.metrics["carried_over"] == 1


def test_compute_scope_diff_empty_sprint() -> None:
    result = compute_scope_diff(start_issues=[], final_issues=[])

    assert result.baseline_available is True
    assert result.planned_count == 0
    assert result.final_count == 0
    assert result.completion_rate_pct == 0.0


def test_is_issue_done_supports_nested_jira_payload() -> None:
    nested_done = {"fields": {"status": {"statusCategory": {"key": "done", "name": "Done"}}}}
    nested_open = {
        "fields": {"status": {"statusCategory": {"key": "indeterminate", "name": "In Progress"}}}
    }

    assert is_issue_done(nested_done) is True
    assert is_issue_done(nested_open) is False


def test_cancelled_or_aborted_issues_are_classified_as_removed() -> None:
    start_issues = [
        {**_make_issue("DDC-2080", "Filter test", "done", "Done", story_points=2), "status": "Aborted"},
        {**_make_issue("DDC-2081", "Valid test", "done", "Done", story_points=3), "status": "Done"},
    ]
    result = compute_scope_diff(start_issues, start_issues)

    assert [i["key"] for i in result.completed] == ["DDC-2081"]
    assert [i["key"] for i in result.removed] == ["DDC-2080"]
    assert result.carried_over == []
    assert result.metrics["delivered"] == 1
    assert result.metrics["removed"] == 1
    assert result.metrics["story_points"]["delivered"] == 3.0
    assert result.metrics["story_points"]["removed"] == 2.0
