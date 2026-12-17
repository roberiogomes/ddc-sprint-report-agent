"""Testes unitários para autenticação do JiraClient (token e session) e parser ADF."""

from __future__ import annotations

from src.config import Settings
from src.jira_client import JiraClient, JiraClientError, adf_to_text


def _base_settings(**overrides: str) -> Settings:
    data = {
        "jira_base_url": "https://jiracesar.atlassian.net",
        "jira_auth_strategy": "token",
        "jira_user_email": "dev@cesar.org.br",
        "jira_api_token": "secret-token",
        "jira_session_token": "",
        "jira_xsrf_token": "",
        "jira_project_key": "DDC",
        "gemini_api_key": "",
        "gemini_model": "gemini-2.5-flash",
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
