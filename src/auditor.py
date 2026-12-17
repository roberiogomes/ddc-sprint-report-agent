"""Auditoria prévia determinística das issues e validador anti-alucinação de chaves Jira."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable


@dataclass
class AuditResult:
    """Resultado da auditoria prévia das issues de uma sprint."""

    missing_assignee: list[str] = field(default_factory=list)
    missing_parent: list[str] = field(default_factory=list)
    missing_description: list[str] = field(default_factory=list)

    @property
    def has_warnings(self) -> bool:
        return bool(
            self.missing_assignee or self.missing_parent or self.missing_description
        )

    def to_messages(self) -> list[str]:
        """Gera lista de alertas operacionais em português (Brasil)."""
        messages: list[str] = []
        if self.missing_assignee:
            messages.append(
                f"Issues sem responsável (assignee): {', '.join(self.missing_assignee)}"
            )
        if self.missing_parent:
            messages.append(
                f"Issues sem épico/feature pai (parent): {', '.join(self.missing_parent)}"
            )
        if self.missing_description:
            messages.append(
                f"Issues sem descrição: {', '.join(self.missing_description)}"
            )
        return messages

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_warnings": self.has_warnings,
            "missing_assignee": self.missing_assignee,
            "missing_parent": self.missing_parent,
            "missing_description": self.missing_description,
            "messages": self.to_messages(),
        }


@dataclass
class KeyValidationResult:
    """Resultado da validação anti-alucinação de chaves Jira no relatório gerado."""

    mentioned_keys: list[str]
    invalid_keys: list[str]

    @property
    def is_valid(self) -> bool:
        return len(self.invalid_keys) == 0

    def alert_message(self) -> str | None:
        if self.is_valid:
            return None
        return (
            "ALERTA ANTI-ALUCINAÇÃO: o relatório mencionou chaves Jira que NÃO pertencem "
            f"ao conjunto oficial desta sprint: {', '.join(self.invalid_keys)}. "
            "Revise antes de compartilhar com o cliente."
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_valid": self.is_valid,
            "mentioned_keys": self.mentioned_keys,
            "invalid_keys": self.invalid_keys,
            "alert": self.alert_message(),
        }


def audit_planning_issues(issues: list[dict[str, Any]]) -> AuditResult:
    """Verifica deterministicamente campos obrigatórios ausentes nas issues da sprint."""
    result = AuditResult()

    for issue in issues:
        key = str(issue.get("key") or "UNKNOWN").strip()

        assignee = issue.get("assignee")
        if not assignee or not str(assignee).strip():
            result.missing_assignee.append(key)

        parent = issue.get("parent")
        has_parent = False
        if isinstance(parent, dict):
            has_parent = bool(str(parent.get("key") or "").strip())
        elif isinstance(parent, str):
            has_parent = bool(parent.strip())
        if not has_parent:
            result.missing_parent.append(key)

        description = issue.get("description")
        if not description or not str(description).strip():
            result.missing_description.append(key)

    return result


def extract_issue_keys(text: str, project_key: str = "DDC") -> list[str]:
    """Extrai chaves únicas do projeto (ex.: DDC-338) preservando ordenação natural."""
    clean_project = (project_key or "DDC").strip().upper()
    pattern = re.compile(rf"\b{re.escape(clean_project)}-\d+\b")
    matches = set(pattern.findall(text or ""))
    return sorted(matches, key=lambda k: int(k.split("-", 1)[1]))


def collect_valid_keys(
    issues: Iterable[dict[str, Any]],
    project_key: str = "DDC",
) -> set[str]:
    """Coleta todas as chaves reais presentes no dataset do Jira (key, parent, issuelinks, description e comments)."""
    valid: set[str] = set()
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        key = str(issue.get("key") or "").strip().upper()
        if key:
            valid.add(key)

        parent = issue.get("parent")
        if isinstance(parent, dict) and parent.get("key"):
            valid.add(str(parent["key"]).strip().upper())

        for link in issue.get("issuelinks") or []:
            if isinstance(link, dict) and link.get("linked_key"):
                valid.add(str(link["linked_key"]).strip().upper())

        desc = issue.get("description")
        if isinstance(desc, str) and desc:
            valid.update(extract_issue_keys(desc, project_key=project_key))

        for comment in (issue.get("comments") or []) + (issue.get("recent_comments") or []):
            if isinstance(comment, dict) and comment.get("body"):
                valid.update(extract_issue_keys(str(comment["body"]), project_key=project_key))

    return valid


def validate_report_keys(
    report_text: str,
    valid_keys: Iterable[str],
    project_key: str = "DDC",
) -> KeyValidationResult:
    """Compara todas as chaves mencionadas no relatório contra o conjunto oficial do Jira."""
    normalized_valid = {str(k).strip().upper() for k in valid_keys if k}
    mentioned = extract_issue_keys(report_text, project_key=project_key)
    invalid = [key for key in mentioned if key.upper() not in normalized_valid]
    return KeyValidationResult(
        mentioned_keys=mentioned,
        invalid_keys=invalid,
    )
