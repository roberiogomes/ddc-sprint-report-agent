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
    """Storage de snapshots via API REST do Vercel Blob (suporta stores Private e Public)."""

    API_VERSION = "12"

    def __init__(
        self,
        token: str,
        access: str = "private",
        timeout: int = 20,
        session: requests.Session | None = None,
    ) -> None:
        if not token:
            raise StorageError("BLOB_READ_WRITE_TOKEN não configurado.")
        self.token = token
        self.access = (access or "private").strip().lower()
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {self.token}",
                "x-api-version": self.API_VERSION,
            }
        )

    def _put_blob(
        self,
        url: str,
        payload_bytes: bytes,
        access_mode: str,
    ) -> requests.Response:
        headers = {
            "x-api-version": self.API_VERSION,
            "x-access": access_mode,
            "x-content-type": "application/json",
            "x-add-random-suffix": "0",
            "x-allow-overwrite": "1",
            "content-type": "application/json",
        }
        return self.session.put(
            url,
            data=payload_bytes,
            headers=headers,
            timeout=self.timeout,
        )

    def save_snapshot(
        self,
        sprint_id: str | int,
        snapshot_data: dict[str, Any],
        project_key: str = "DDC",
    ) -> str:
        pathname = build_snapshot_pathname(sprint_id, project_key)
        url = f"{VERCEL_BLOB_API_BASE}/{pathname}"
        payload_bytes = json.dumps(snapshot_data, ensure_ascii=False).encode("utf-8")

        try:
            response = self._put_blob(url, payload_bytes, self.access)
            if response.status_code == 400 and "public" in response.text.lower() and self.access == "private":
                response = self._put_blob(url, payload_bytes, "public")
            elif response.status_code == 400 and "private" in response.text.lower() and self.access == "public":
                response = self._put_blob(url, payload_bytes, "private")

            if not response.ok:
                raise StorageError(
                    f"Falha ao gravar snapshot '{pathname}' no Vercel Blob "
                    f"(HTTP {response.status_code}): {response.text[:300]}"
                )
        except requests.RequestException as exc:
            raise StorageError(
                f"Falha ao gravar snapshot '{pathname}' no Vercel Blob: {exc}"
            ) from exc

        blob_meta = response.json()
        blob_url = str(blob_meta.get("url") or url)
        logger.info("Snapshot salvo no Vercel Blob: %s", blob_url)
        return blob_url

    def load_snapshot(
        self,
        sprint_id: str | int,
        project_key: str = "DDC",
    ) -> dict[str, Any] | None:
        pathname = build_snapshot_pathname(sprint_id, project_key)
        try:
            list_resp = self.session.get(
                VERCEL_BLOB_API_BASE,
                params={"prefix": pathname, "limit": 10},
                timeout=self.timeout,
            )
            if not list_resp.ok:
                raise StorageError(
                    f"Falha ao listar snapshots no Vercel Blob para '{pathname}' "
                    f"(HTTP {list_resp.status_code}): {list_resp.text[:300]}"
                )
        except requests.RequestException as exc:
            raise StorageError(
                f"Falha ao listar snapshots no Vercel Blob para '{pathname}': {exc}"
            ) from exc

        blobs = list_resp.json().get("blobs") or []
        matching = [b for b in blobs if b.get("pathname") == pathname]
        if not matching:
            logger.warning("Snapshot '%s' não encontrado no Vercel Blob.", pathname)
            return None

        # Seleciona o blob mais recente caso exista mais de uma versão
        matching.sort(key=lambda b: str(b.get("uploadedAt") or ""), reverse=True)
        download_url = matching[0].get("downloadUrl") or matching[0].get("url")
        if not download_url:
            return None

        try:
            file_resp = self.session.get(str(download_url), timeout=self.timeout)
            if not file_resp.ok:
                raise StorageError(
                    f"Falha ao baixar snapshot '{pathname}' "
                    f"(HTTP {file_resp.status_code}): {file_resp.text[:300]}"
                )
            return file_resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise StorageError(
                f"Falha ao baixar conteúdo do snapshot '{pathname}': {exc}"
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
