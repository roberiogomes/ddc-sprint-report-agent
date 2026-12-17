"""Cliente da API REST/Agile do Jira com paginação e conversão ADF -> texto."""

from __future__ import annotations

import logging
import re
from typing import Any

import requests

from src.config import Settings

logger = logging.getLogger(__name__)

SPRINT_ISSUE_FIELDS = (
    "key,summary,description,status,priority,assignee,reporter,issuetype,parent,"
    "labels,components,issuelinks,created,updated,resolutiondate,fixVersions,"
    "customfield_10014,customfield_10020,customfield_10010,customfield_10007,"
    "customfield_10005,customfield_10002,customfield_10004,customfield_10008,"
    "customfield_10026,customfield_10016,comment"
)

SPRINT_CUSTOM_FIELDS = (
    "customfield_10020",
    "customfield_10010",
    "customfield_10007",
    "customfield_10005",
)

STORY_POINTS_CUSTOM_FIELDS = (
    "customfield_10016",
    "customfield_10002",
    "customfield_10004",
    "customfield_10008",
    "customfield_10026",
)

GREENHOPPER_SPRINT_NAME_RE = re.compile(r"name=([^,\]]+)")
GREENHOPPER_SPRINT_STATE_RE = re.compile(r"state=([^,\]]+)")
GREENHOPPER_SPRINT_ID_RE = re.compile(r"id=(\d+)")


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


def _parse_user_name(user_obj: Any) -> str | None:
    if not isinstance(user_obj, dict):
        return None
    name = str(user_obj.get("displayName") or user_obj.get("emailAddress") or "").strip()
    return name or None


def _parse_parent(fields: dict[str, Any]) -> dict[str, str] | None:
    """Extrai parent moderno (Épico/Feature) com fallback para customfield_10014 (Epic Link)."""
    parent_obj = fields.get("parent")
    if isinstance(parent_obj, dict) and parent_obj.get("key"):
        parent_fields = parent_obj.get("fields") or {}
        parent_type = (parent_fields.get("issuetype") or {}).get("name") or ""
        return {
            "key": str(parent_obj["key"]).strip(),
            "summary": str(parent_fields.get("summary") or "").strip(),
            "issuetype": str(parent_type).strip(),
        }

    epic_link = fields.get("customfield_10014")
    if isinstance(epic_link, str) and epic_link.strip():
        return {
            "key": epic_link.strip(),
            "summary": "",
            "issuetype": "Epic",
        }
    return None


def _parse_issue_links(raw_links: Any) -> list[dict[str, str]]:
    """Extrai vínculos entre issues (Blocks, Is blocked by, Relates to, etc.)."""
    if not isinstance(raw_links, list):
        return []
    parsed: list[dict[str, str]] = []
    for link in raw_links:
        if not isinstance(link, dict):
            continue
        link_type = link.get("type") or {}
        type_name = str(link_type.get("name") or "").strip()

        if isinstance(link.get("outwardIssue"), dict):
            target = link["outwardIssue"]
            direction = "outward"
            relation = str(link_type.get("outward") or type_name).strip()
        elif isinstance(link.get("inwardIssue"), dict):
            target = link["inwardIssue"]
            direction = "inward"
            relation = str(link_type.get("inward") or type_name).strip()
        else:
            continue

        target_key = str(target.get("key") or "").strip()
        if not target_key:
            continue
        target_fields = target.get("fields") or {}
        target_status = (target_fields.get("status") or {}).get("name") or ""
        parsed.append(
            {
                "type": type_name,
                "direction": direction,
                "relation": relation,
                "linked_key": target_key,
                "linked_summary": str(target_fields.get("summary") or "").strip(),
                "linked_status": str(target_status).strip(),
            }
        )
    return parsed


def _parse_sprints(fields: dict[str, Any]) -> list[dict[str, Any]]:
    """Extrai sprints (Cloud: lista de objetos; Server: strings GreenHopper)."""
    sprints: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for field_id in SPRINT_CUSTOM_FIELDS:
        raw_val = fields.get(field_id)
        if not raw_val:
            continue
        entries = raw_val if isinstance(raw_val, list) else [raw_val]
        for entry in entries:
            name = ""
            state = ""
            sprint_id: int | None = None
            if isinstance(entry, dict):
                name = str(entry.get("name") or "").strip()
                state = str(entry.get("state") or "").strip()
                if entry.get("id") is not None:
                    try:
                        sprint_id = int(entry["id"])
                    except (TypeError, ValueError):
                        sprint_id = None
            elif isinstance(entry, str):
                name_match = GREENHOPPER_SPRINT_NAME_RE.search(entry)
                state_match = GREENHOPPER_SPRINT_STATE_RE.search(entry)
                id_match = GREENHOPPER_SPRINT_ID_RE.search(entry)
                name = name_match.group(1).strip() if name_match else entry.strip()
                state = state_match.group(1).strip() if state_match else ""
                if id_match:
                    sprint_id = int(id_match.group(1))

            if name and name not in seen_names:
                seen_names.add(name)
                item: dict[str, Any] = {"name": name}
                if sprint_id is not None:
                    item["id"] = sprint_id
                if state:
                    item["state"] = state
                sprints.append(item)
        if sprints:
            break

    return sprints


