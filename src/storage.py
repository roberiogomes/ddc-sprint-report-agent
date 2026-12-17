"""Persistência de snapshots iniciais das sprints (Vercel Blob + fallback local em /tmp)."""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import requests

from src.config import Settings

logger = logging.getLogger(__name__)

VERCEL_BLOB_API_BASE = "https://blob.vercel-storage.com"


class StorageError(RuntimeError):
    """Erro ao ler ou gravar snapshots de sprint."""


def build_snapshot_pathname(sprint_id: str | int, project_key: str = "DDC") -> str:
    """Retorna o caminho padronizado do snapshot de início da sprint."""
    clean_project = (project_key or "DDC").strip().upper()
    clean_sprint = str(sprint_id).strip()
    return f"snapshots/{clean_project}_sprint_{clean_sprint}_start.json"


class SnapshotStorage(ABC):
    """Interface abstrata para persistência de snapshots de baseline."""

    @abstractmethod
    def save_snapshot(
        self,
        sprint_id: str | int,
        snapshot_data: dict[str, Any],
        project_key: str = "DDC",
    ) -> str:
        """Persiste o snapshot e retorna a localização/URL salva."""

    @abstractmethod
    def load_snapshot(
        self,
        sprint_id: str | int,
        project_key: str = "DDC",
    ) -> dict[str, Any] | None:
        """Carrega o snapshot inicial da sprint, ou None se não encontrado."""


class LocalFileStorage(SnapshotStorage):
    """Storage em sistema de arquivos local (ideal para desenvolvimento/testes em /tmp)."""

    def __init__(self, base_dir: str = "/tmp/ddc_sprint_snapshots") -> None:
        self.base_dir = Path(base_dir)

    def _resolve_path(self, sprint_id: str | int, project_key: str = "DDC") -> Path:
        return self.base_dir / build_snapshot_pathname(sprint_id, project_key)

    def save_snapshot(
        self,
        sprint_id: str | int,
        snapshot_data: dict[str, Any],
        project_key: str = "DDC",
    ) -> str:
        target = self._resolve_path(sprint_id, project_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(snapshot_data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        logger.info("Snapshot salvo localmente em %s", target)
        return str(target)

    def load_snapshot(
        self,
        sprint_id: str | int,
        project_key: str = "DDC",
    ) -> dict[str, Any] | None:
        target = self._resolve_path(sprint_id, project_key)
        if not target.exists():
            logger.warning("Snapshot local não encontrado em %s", target)
            return None
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StorageError(f"Erro ao ler snapshot local {target}: {exc}") from exc


class VercelBlobStorage(SnapshotStorage):
    """Storage de snapshots via SDK oficial Python da Vercel (suporta stores Private e Public)."""

    def __init__(
        self,
        token: str,
        access: str = "private",
        timeout: int = 20,
        session: requests.Session | None = None,
    ) -> None:
        if not token:
            raise StorageError("BLOB_READ_WRITE_TOKEN / DDC_READ_WRITE_TOKEN não configurado.")
        self.token = token
        self.access = (access or "private").strip().lower()
        self.timeout = timeout
        self.session = session

    def save_snapshot(
        self,
        sprint_id: str | int,
        snapshot_data: dict[str, Any],
        project_key: str = "DDC",
    ) -> str:
        from vercel.blob import sync as vercel_blob

        pathname = build_snapshot_pathname(sprint_id, project_key)
        payload_bytes = json.dumps(snapshot_data, ensure_ascii=False).encode("utf-8")

        def _put(access_mode: str) -> Any:
            return vercel_blob.put_blob(
                pathname,
                payload_bytes,
                access=access_mode,
                content_type="application/json",
                add_random_suffix=False,
                allow_overwrite=True,
                token=self.token,
            )

        try:
            try:
                uploaded = _put(self.access)
            except Exception as first_exc:
                msg = str(first_exc).lower()
                if "public" in msg and self.access == "private":
                    uploaded = _put("public")
                elif "private" in msg and self.access == "public":
                    uploaded = _put("private")
                else:
                    raise
        except Exception as exc:
            raise StorageError(
                f"Falha ao gravar snapshot '{pathname}' no Vercel Blob: {exc}"
            ) from exc

        blob_url = str(getattr(uploaded, "url", "") or pathname)
        logger.info("Snapshot salvo no Vercel Blob: %s", blob_url)
        return blob_url

    def load_snapshot(
        self,
        sprint_id: str | int,
        project_key: str = "DDC",
    ) -> dict[str, Any] | None:
        from vercel.blob import sync as vercel_blob

        pathname = build_snapshot_pathname(sprint_id, project_key)

        def _get(access_mode: str) -> Any:
            return vercel_blob.get_blob(
                pathname,
                access=access_mode,
                token=self.token,
            )

        try:
            try:
                result = _get(self.access)
            except Exception as first_exc:
                msg = str(first_exc).lower()
                if "not found" in msg or "404" in msg:
                    logger.warning("Snapshot '%s' não encontrado no Vercel Blob.", pathname)
                    return None
                if "public" in msg and self.access == "private":
                    result = _get("public")
                elif "private" in msg and self.access == "public":
                    result = _get("private")
                else:
                    raise

            if result is None:
                logger.warning("Snapshot '%s' não encontrado no Vercel Blob.", pathname)
                return None

            raw_body = getattr(result, "body", None)
            if raw_body is None:
                return None
            if isinstance(raw_body, (bytes, bytearray)):
                return json.loads(raw_body.decode("utf-8"))
            return json.loads(str(raw_body))
        except Exception as exc:
            msg = str(exc).lower()
            if "not found" in msg or "404" in msg:
                logger.warning("Snapshot '%s' não encontrado no Vercel Blob.", pathname)
                return None
            raise StorageError(
                f"Falha ao carregar snapshot '{pathname}' do Vercel Blob: {exc}"
            ) from exc


def get_storage(settings: Settings) -> SnapshotStorage:
    """Seleciona Vercel Blob se o token estiver configurado; caso contrário usa /tmp."""
    if settings.is_blob_configured:
        return VercelBlobStorage(token=settings.blob_read_write_token)
    logger.info(
        "BLOB_READ_WRITE_TOKEN ausente; usando fallback local em %s.",
        settings.local_snapshot_dir,
    )
    return LocalFileStorage(base_dir=settings.local_snapshot_dir)
