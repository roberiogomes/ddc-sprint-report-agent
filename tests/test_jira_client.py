"""Testes unitários para autenticação do JiraClient (token e session) e parser ADF."""

from __future__ import annotations

from src.config import Settings
from src.jira_client import JiraClient, JiraClientError, adf_to_text, normalize_issue


def _base_settings(**overrides: str) -> Settings:
    data = {
        "jira_base_url": "https://jiracesar.atlassian.net",
        "jira_auth_strategy": "token",
        "jira_user_email": "dev@cesar.org.br",
        "jira_api_token": "secret-token",
        "jira_session_token": "",
        "jira_xsrf_token": "",
        "jira_project_key": "DDC",
        "jira_story_points_field": "",
        "gemini_api_key": "",
        "gemini_model": "gemini-3.5-flash-lite",
        "slack_webhook_url": "",
        "webhook_secret": "",
        "blob_read_write_token": "",
    }
    data.update(overrides)
    return Settings(**data)


def test_jira_client_token_strategy() -> None:
    settings = _base_settings(jira_auth_strategy="token")
    assert settings.is_jira_configured is True

    client = JiraClient.from_settings(settings)
    assert client.auth_strategy == "token"
    assert client.session.auth == ("dev@cesar.org.br", "secret-token")


def test_jira_client_session_strategy_bypass_sso() -> None:
    settings = _base_settings(
        jira_auth_strategy="session",
        jira_user_email="",
        jira_api_token="",
        jira_session_token="session-abc-123",
        jira_xsrf_token="xsrf-xyz-456",
    )
    assert settings.is_jira_configured is True

    client = JiraClient.from_settings(settings)
    assert client.auth_strategy == "session"
    assert client.session.auth is None
    assert client.session.cookies.get("cloud.session.token") == "session-abc-123"
    assert client.session.cookies.get("atlassian.xsrf.token") == "xsrf-xyz-456"
    assert client.session.headers.get("X-Atlassian-Token") == "no-check"


def test_jira_client_session_strategy_requires_session_token() -> None:
    settings = _base_settings(
        jira_auth_strategy="session",
        jira_session_token="",
    )
    assert settings.is_jira_configured is False

    try:
        JiraClient.from_settings(settings)
        raise AssertionError("Era esperado JiraClientError sem JIRA_SESSION_TOKEN.")
    except JiraClientError as exc:
        assert "JIRA_SESSION_TOKEN" in str(exc)


def test_jira_client_invalid_strategy_raises() -> None:
    settings = _base_settings(jira_auth_strategy="oauth2")
    assert settings.is_jira_configured is False

    try:
        JiraClient.from_settings(settings)
        raise AssertionError("Era esperado JiraClientError para estratégia inválida.")
    except JiraClientError as exc:
        assert "JIRA_AUTH_STRATEGY" in str(exc)


def test_adf_to_text_converts_nested_document() -> None:
    adf = {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": "Resumo técnico da issue."}],
            },
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [
                            {
                                "type": "paragraph",
                                "content": [{"type": "text", "text": "Item 1"}],
                            }
                        ],
                    }
                ],
            },
        ],
    }
    assert adf_to_text(adf) == "Resumo técnico da issue.\n\n- Item 1"


def test_normalize_issue_parses_all_rich_fields() -> None:
    raw = {
        "key": "DDC-500",
        "fields": {
            "summary": "Implementar pipeline de telemetria",
            "description": {
                "type": "doc",
                "content": [
                    {"type": "paragraph", "content": [{"type": "text", "text": "Detalhes ADF"}]}
                ],
            },
            "issuetype": {"name": "Story"},
            "status": {
                "name": "In Progress",
                "statusCategory": {"key": "indeterminate", "name": "In Progress"},
            },
            "priority": {"name": "High"},
            "assignee": {"displayName": "Ana Silva"},
            "reporter": {"displayName": "Carlos PM"},
            "customfield_10014": "DDC-100",
            "labels": ["backend", "telemetry"],
            "components": [{"name": "Data Pipeline"}],
            "fixVersions": [{"name": "v2.1.0"}],
            "issuelinks": [
                {
                    "type": {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"},
                    "inwardIssue": {
                        "key": "DDC-499",
                        "fields": {"summary": "Provisionar Kafka", "status": {"name": "To Do"}},
                    },
                }
            ],
            "customfield_10020": [
                {"id": 19790, "name": "DDC Q2 Sprint 5", "state": "closed"},
                {"id": 19791, "name": "DDC Q2 Sprint 6", "state": "active"},
            ],
            "customfield_10016": 8,
            "created": "2026-05-10T10:00:00.000Z",
            "updated": "2026-05-26T15:00:00.000Z",
            "resolutiondate": None,
            "comment": {
                "total": 1,
                "comments": [
                    {
                        "id": "101",
                        "author": {"displayName": "Ana Silva"},
                        "created": "2026-05-26T14:00:00.000Z",
                        "body": "Aguardando credenciais do cluster.",
                    }
                ],
            },
        },
        "changelog": {
            "total": 1,
            "histories": [
                {
                    "author": {"displayName": "Ana Silva"},
                    "created": "2026-05-25T11:00:00.000Z",
                    "items": [
                        {"field": "status", "fromString": "To Do", "toString": "In Progress"}
                    ],
                }
            ],
        },
    }

    normalized = normalize_issue(raw)
    assert normalized["key"] == "DDC-500"
    assert normalized["reporter"] == "Carlos PM"
    assert normalized["parent"] == {"key": "DDC-100", "summary": "", "issuetype": "Epic"}
    assert normalized["fix_versions"] == ["v2.1.0"]
    assert normalized["story_points"] == 8.0
    assert [s["name"] for s in normalized["sprints"]] == ["DDC Q2 Sprint 5", "DDC Q2 Sprint 6"]
    assert normalized["issuelinks"] == [
        {
            "type": "Blocks",
            "direction": "inward",
            "relation": "is blocked by",
            "linked_key": "DDC-499",
            "linked_summary": "Provisionar Kafka",
            "linked_status": "To Do",
        }
    ]
    assert len(normalized["comments"]) == 1
    assert normalized["comments_total"] == 1
    assert len(normalized["changelog"]) == 1
    assert normalized["changelog_total"] == 1


def test_normalize_issue_parses_greenhopper_sprint_string_and_fallback_story_points() -> None:
    raw = {
        "key": "DDC-501",
        "fields": {
            "summary": "Legacy Server format",
            "customfield_10010": [
                "com.atlassian.greenhopper.service.sprint.Sprint@123[id=42,state=ACTIVE,name=Sprint 12,goal=Test]"
            ],
            "customfield_10026": 5.5,
        },
    }

    normalized = normalize_issue(raw)
    assert normalized["sprints"] == [{"name": "Sprint 12", "id": 42, "state": "ACTIVE"}]
    assert normalized["story_points"] == 5.5