def _parse_story_points(
    fields: dict[str, Any],
    story_points_field: str | None = None,
) -> float | None:
    """Retorna o primeiro valor numérico não-nulo de Story Points entre os customfields."""
    candidates: list[str] = []
    if story_points_field and story_points_field.strip():
        candidates.append(story_points_field.strip())
    for field_id in STORY_POINTS_CUSTOM_FIELDS:
        if field_id not in candidates:
            candidates.append(field_id)

    for field_id in candidates:
        val = fields.get(field_id)
        if val is None or isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            return float(val)
        if isinstance(val, str) and val.strip():
            try:
                return float(val.strip())
            except ValueError:
                continue
    return None


def _parse_comments_list(raw_comments: Any) -> list[dict[str, str]]:
    if not isinstance(raw_comments, list):
        return []
    parsed: list[dict[str, str]] = []
    for item in raw_comments:
        if not isinstance(item, dict):
            continue
        body = adf_to_text(item.get("body"))
        if not body:
            continue
        parsed.append(
            {
                "id": str(item.get("id") or ""),
                "author": _parse_user_name(item.get("author")) or "Unknown",
                "created": str(item.get("created") or ""),
                "body": body,
            }
        )
    return parsed


def _parse_comments_field(raw_comment_field: Any) -> tuple[list[dict[str, str]], int]:
    if not isinstance(raw_comment_field, dict):
        return [], 0
    comments = _parse_comments_list(raw_comment_field.get("comments"))
    total = int(raw_comment_field.get("total", len(comments)))
    return comments, total


def _parse_changelog_histories(raw_histories: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_histories, list):
        return []
    histories: list[dict[str, Any]] = []
    for hist in raw_histories:
        if not isinstance(hist, dict):
            continue
        raw_items = hist.get("items") or []
        items: list[dict[str, str | None]] = []
        for change in raw_items:
            if not isinstance(change, dict):
                continue
            field_name = str(change.get("field") or "").strip()
            if not field_name:
                continue
            items.append(
                {
                    "field": field_name,
                    "from": change.get("fromString") if change.get("fromString") is not None else change.get("from"),
                    "to": change.get("toString") if change.get("toString") is not None else change.get("to"),
                }
            )
        if items:
            histories.append(
                {
                    "author": _parse_user_name(hist.get("author")) or "Unknown",
                    "created": str(hist.get("created") or ""),
                    "items": items,
                }
            )
    return histories


def _parse_changelog_root(raw_changelog: Any) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(raw_changelog, dict):
        return [], 0
    histories = _parse_changelog_histories(raw_changelog.get("histories"))
    total = int(raw_changelog.get("total", len(histories)))
    return histories, total


