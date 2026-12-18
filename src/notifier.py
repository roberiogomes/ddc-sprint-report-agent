"""Envio formatado de alertas operacionais e rascunhos de relatórios para o Slack."""

from __future__ import annotations

import logging
from typing import Any

import requests

from src.auditor import AuditResult, KeyValidationResult
from src.scope_diff import ScopeDiffResult

logger = logging.getLogger(__name__)

SLACK_SECTION_CHAR_LIMIT = 2800
SLACK_MAX_BLOCKS = 45


def _chunk_text(text: str, max_len: int = SLACK_SECTION_CHAR_LIMIT) -> list[str]:
    """Divide textos longos em blocos seguros para o limite de 3000 chars do Slack."""
    if not text:
        return []
    chunks: list[str] = []
    remaining = text.strip()
    while len(remaining) > max_len:
        split_idx = remaining.rfind("\n", 0, max_len)
        if split_idx <= 0:
            split_idx = max_len
        chunks.append(remaining[:split_idx].rstrip())
        remaining = remaining[split_idx:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _blocks_to_mrkdwn(blocks: list[dict[str, Any]]) -> str:
    """Converte blocos Block Kit em texto mrkdwn único para Slack Workflow Builder."""
    parts: list[str] = []
    for block in blocks:
        btype = block.get("type")
        if btype == "divider":
            parts.append("────────────────────────")
        elif btype == "header":
            text = (block.get("text") or {}).get("text") or ""
            if text:
                parts.append(f"*{text}*")
        elif btype == "section":
            text = (block.get("text") or {}).get("text") or ""
            if text:
                parts.append(text)
        elif btype == "context":
            elems = [
                str(e.get("text") or "")
                for e in (block.get("elements") or [])
                if isinstance(e, dict) and e.get("text")
            ]
            if elems:
                parts.append(" | ".join(elems))
    return "\n\n".join(parts).strip()


class SlackNotifier:
    """Cliente de envio para Slack Incoming Webhook ou Slack Workflow Builder."""

    def __init__(
        self,
        webhook_url: str,
        timeout: int = 15,
        session: requests.Session | None = None,
    ) -> None:
        self.webhook_url = (webhook_url or "").strip()
        self.timeout = timeout
        self.session = session or requests.Session()

    @property
    def is_workflow_trigger(self) -> bool:
        """Detecta se a URL é de um Slack Workflow Builder (hooks.slack.com/triggers/...)."""
        return "/triggers/" in self.webhook_url

    def _post_blocks(
        self,
        fallback_text: str,
        blocks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not self.webhook_url:
            logger.warning("SLACK_WEBHOOK_URL não configurada; envio ao Slack ignorado.")
            return {"sent": False, "reason": "SLACK_WEBHOOK_URL não configurada"}

        if self.is_workflow_trigger:
            payload: dict[str, Any] = {
                "message": _blocks_to_mrkdwn(blocks),
            }
        else:
            safe_blocks = blocks[:SLACK_MAX_BLOCKS]
            payload = {
                "text": fallback_text,
                "blocks": safe_blocks,
            }
        try:
            response = self.session.post(
                self.webhook_url,
                json=payload,
                timeout=self.timeout,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            logger.error("Falha ao enviar notificação ao Slack: %s", exc)
            return {"sent": False, "error": str(exc)}

        return {
            "sent": True,
            "mode": "workflow_trigger" if self.is_workflow_trigger else "incoming_webhook",
            "status_code": response.status_code,
        }

    def send_planning_report(
        self,
        sprint_name: str,
        report_markdown: str,
        audit_result: AuditResult,
        key_validation: KeyValidationResult,
        total_issues: int,
    ) -> dict[str, Any]:
        """Envia alertas de auditoria + rascunho do Sprint Planning Report para revisão."""
        blocks: list[dict[str, Any]] = []

        if not key_validation.is_valid:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f":rotating_light: *{key_validation.alert_message()}*",
                    },
                }
            )
            blocks.append({"type": "divider"})

        blocks.append(
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"Sprint Planning Report (Rascunho) — {sprint_name}"[:150],
                },
            }
        )
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": (
                            f"*Issues planejadas:* {total_issues} | "
                            "*Status:* Aguardando revisão das lideranças (Eng, DS, QA, UX/UI e PM)"
                        ),
                    }
                ],
            }
        )

        if audit_result.has_warnings:
            warnings_lines = "\n".join(f"• {msg}" for msg in audit_result.to_messages())
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f":warning: *Alertas da Auditoria Prévia (Jira):*\n{warnings_lines}",
                    },
                }
            )
        else:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": ":white_check_mark: *Auditoria Prévia:* todas as issues possuem responsável, épico pai e descrição.",
                    },
                }
            )

        blocks.append({"type": "divider"})
        for chunk in _chunk_text(report_markdown):
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": chunk},
                }
            )

        return self._post_blocks(
            fallback_text=f"Sprint Planning Report (Rascunho) — {sprint_name}",
            blocks=blocks,
        )

    def send_review_report(
        self,
        sprint_name: str,
        report_markdown: str,
        scope_diff: ScopeDiffResult,
        key_validation: KeyValidationResult,
    ) -> dict[str, Any]:
        """Envia métricas de aderência, avisos e rascunho do Sprint Review Report."""
        blocks: list[dict[str, Any]] = []

        if not key_validation.is_valid:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f":rotating_light: *{key_validation.alert_message()}*",
                    },
                }
            )
            blocks.append({"type": "divider"})

        blocks.append(
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"Sprint Review Report (Rascunho) — {sprint_name}"[:150],
                },
            }
        )

        if not scope_diff.baseline_available:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            ":warning: *Modo degradado:* snapshot inicial da sprint não foi encontrado. "
                            "`Added` e `Removed` não puderam ser comparados via baseline; "
                            "`Carried Over` foi calculado normalmente pelo status final."
                        ),
                    },
                }
            )

        metrics = scope_diff.metrics
        planned_label = (
            str(metrics["total_planned"]) if metrics["total_planned"] is not None else "N/A"
        )
        added_label = str(metrics["added"]) if metrics["added"] is not None else "N/A"
        removed_label = str(metrics["removed"]) if metrics["removed"] is not None else "N/A"

        sp_metrics = metrics.get("story_points") or {}
        sp_line = ""
        if (sp_metrics.get("final") or 0) > 0 or (sp_metrics.get("planned") or 0) > 0:
            sp_planned = (
                str(sp_metrics["planned"]) if sp_metrics.get("planned") is not None else "N/A"
            )
            sp_line = (
                f"\n• Story Points: *{sp_metrics.get('delivered', 0)}* entregues "
                f"/ *{sp_metrics.get('final', 0)}* finais (planejado: *{sp_planned}*)"
            )

        metrics_summary = (
            "*Métricas de Aderência da Sprint:*\n"
            f"• Planejado (baseline): *{planned_label}*\n"
            f"• Total final na sprint: *{metrics['total_final']}*\n"
            f"• Entregue (Done): *{metrics['delivered']}* ({metrics['completion_rate_pct']}%)\n"
            f"• Added: *{added_label}* | Removed: *{removed_label}* | Carried Over: *{metrics['carried_over']}*"
            f"{sp_line}"
        )
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": metrics_summary},
            }
        )
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": "*Status:* Rascunho para revisão das lideranças antes do envio ao cliente.",
                    }
                ],
            }
        )

        blocks.append({"type": "divider"})
        for chunk in _chunk_text(report_markdown):
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": chunk},
                }
            )

        return self._post_blocks(
            fallback_text=f"Sprint Review Report (Rascunho) — {sprint_name}",
            blocks=blocks,
        )
