"""Cliente da API REST/Agile do Jira com paginação e conversão ADF -> texto."""

from __future__ import annotations

import logging
from typing import Any

import requests

from src.config import Settings

logger = logging.getLogger(__name__)

SPRINT_ISSUE_FIELDS = (
    "summary,issuetype,status,assignee,priority,labels,components,parent,description"
)


class JiraClientError(RuntimeError):
    """Erro ao consultar a API do Jira."""


def adf_to_text(node: Any) -> str:
    """Converte um documento Atlassian Document Format (ADF) para texto simples.

    Aceita também strings planas ou None para compatibilidade com campos legados.
    """
    if node is None:
        return ""
    if isinstance(node, str):
        return node.strip()
    if not isinstance(node, dict):
        return str(node).strip()

    node_type = node.get("type", "")
    content = node.get("content", [])

    if node_type == "text":
        return str(node.get("text", ""))

    if node_type == "hardBreak":
        return "\n"

    if node_type == "mention":
        attrs = node.get("attrs") or {}
        return str(attrs.get("text") or attrs.get("displayName") or "")

    if node_type == "inlineCard":
        attrs = node.get("attrs") or {}
        return str(attrs.get("url") or "")

    if node_type == "emoji":
        attrs = node.get("attrs") or {}
        return str(attrs.get("shortName") or attrs.get("text") or "")

    if node_type in {"paragraph", "heading", "blockquote"}:
        parts = [adf_to_text(child) for child in content]
        return "".join(parts).strip()

    if node_type == "codeBlock":
        parts = [adf_to_text(child) for child in content]
        return "\n".join(p for p in parts if p).strip()

    if node_type in {"bulletList", "orderedList"}:
        items: list[str] = []
        for idx, item in enumerate(content, start=1):
            item_text = adf_to_text(item).strip()
            if not item_text:
                continue
            prefix = f"{idx}. " if node_type == "orderedList" else "- "
            items.append(f"{prefix}{item_text}")
        return "\n".join(items)

    if node_type == "listItem":
        parts = [adf_to_text(child).strip() for child in content]
        return "\n".join(p for p in parts if p)

    if node_type == "table":
        rows = [adf_to_text(row).strip() for row in content]
        return "\n".join(r for r in rows if r)

    if node_type == "tableRow":
        cells = [adf_to_text(cell).strip() for cell in content]
        return " | ".join(c for c in cells if c)

    if node_type in {"tableCell", "tableHeader"}:
        parts = [adf_to_text(child).strip() for child in content]
        return " ".join(p for p in parts if p)

    # Fallback para nó raiz "doc" ou nós desconhecidos
    parts = [adf_to_text(child).strip() for child in content]
    return "\n\n".join(p for p in parts if p).strip()


def normalize_issue(raw_issue: dict[str, Any]) -> dict[str, Any]:
    """Extrai um payload enxuto e padronizado de uma issue retornada pelo Jira."""
    fields = raw_issue.get("fields") or {}

    status_obj = fields.get("status") or {}
    status_category = status_obj.get("statusCategory") or {}

    assignee_obj = fields.get("assignee") or {}
    priority_obj = fields.get("priority") or {}
    issuetype_obj = fields.get("issuetype") or {}

    parent_obj = fields.get("parent") or {}
    parent_fields = parent_obj.get("fields") or {}
    parent_data: dict[str, str] | None = None
    if parent_obj.get("key"):
        parent_data = {
            "key": str(parent_obj["key"]),
            "summary": str(parent_fields.get("summary") or ""),
        }

    components = [
        str(comp.get("name"))
        for comp in (fields.get("components") or [])
        if isinstance(comp, dict) and comp.get("name")
    ]
    labels = [str(label) for label in (fields.get("labels") or []) if label]

    description_text = adf_to_text(fields.get("description"))

    return {
        "key": str(raw_issue.get("key") or "").strip(),
        "summary": str(fields.get("summary") or "").strip(),
        "issuetype": str(issuetype_obj.get("name") or "").strip(),
        "status": str(status_obj.get("name") or "").strip(),
        "status_category": str(status_category.get("name") or "").strip(),
        "status_category_key": str(status_category.get("key") or "").strip().lower(),
        "assignee": (
            str(assignee_obj.get("displayName") or assignee_obj.get("emailAddress") or "").strip()
            or None
        ),
        "priority": str(priority_obj.get("name") or "").strip() or None,
        "labels": labels,
        "components": components,
        "parent": parent_data,
        "description": description_text,
    }


def _parse_cookie_pair(raw_value: str, default_name: str) -> tuple[str, str]:
    """Permite informar apenas o valor do token ou 'nome_cookie=valor'."""
    cleaned = raw_value.strip()
    if "=" in cleaned:
        name, value = cleaned.split("=", 1)
        if name.strip():
            return name.strip(), value.strip()
    return default_name, cleaned


