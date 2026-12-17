"""Webhook de início de sprint: POST /api/webhook/sprint-started."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.auditor import audit_planning_issues, collect_valid_keys, validate_report_keys
from src.config import Settings, get_settings
from src.generator import ReportGenerationError, ReportGenerator
from src.jira_client import JiraClient, JiraClientError
from src.notifier import SlackNotifier
from src.storage import StorageError, get_storage

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def handle_sprint_started(
    payload: dict[str, Any],
    settings: Settings,
) -> tuple[int, dict[str, Any]]:
    """Orquestra o Fluxo A (Sprint started) de ponta a ponta."""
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

    # 1. Consulta issues da sprint na API Agile do Jira
    jira = JiraClient.from_settings(settings)
    issues = jira.get_sprint_issues(sprint_id)

    # 2. Salva Snapshot Inicial (baseline da sprint)
    storage = get_storage(settings)
    snapshot_payload = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "event": "sprint_started",
        "sprint": sprint_metadata,
        "total_issues": len(issues),
        "issues": issues,
    }
    snapshot_location = storage.save_snapshot(
        sprint_id=sprint_id,
        snapshot_data=snapshot_payload,
        project_key=project_key,
    )

    # 3. Auditoria Prévia Determinística (sem IA)
    audit_result = audit_planning_issues(issues)

    # 4. Geração do Sprint Planning Report via Gemini
    generator = ReportGenerator(settings)
    report_markdown = generator.generate_planning_report(
        sprint_metadata=sprint_metadata,
        issues=issues,
    )

    # 5. Validação Anti-Alucinação de chaves Jira (issues + parent/links/comentários reais)
    valid_keys = collect_valid_keys(issues, project_key=project_key)
    key_validation = validate_report_keys(
        report_text=report_markdown,
        valid_keys=valid_keys,
        project_key=project_key,
    )
    if not key_validation.is_valid:
        logger.warning(key_validation.alert_message())

    # 6. Envio ao Slack para revisão das lideranças (Human-in-the-loop)
    notifier = SlackNotifier(settings.slack_webhook_url)
    slack_status = notifier.send_planning_report(
        sprint_name=sprint_name,
        report_markdown=report_markdown,
        audit_result=audit_result,
        key_validation=key_validation,
        total_issues=len(issues),
    )

    return (
        200,
        {
            "status": "ok",
            "event": "sprint_started",
            "sprint": sprint_metadata,
            "snapshot_location": snapshot_location,
            "total_issues": len(issues),
            "audit": audit_result.to_dict(),
            "key_validation": key_validation.to_dict(),
            "slack": slack_status,
            "report_markdown": report_markdown,
        },
    )


class handler(BaseHTTPRequestHandler):
    """Vercel Python Serverless Function para POST /api/webhook/sprint-started."""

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
            status_code, response_body = handle_sprint_started(payload, settings)
            self._send_json(status_code, response_body)
        except (JiraClientError, StorageError, ReportGenerationError) as exc:
            logger.exception("Erro ao processar webhook sprint-started")
            self._send_json(502, {"error": str(exc)})
        except Exception as exc:  # pragma: no cover - proteção geral
            logger.exception("Erro inesperado no webhook sprint-started")
            self._send_json(500, {"error": f"Erro interno inesperado: {exc}"})
