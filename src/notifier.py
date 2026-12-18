"""Envio formatado de alertas operacionais e rascunhos de relatórios para o Slack."""

from __future__ import annotations

import logging
import re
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


SECTION_ICONS = {
    "overview": "📌",
    "key achievements": "🚀",
    "key achievements expected": "🚀",
    "major blockers & risks": "⚠️",
    "! major blockers & risks": "⚠️",
    "major risks": "⚠️",
    "scope changes summary": "🔄",
    "recommendations / next sprint focus": "🎯",
    "recommendations / sprint focus": "🎯",
    "references": "📚",
}


def markdown_to_slack_mrkdwn(text: str) -> str:
    """Converte Markdown padrão (##, **, *, -) para Slack mrkdwn legível por humanos."""
    if not text:
        return ""

    out_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()

        if stripped == "---":
            out_lines.append("────────────────────────")
            continue

        # Título principal do relatório
        if stripped.startswith(("Sprint Planning Report:", "Sprint Review Report:")):
            out_lines.append(f"*📋 {stripped}*")
            continue

        # Cabeçalhos ## Nível 2
        if stripped.startswith("## "):
            heading = stripped[3:].strip()
            icon = SECTION_ICONS.get(heading.lower(), "▪")
            clean_heading = heading.lstrip("! ").strip()
            out_lines.append(f"\n*{icon} {clean_heading}*")
            continue

        # Cabeçalhos ### Nível 3
        if stripped.startswith("### "):
            subheading = stripped[4:].strip()
            if subheading.startswith("[") and subheading.endswith("]"):
                subheading = subheading[1:-1].strip()
            out_lines.append(f"\n*▸ {subheading}*")
            continue

        # Cabeçalhos planos do Planning Report (Overview, Key Achievements Expected, Major Risks, etc.)
        if stripped.lower() in SECTION_ICONS:
            icon = SECTION_ICONS[stripped.lower()]
            out_lines.append(f"\n*{icon} {stripped}*")
            continue

        # Converte **negrito** para *negrito* do Slack (antes de mexer nos bullets *)
        converted = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)

        # Sub-bullets indentados (  - ou  *) -> ◦
        if re.match(r"^\s{2,}[-*]\s+", converted):
            converted = re.sub(r"^\s{2,}[-*]\s+", "    ◦ ", converted)
        # Bullets de primeiro nível (- ou *) -> •
        elif re.match(r"^[-*]\s+", converted):
            converted = re.sub(r"^[-*]\s+", "• ", converted)

        # Destaca discretamente a linha de Links/References
        if converted.startswith("• Links/References:"):
            converted = converted.replace("• Links/References:", "    _Links/References:_", 1)
        elif converted.startswith("Links/References:"):
            converted = converted.replace("Links/References:", "_Links/References:_", 1)

        out_lines.append(converted)

    return "\n".join(out_lines).strip()


def markdown_to_workflow_text(text: str) -> str:
    """Converte Markdown para texto plano limpo e escaneável no Slack Workflow Builder (sem * ou _ crus)."""
    if not text:
        return ""

    out_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()

        if not stripped:
            if out_lines and out_lines[-1] != "":
                out_lines.append("")
            continue

        if stripped == "---":
            out_lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            continue

        if stripped.startswith(("Sprint Planning Report:", "Sprint Review Report:")):
            out_lines.append(f"📋 {stripped.upper()}")
            continue

        if stripped.startswith("## "):
            heading = stripped[3:].strip()
            icon = SECTION_ICONS.get(heading.lower(), "▪")
            clean_heading = heading.lstrip("! ").strip().upper()
            out_lines.append("")
            out_lines.append(f"{icon} {clean_heading}")
            continue

        if stripped.startswith("### "):
            subheading = stripped[4:].strip()
            if subheading.startswith("[") and subheading.endswith("]"):
                subheading = subheading[1:-1].strip()
            out_lines.append("")
            out_lines.append(f"▸ {subheading}")
            continue

        if stripped.lower() in SECTION_ICONS:
            icon = SECTION_ICONS[stripped.lower()]
            out_lines.append("")
            out_lines.append(f"{icon} {stripped.upper()}")
            continue

        # Remove marcações Markdown (**negrito**, *itálico*, `code`) sem deixar símbolos crus
        cleaned = re.sub(r"\*\*(.+?)\*\*", r"\1", line)
        cleaned = re.sub(r"(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"\1", cleaned)
        cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)

        # Sub-bullets indentados -> ◦
        if re.match(r"^\s{2,}[-*]\s+", cleaned):
            cleaned = re.sub(r"^\s{2,}[-*]\s+", "      ◦ ", cleaned)
        # Bullets de primeiro nível -> •
        elif re.match(r"^[-*•]\s+", cleaned):
            cleaned = re.sub(r"^[-*•]\s+", "  • ", cleaned)

        # Destaca discretamente Links/References
        if cleaned.lstrip().startswith(("• Links/References:", "Links/References:")):
            refs = cleaned.split("Links/References:", 1)[1].strip()
            cleaned = f"    ↳ Links/References: {refs}"

        out_lines.append(cleaned)

    return "\n".join(out_lines).strip()


def _blocks_to_mrkdwn(blocks: list[dict[str, Any]]) -> str:
    """Converte blocos Block Kit em texto plano limpo para Slack Workflow Builder."""
    emoji_map = {
        ":rotating_light:": "🚨",
        ":warning:": "⚠️",
        ":white_check_mark:": "✅",
    }
    parts: list[str] = []
    for block in blocks:
        btype = block.get("type")
        if btype == "divider":
            parts.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        elif btype == "header":
            text = (block.get("text") or {}).get("text") or ""
            if text:
                prefix = "📘" if "Planning" in text else "📗"
                parts.append(f"{prefix} {text.upper()}")
        elif btype == "section":
            text = (block.get("text") or {}).get("text") or ""
            if text:
                for code, icon in emoji_map.items():
                    text = text.replace(code, icon)
                text = re.sub(r"\*([^*\n]+)\*", r"\1", text)
                text = re.sub(r"`([^`]+)`", r"\1", text)
                parts.append(text)
        elif btype == "context":
            elems = [
                re.sub(r"\*([^*\n]+)\*", r"\1", str(e.get("text") or ""))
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
        slack_report = (
            markdown_to_workflow_text(report_markdown)
            if self.is_workflow_trigger
            else markdown_to_slack_mrkdwn(report_markdown)
        )
        for chunk in _chunk_text(slack_report):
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
        slack_report = (
            markdown_to_workflow_text(report_markdown)
            if self.is_workflow_trigger
            else markdown_to_slack_mrkdwn(report_markdown)
        )
        for chunk in _chunk_text(slack_report):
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