def normalize_issue(
    raw_issue: dict[str, Any],
    story_points_field: str | None = None,
) -> dict[str, Any]:
    """Extrai um payload completo e padronizado de uma issue retornada pelo Jira."""
    fields = raw_issue.get("fields") or {}

    status_obj = fields.get("status") or {}
    status_category = status_obj.get("statusCategory") or {}
    priority_obj = fields.get("priority") or {}
    issuetype_obj = fields.get("issuetype") or {}

    components = [
        str(comp.get("name"))
        for comp in (fields.get("components") or [])
        if isinstance(comp, dict) and comp.get("name")
    ]
    labels = [str(label) for label in (fields.get("labels") or []) if label]
    fix_versions = [
        str(ver.get("name"))
        for ver in (fields.get("fixVersions") or [])
        if isinstance(ver, dict) and ver.get("name")
    ]

    comments, comments_total = _parse_comments_field(fields.get("comment"))
    changelog, changelog_total = _parse_changelog_root(raw_issue.get("changelog"))

    return {
        "key": str(raw_issue.get("key") or "").strip(),
        "summary": str(fields.get("summary") or "").strip(),
        "issuetype": str(issuetype_obj.get("name") or "").strip(),
        "status": str(status_obj.get("name") or "").strip(),
        "status_category": str(status_category.get("name") or "").strip(),
        "status_category_key": str(status_category.get("key") or "").strip().lower(),
        "assignee": _parse_user_name(fields.get("assignee")),
        "reporter": _parse_user_name(fields.get("reporter")),
        "priority": str(priority_obj.get("name") or "").strip() or None,
        "labels": labels,
        "components": components,
        "fix_versions": fix_versions,
        "parent": _parse_parent(fields),
        "issuelinks": _parse_issue_links(fields.get("issuelinks")),
        "sprints": _parse_sprints(fields),
        "story_points": _parse_story_points(fields, story_points_field=story_points_field),
        "created": str(fields.get("created") or "").strip() or None,
        "updated": str(fields.get("updated") or "").strip() or None,
        "resolutiondate": str(fields.get("resolutiondate") or "").strip() or None,
        "description": adf_to_text(fields.get("description")),
        "comments": comments,
        "comments_total": comments_total,
        "changelog": changelog,
        "changelog_total": changelog_total,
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
        story_points_field: str = "",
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
        self.story_points_field = story_points_field.strip()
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
            story_points_field=settings.jira_story_points_field,
        )

    def get_sprint_issues(
        self,
        sprint_id: str | int,
        page_size: int = 100,
    ) -> list[dict[str, Any]]:
        """Busca todas as issues da sprint via API Agile com expand=changelog e paginação."""
        url = f"{self.base_url}/rest/agile/1.0/sprint/{sprint_id}/issue"
        issues: list[dict[str, Any]] = []
        start_at = 0

        fields_param = SPRINT_ISSUE_FIELDS
        if self.story_points_field and self.story_points_field not in fields_param:
            fields_param = f"{fields_param},{self.story_points_field}"

        while True:
            params = {
                "startAt": start_at,
                "maxResults": page_size,
                "expand": "changelog",
                "fields": fields_param,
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
            issues.extend(
                normalize_issue(item, story_points_field=self.story_points_field)
                for item in raw_issues
            )

            total = int(data.get("total", len(issues)))
            start_at += len(raw_issues)

            if not raw_issues or start_at >= total:
                break

        logger.info("Carregadas %d issues da sprint %s no Jira.", len(issues), sprint_id)
        return issues

    def get_all_issue_comments(
        self,
        issue_key: str,
        page_size: int = 50,
    ) -> list[dict[str, str]]:
        """Pagina todos os comentários de uma issue quando truncated no retorno em lote."""
        url = f"{self.base_url}/rest/api/3/issue/{issue_key}/comment"
        all_comments: list[dict[str, str]] = []
        start_at = 0

        while True:
            params = {"startAt": start_at, "maxResults": page_size}
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
                response.raise_for_status()
            except requests.RequestException as exc:
                logger.warning(
                    "Não foi possível paginar comentários da issue %s: %s",
                    issue_key,
                    exc,
                )
                break

            data = response.json()
            raw_comments = data.get("comments") or []
            all_comments.extend(_parse_comments_list(raw_comments))

            total = int(data.get("total", len(all_comments)))
            start_at += len(raw_comments)
            if not raw_comments or start_at >= total:
                break

        return all_comments

    def get_all_issue_changelog(
        self,
        issue_key: str,
        page_size: int = 100,
    ) -> list[dict[str, Any]]:
        """Pagina todo o changelog de uma issue quando truncated no retorno em lote."""
        url = f"{self.base_url}/rest/api/3/issue/{issue_key}/changelog"
        all_histories: list[dict[str, Any]] = []
        start_at = 0

        while True:
            params = {"startAt": start_at, "maxResults": page_size}
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
                response.raise_for_status()
            except requests.RequestException as exc:
                logger.warning(
                    "Não foi possível paginar changelog da issue %s: %s",
                    issue_key,
                    exc,
                )
                break

            data = response.json()
            raw_values = data.get("values") or data.get("histories") or []
            all_histories.extend(_parse_changelog_histories(raw_values))

            is_last = bool(data.get("isLast", False))
            total = int(data.get("total", len(all_histories)))
            start_at += len(raw_values)
            if is_last or not raw_values or start_at >= total:
                break

        return all_histories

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
        return _parse_comments_list(data.get("comments") or [])[:limit]

    def enrich_issues_with_comments(
        self,
        issues: list[dict[str, Any]],
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Garante comentários e changelog completos (paginando se truncados) nas issues do diff."""
        enriched: list[dict[str, Any]] = []
        for issue in issues:
            key = str(issue.get("key") or "").strip()
            item_copy = dict(issue)

            comments = list(item_copy.get("comments") or [])
            comments_total = int(item_copy.get("comments_total") or len(comments))
            if key and comments_total > len(comments):
                comments = self.get_all_issue_comments(key)
                item_copy["comments"] = comments
                item_copy["comments_total"] = len(comments)
            elif key and not comments and "comments_total" not in item_copy:
                comments = self.get_issue_comments(key, limit=limit)
                item_copy["comments"] = comments
                item_copy["comments_total"] = len(comments)

            item_copy["recent_comments"] = comments[-limit:] if limit > 0 else comments

            changelog = list(item_copy.get("changelog") or [])
            changelog_total = int(item_copy.get("changelog_total") or len(changelog))
            if key and changelog_total > len(changelog):
                changelog = self.get_all_issue_changelog(key)
                item_copy["changelog"] = changelog
                item_copy["changelog_total"] = len(changelog)

            enriched.append(item_copy)
        return enriched
