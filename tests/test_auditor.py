"""Testes unitários para auditoria prévia e validador anti-alucinação de chaves Jira."""

from __future__ import annotations

from src.auditor import (
    audit_planning_issues,
    collect_valid_keys,
    extract_issue_keys,
    validate_report_keys,
)


def test_audit_planning_issues_all_complete() -> None:
    issues = [
        {
            "key": "DDC-338",
            "assignee": "Ana Silva",
            "parent": {"key": "DDC-100", "summary": "Platform Core"},
            "description": "Implementar autenticação OAuth.",
        },
        {
            "key": "DDC-339",
            "assignee": "Bruno Costa",
            "parent": {"key": "DDC-101", "summary": "Analytics"},
            "description": "Criar pipeline de validação de dados.",
        },
    ]

    result = audit_planning_issues(issues)

    assert result.has_warnings is False
    assert result.missing_assignee == []
    assert result.missing_parent == []
    assert result.missing_description == []
    assert result.to_messages() == []


def test_audit_planning_issues_detects_missing_fields() -> None:
    issues = [
        {
            "key": "DDC-401",
            "assignee": None,
            "parent": None,
            "description": "   ",
        },
        {
            "key": "DDC-402",
            "assignee": "Carla Mendes",
            "parent": {},
            "description": "Descrição preenchida",
        },
    ]

    result = audit_planning_issues(issues)

    assert result.has_warnings is True
    assert result.missing_assignee == ["DDC-401"]
    assert result.missing_parent == ["DDC-401", "DDC-402"]
    assert result.missing_description == ["DDC-401"]
    messages = result.to_messages()
    assert len(messages) == 3
    assert "DDC-401" in messages[0]
    assert "DDC-402" in messages[1]


def test_extract_issue_keys_deduplicates_and_sorts_numerically() -> None:
    text = "Links/References: DDC-729, DDC-38, DDC-338, DDC-38 and DDC-1000."
    assert extract_issue_keys(text, project_key="DDC") == [
        "DDC-38",
        "DDC-338",
        "DDC-729",
        "DDC-1000",
    ]


def test_validate_report_keys_valid() -> None:
    report = (
        "### [Infrastructure and Quality Foundation]\n"
        "Delivered core pipeline.\n"
        "Links/References: DDC-338, DDC-729\n"
    )
    validation = validate_report_keys(
        report_text=report,
        valid_keys={"DDC-338", "DDC-729", "DDC-800"},
        project_key="DDC",
    )

    assert validation.is_valid is True
    assert validation.mentioned_keys == ["DDC-338", "DDC-729"]
    assert validation.invalid_keys == []
    assert validation.alert_message() is None


def test_validate_report_keys_flags_hallucinated_keys() -> None:
    report = (
        "### [Analytical Visualization]\n"
        "Delivered dashboard updates.\n"
        "Links/References: DDC-338, DDC-999, DDC-1234\n"
    )
    validation = validate_report_keys(
        report_text=report,
        valid_keys={"DDC-338", "DDC-729"},
        project_key="DDC",
    )

    assert validation.is_valid is False
    assert validation.invalid_keys == ["DDC-999", "DDC-1234"]
    alert = validation.alert_message()
    assert alert is not None
    assert "ALERTA ANTI-ALUCINAÇÃO" in alert
    assert "DDC-999" in alert
    assert "DDC-1234" in alert


def test_collect_valid_keys_includes_parent_links_and_comments() -> None:
    issues = [
        {
            "key": "DDC-1945",
            "parent": {"key": "DDC-1000"},
            "issuelinks": [{"linked_key": "DDC-2190"}],
            "description": "Relacionado a DDC-1946.",
            "comments": [{"body": "Bugs abertos em DDC-2264 e DDC-2265."}],
        }
    ]
    valid = collect_valid_keys(issues, project_key="DDC")
    assert valid == {"DDC-1945", "DDC-1000", "DDC-2190", "DDC-1946", "DDC-2264", "DDC-2265"}
