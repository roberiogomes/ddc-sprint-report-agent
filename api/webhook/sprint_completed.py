"""Webhook de encerramento de sprint: POST /api/webhook/sprint-completed."""

from __future__ import annotations

import json
import logging
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.auditor import validate_report_keys
from src.config import Settings, get_settings
from src.generator import ReportGenerationError, ReportGenerator
from src.jira_client import JiraClient, JiraClientError
from src.notifier import SlackNotifier
from src.scope_diff import compute_scope_diff
from src.storage import StorageError, get_storage

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def handle_sprint_completed(
    payload: dict[str, Any],
    settings: Settings,
) -> tuple[int, dict[str, Any]]:
    """Orquestra o Fluxo B (Sprint completed) de ponta a ponta."""
    sprint_id = str(payload.get("sprint_id") or "").strip()
    sprint_name = str(payload.get("sprint_name") or "").strip()
    if not sprint_id or not sprint_name:
        return (
            400,
            {
                "error": "Campos obrigatórios ausentes no payload: 'sprint_id' e 'sprint_name'."
            },
        )

    project_key = (
        str(payload.get("project_key") or settings.jira_project_key).strip().upper()
        or "DDC"
    )
    sprint_metadata = {
        "sprint_id": sprint_id,
        "sprint_name": sprint_name,
        "start_date": payload.get("start_date"),
        "end_date": payload.get("end_date"),
        "goal": payload.get("goal") or "",
        "project_key": project_key,
    }

    # 1. Busca estado final das issues da sprint no Jira
    jira = JiraClient.from_settings(settings)
    final_issues = jira.get_sprint_issues(sprint_id)

    # 2. Carrega snapshot inicial (baseline salvo no sprint_started)
    storage = get_storage(settings)
    snapshot = storage.load_snapshot(sprint_id=sprint_id, project_key=project_key)
    start_issues: list[dict[str, Any]] | None = None
    if snapshot and isinstance(snapshot.get("issues"), list):
        start_issues = snapshot["issues"]
    else:
        logger.warning(
            "Snapshot inicial da sprint %s não encontrado. Operando em modo degradado seguro.",
            sprint_id,
        )

    # 3. Calcula o Diff de Escopo determinístico (sem IA)
    scope_diff = compute_scope_diff(start_issues=start_issues, final_issues=final_issues)

    # 4. Enriquecimento: busca até 3 últimos comentários das issues em Added, Removed ou Carried Over
    enriched_scope_diff = {
        "baseline_available": scope_diff.baseline_available,
        "metrics": scope_diff.metrics,
        "added": jira.enrich_issues_with_comments(scope_diff.added, limit=3),
        "removed": jira.enrich_issues_with_comments(scope_diff.removed, limit=3),
        "carried_over": jira.enrich_issues_with_comments(scope_diff.carried_over, limit=3),
    }

    # 5. Geração do Sprint Review Report via Gemini
    generator = ReportGenerator(settings)
    report_markdown = generator.generate_review_report(
        sprint_metadata=sprint_metadata,
        final_issues=final_issues,
        scope_diff=scope_diff,
        enriched_scope_diff=enriched_scope_diff,
    )

    # 6. Validador Anti-Alucinação contra a união das chaves do snapshot inicial e do estado final
    valid_keys = {str(issue["key"]) for issue in final_issues if issue.get("key")}
    if start_issues:
        valid_keys.update(
            str(issue["key"]) for issue in start_issues if issue.get("key")
        )

    key_validation = validate_report_keys(
        report_text=report_markdown,
        valid_keys=valid_keys,
        project_key=project_key,
    )
    if not key_validation.is_valid:
        logger.warning(key_validation.alert_message())

    # 7. Envio ao Slack para revisão das lideranças (Human-in-the-loop)
    notifier = SlackNotifier(settings.slack_webhook_url)
    slack_status = notifier.send_review_report(
        sprint_name=sprint_name,
        report_markdown=report_markdown,
        scope_diff=scope_diff,
        key_validation=key_validation,
    )

    return (
        200,
        {
            "status": "ok",
            "event": "sprint_completed",
            "sprint": sprint_metadata,
            "baseline_available": scope_diff.baseline_available,
            "metrics": scope_diff.metrics,
            "scope_diff_keys": {
                "added": [i["key"] for i in scope_diff.added if i.get("key")],
                "removed": [i["key"] for i in scope_diff.removed if i.get("key")],
                "carried_over": [
                    i["key"] for i in scope_diff.carried_over if i.get("key")
                ],
                "completed": [i["key"] for i in scope_diff.completed if i.get("key")],
            },
            "key_validation": key_validation.to_dict(),
            "slack": slack_status,
            "report_markdown": report_markdown,
        },
    )


class handler(BaseHTTPRequestHandler):
    """Vercel Python Serverless Function para POST /api/webhook/sprint-completed."""

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        settings = get_settings()

        if not settings.is_webhook_secret_configured:
            self._send_json(
                500,
                {"error": "WEBHOOK_SECRET não configurado no servidor."},
            )
            return

        provided_secret = self.headers.get("X-Webhook-Secret")
        if not settings.validate_webhook_secret(provided_secret):
            self._send_json(
                401,
                {"error": "Não autorizado: header X-Webhook-Secret inválido ou ausente."},
            )
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(content_length) if content_length > 0 else b"{}"
            payload = json.loads(raw_body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Payload JSON deve ser um objeto.")
        except (ValueError, UnicodeDecodeError) as exc:
            self._send_json(400, {"error": f"Payload JSON inválido: {exc}"})
            return

        try:
            status_code, response_body = handle_sprint_completed(payload, settings)
            self._send_json(status_code, response_body)
        except (JiraClientError, StorageError, ReportGenerationError) as exc:
            logger.exception("Erro ao processar webhook sprint-completed")
            self._send_json(502, {"error": str(exc)})
        except Exception as exc:  # pragma: no cover - proteção geral
            logger.exception("Erro inesperado no webhook sprint-completed")
            self._send_json(500, {"error": f"Erro interno inesperado: {exc}"})
