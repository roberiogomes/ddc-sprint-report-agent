"""Entrypoint unificado para Vercel Python Runtime (roteia /api/health e webhooks)."""

from __future__ import annotations

import json
import logging
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from api.health import build_health_payload
from api.webhook.sprint_completed import handle_sprint_completed
from api.webhook.sprint_started import handle_sprint_started
from src.config import Settings, get_settings
from src.generator import ReportGenerationError
from src.jira_client import JiraClientError
from src.storage import StorageError

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

WebhookHandler = Callable[[dict[str, Any], Settings], tuple[int, dict[str, Any]]]

POST_ROUTES: dict[str, WebhookHandler] = {
    "/api/webhook/sprint-started": handle_sprint_started,
    "/api/webhook/sprint_started": handle_sprint_started,
    "/api/webhook/sprint-completed": handle_sprint_completed,
    "/api/webhook/sprint_completed": handle_sprint_completed,
}


class handler(BaseHTTPRequestHandler):
    """Handler HTTP principal detectado pela Vercel via [tool.vercel] entrypoint."""

    def _normalized_path(self) -> str:
        raw_path = urlsplit(self.path).path
        return raw_path.rstrip("/") or "/"

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self._normalized_path()
        if path in {"/", "/health", "/api/health"}:
            self._send_json(200, build_health_payload())
            return
        self._send_json(404, {"error": f"Rota não encontrada: {path}"})

    def do_POST(self) -> None:
        path = self._normalized_path()
        route_handler = POST_ROUTES.get(path)
        if route_handler is None:
            self._send_json(404, {"error": f"Rota não encontrada: {path}"})
            return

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
            status_code, response_body = route_handler(payload, settings)
            self._send_json(status_code, response_body)
        except (JiraClientError, StorageError, ReportGenerationError) as exc:
            logger.exception("Erro ao processar webhook %s", path)
            self._send_json(502, {"error": str(exc)})
        except Exception as exc:  # pragma: no cover - proteção geral
            logger.exception("Erro inesperado no webhook %s", path)
            self._send_json(500, {"error": f"Erro interno inesperado: {exc}"})
