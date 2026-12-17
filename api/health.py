"""Endpoint de saúde e diagnóstico: GET /api/health."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import get_settings


def build_health_payload() -> dict[str, Any]:
    """Monta o payload de diagnóstico sem expor valores secretos."""
    settings = get_settings()
    return {
        "status": "ok",
        "service": "ddc-sprint-report-agent",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "integrations": settings.integrations_status(),
    }


class handler(BaseHTTPRequestHandler):
    """Vercel Python Serverless Function para GET /api/health."""

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._send_json(200, build_health_payload())