class JiraClient:
    """Cliente HTTP autenticado para a API Agile/REST do Jira Cloud.

    Suporta duas estratégias de autenticação via JIRA_AUTH_STRATEGY:
    - "token" (padrão): Basic Auth com JIRA_USER_EMAIL + JIRA_API_TOKEN.
    - "session" (bypass SSO): cookies de sessão com JIRA_SESSION_TOKEN e JIRA_XSRF_TOKEN.
    """

    def __init__(
        self,
        base_url: str,
        auth_strategy: str = "token",
        user_email: str = "",
        api_token: str = "",
        session_token: str = "",
        xsrf_token: str = "",
        timeout: int = 30,
        session: requests.Session | None = None,
    ) -> None:
        if not base_url:
            raise JiraClientError("JIRA_BASE_URL não configurada.")

        strategy = (auth_strategy or "token").strip().lower()
        if strategy not in {"token", "session"}:
            raise JiraClientError(
                f"JIRA_AUTH_STRATEGY inválida: '{auth_strategy}'. Use 'token' ou 'session'."
            )

        self.base_url = base_url.rstrip("/")
        self.auth_strategy = strategy
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update({"Accept": "application/json"})

        if strategy == "token":
            if not user_email or not api_token:
                raise JiraClientError(
                    "Credenciais incompletas para JIRA_AUTH_STRATEGY='token'. "
                    "Configure JIRA_BASE_URL, JIRA_USER_EMAIL e JIRA_API_TOKEN."
                )
            self.session.auth = (user_email, api_token)
        else:
            if not session_token:
                raise JiraClientError(
                    "Credenciais incompletas para JIRA_AUTH_STRATEGY='session'. "
                    "Configure JIRA_BASE_URL e JIRA_SESSION_TOKEN (e opcionalmente JIRA_XSRF_TOKEN)."
                )
            cookie_name, cookie_val = _parse_cookie_pair(
                session_token, "cloud.session.token"
            )
            self.session.cookies.set(cookie_name, cookie_val)
            if xsrf_token:
                xsrf_name, xsrf_val = _parse_cookie_pair(
                    xsrf_token, "atlassian.xsrf.token"
                )
                self.session.cookies.set(xsrf_name, xsrf_val)
            self.session.headers.update({"X-Atlassian-Token": "no-check"})

    @classmethod
    def from_settings(cls, settings: Settings) -> JiraClient:
        return cls(
            base_url=settings.jira_base_url,
            auth_strategy=settings.jira_auth_strategy,
            user_email=settings.jira_user_email,
            api_token=settings.jira_api_token,
            session_token=settings.jira_session_token,
            xsrf_token=settings.jira_xsrf_token,
        )

    def get_sprint_issues(
        self,
        sprint_id: str | int,
        page_size: int = 50,
    ) -> list[dict[str, Any]]:
        """Busca todas as issues da sprint via API Agile com paginação completa."""
        url = f"{self.base_url}/rest/agile/1.0/sprint/{sprint_id}/issue"
        issues: list[dict[str, Any]] = []
        start_at = 0

        while True:
            params = {
                "startAt": start_at,
                "maxResults": page_size,
                "fields": SPRINT_ISSUE_FIELDS,
            }
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
                response.raise_for_status()
            except requests.RequestException as exc:
                raise JiraClientError(
                    f"Falha ao consultar issues da sprint {sprint_id} no Jira: {exc}"
                ) from exc

            data = response.json()
            raw_issues = data.get("issues") or []
            issues.extend(normalize_issue(item) for item in raw_issues)

            total = int(data.get("total", len(issues)))
            start_at += len(raw_issues)

            if not raw_issues or start_at >= total:
                break

        logger.info("Carregadas %d issues da sprint %s no Jira.", len(issues), sprint_id)
        return issues

    def get_issue_comments(
        self,
        issue_key: str,
        limit: int = 3,
    ) -> list[dict[str, str]]:
        """Busca os últimos comentários de uma issue para enriquecer o diff de escopo."""
        url = f"{self.base_url}/rest/api/3/issue/{issue_key}/comment"
        params = {
            "orderBy": "-created",
            "maxResults": limit,
        }
        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            logger.warning(
                "Não foi possível buscar comentários da issue %s: %s",
                issue_key,
                exc,
            )
            return []

        data = response.json()
        raw_comments = data.get("comments") or []
        comments: list[dict[str, str]] = []
        for item in raw_comments[:limit]:
            author = (item.get("author") or {}).get("displayName") or "Unknown"
            created = str(item.get("created") or "")
            body = adf_to_text(item.get("body"))
            if body:
                comments.append(
                    {
                        "author": str(author),
                        "created": created,
                        "body": body,
                    }
                )
        return comments

    def enrich_issues_with_comments(
        self,
        issues: list[dict[str, Any]],
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        """Retorna cópias das issues enriquecidas com os últimos comentários do Jira."""
        enriched: list[dict[str, Any]] = []
        for issue in issues:
            key = issue.get("key")
            item_copy = dict(issue)
            if key:
                item_copy["recent_comments"] = self.get_issue_comments(str(key), limit=limit)
            else:
                item_copy["recent_comments"] = []
            enriched.append(item_copy)
        return enriched
