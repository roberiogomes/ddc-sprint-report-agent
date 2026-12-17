"""Leitura centralizada de variáveis de ambiente e configurações da aplicação."""

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - opcional em ambientes mínimos
    load_dotenv = None

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    """Configurações carregadas das variáveis de ambiente."""

    jira_base_url: str
    jira_auth_strategy: str
    jira_user_email: str
    jira_api_token: str
    jira_session_token: str
    jira_xsrf_token: str
    jira_project_key: str
    jira_story_points_field: str
    gemini_api_key: str
    gemini_model: str
    slack_webhook_url: str
    webhook_secret: str
    blob_read_write_token: str
    local_snapshot_dir: str = "/tmp/ddc_sprint_snapshots"
    gemini_temperature: float = 0.15

    @property
    def is_jira_configured(self) -> bool:
        if not self.jira_base_url:
            return False
        if self.jira_auth_strategy == "token":
            return bool(self.jira_user_email and self.jira_api_token)
        if self.jira_auth_strategy == "session":
            return bool(self.jira_session_token)
        return False

    @property
    def is_gemini_configured(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def is_slack_configured(self) -> bool:
        return bool(self.slack_webhook_url)

    @property
    def is_blob_configured(self) -> bool:
        return bool(self.blob_read_write_token)

    @property
    def is_webhook_secret_configured(self) -> bool:
        return bool(self.webhook_secret)

    def validate_webhook_secret(self, provided_secret: str | None) -> bool:
        """Valida o header X-Webhook-Secret em tempo constante."""
        if not self.webhook_secret or not provided_secret:
            return False
        return hmac.compare_digest(self.webhook_secret, provided_secret.strip())

    def integrations_status(self) -> dict[str, Any]:
        """Retorna o status de configuração das integrações sem expor segredos."""
        return {
            "jira": self.is_jira_configured,
            "jira_auth_strategy": self.jira_auth_strategy,
            "gemini": self.is_gemini_configured,
            "gemini_model": self.gemini_model,
            "slack": self.is_slack_configured,
            "webhook_secret": self.is_webhook_secret_configured,
            "storage": {
                "mode": "vercel_blob" if self.is_blob_configured else "local_tmp",
                "vercel_blob_configured": self.is_blob_configured,
            },
            "default_project_key": self.jira_project_key,
        }


def get_settings() -> Settings:
    """Carrega e retorna uma instância imutável de Settings."""
    if load_dotenv is not None:
        load_dotenv(PROJECT_ROOT / ".env", override=False)

    jira_base_url = (
        os.getenv("JIRA_BASE_URL") or os.getenv("JIRA_URL") or ""
    ).strip().rstrip("/")
    jira_auth_strategy = (
        os.getenv("JIRA_AUTH_STRATEGY", "token").strip().lower() or "token"
    )
    jira_user_email = (
        os.getenv("JIRA_USER_EMAIL") or os.getenv("JIRA_EMAIL") or ""
    ).strip()
    jira_api_token = os.getenv("JIRA_API_TOKEN", "").strip()
    jira_session_token = os.getenv("JIRA_SESSION_TOKEN", "").strip()
    jira_xsrf_token = os.getenv("JIRA_XSRF_TOKEN", "").strip()
    jira_project_key = os.getenv("JIRA_PROJECT_KEY", "DDC").strip() or "DDC"
    jira_story_points_field = os.getenv("JIRA_STORY_POINTS_FIELD", "").strip()
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model = (
        os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
        or "gemini-3.5-flash-lite"
    )
    slack_webhook_url = os.getenv("SLACK_WEBHOOK_URL", "").strip()
    webhook_secret = os.getenv("WEBHOOK_SECRET", "").strip()
    blob_read_write_token = (
        os.getenv("BLOB_READ_WRITE_TOKEN")
        or os.getenv(f"{jira_project_key}_READ_WRITE_TOKEN")
        or os.getenv("DDC_READ_WRITE_TOKEN")
        or ""
    ).strip()
    if not blob_read_write_token:
        for env_key, env_val in os.environ.items():
            if env_key.endswith("_READ_WRITE_TOKEN") and env_val.strip():
                blob_read_write_token = env_val.strip()
                break
    local_snapshot_dir = (
        os.getenv("LOCAL_SNAPSHOT_DIR", "/tmp/ddc_sprint_snapshots").strip()
        or "/tmp/ddc_sprint_snapshots"
    )

    return Settings(
        jira_base_url=jira_base_url,
        jira_auth_strategy=jira_auth_strategy,
        jira_user_email=jira_user_email,
        jira_api_token=jira_api_token,
        jira_session_token=jira_session_token,
        jira_xsrf_token=jira_xsrf_token,
        jira_project_key=jira_project_key,
        jira_story_points_field=jira_story_points_field,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        slack_webhook_url=slack_webhook_url,
        webhook_secret=webhook_secret,
        blob_read_write_token=blob_read_write_token,
        local_snapshot_dir=local_snapshot_dir,
    )
