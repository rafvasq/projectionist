"""
clients/sonarr.py
Sonarr API adapter service.
Handles TV series lookup (by TVDB ID, TMDB ID, or title), series deletion (with file removal),
active download queue (`GET /api/v3/queue`), and monitored missing episodes (`GET /api/v3/wanted/missing`).
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Union

import requests

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT: float = 10.0


class SonarrService:
    """Adapter client for Sonarr v3/v4 REST API."""

    def __init__(
        self,
        url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.url = (url or "").rstrip("/")
        self.api_key = api_key or ""
        self.timeout = float(timeout)

    @classmethod
    def from_config(cls, cfg: Optional[dict[str, Any]] = None) -> SonarrService:
        if cfg is None:
            from projectionist.config import load_config
            cfg = load_config()

        sonarr_cfg = cfg.get("sonarr", {}) if isinstance(cfg, dict) else {}
        return cls(
            url=sonarr_cfg.get("url", ""),
            api_key=sonarr_cfg.get("api_key", ""),
            timeout=float(sonarr_cfg.get("timeout", DEFAULT_TIMEOUT)),
        )

    @property
    def is_configured(self) -> bool:
        return bool(self.url and self.api_key)

    @property
    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            return {}
        return {"X-Api-Key": self.api_key}

    def list_series(self) -> Optional[list[dict[str, Any]]]:
        """Fetch all series in Sonarr (`GET /api/v3/series`)."""
        if not self.is_configured:
            return None
        try:
            resp = requests.get(
                f"{self.url}/api/v3/series",
                headers=self._headers,
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    return [s for s in data if isinstance(s, dict)]
                return []
            logger.error("Sonarr /series failed with HTTP %d: %s", resp.status_code, resp.text[:200])
            return None
        except (requests.RequestException, ValueError) as exc:
            logger.error("Sonarr /series error: %s", exc)
            return None

    def find_series(
        self,
        tvdb_id: Optional[Union[int, str]] = None,
        tmdb_id: Optional[Union[int, str]] = None,
        title: Optional[str] = None,
        year: Optional[int] = None,
    ) -> Optional[dict[str, Any]]:
        """
        Locate a Sonarr series record by TVDB ID (preferred), TMDB ID (Sonarr v4+),
        or normalized title (+ optional year).
        """
        if not self.is_configured:
            logger.warning("Sonarr find_series skipped: service is not configured")
            return None

        all_series = self.list_series()
        if not all_series:
            return None

        if tvdb_id is not None and str(tvdb_id).strip():
            try:
                target_tvdb = int(tvdb_id)
                for s in all_series:
                    if s.get("tvdbId") == target_tvdb:
                        return s
            except (ValueError, TypeError):
                pass

        if tmdb_id is not None and str(tmdb_id).strip():
            try:
                target_tmdb = int(tmdb_id)
                for s in all_series:
                    if s.get("tmdbId") == target_tmdb:
                        return s
            except (ValueError, TypeError):
                pass

        if title and title.strip():
            clean = title.strip().lower()
            for s in all_series:
                s_title = str(s.get("title") or "").strip().lower()
                if s_title == clean and (year is None or s.get("year") == year):
                    return s

        return None

    def delete_series(
        self,
        sonarr_id: Union[int, str],
        delete_files: bool = True,
        add_import_exclusion: bool = False,
    ) -> bool:
        """Delete a TV series from Sonarr (`DELETE /api/v3/series/{id}`)."""
        if not self.is_configured:
            logger.warning("Sonarr delete_series skipped: service is not configured")
            return False

        try:
            numeric_id = int(sonarr_id)
        except (ValueError, TypeError):
            logger.error("Sonarr delete_series failed: invalid sonarr_id '%s'", sonarr_id)
            return False

        params = {
            "deleteFiles": "true" if delete_files else "false",
            "addImportListExclusion": "true" if add_import_exclusion else "false",
        }
        try:
            resp = requests.delete(
                f"{self.url}/api/v3/series/{numeric_id}",
                params=params,
                headers=self._headers,
                timeout=self.timeout,
            )
            if resp.status_code in (200, 202, 204):
                logger.info("Successfully deleted series (Sonarr ID %d, deleteFiles=%s)", numeric_id, delete_files)
                return True
            logger.error(
                "Sonarr deletion failed for ID %d with HTTP %d: %s",
                numeric_id,
                resp.status_code,
                resp.text[:200],
            )
            return False
        except requests.RequestException as exc:
            logger.error("Sonarr deletion network error for ID %d: %s", numeric_id, exc)
            return False
        except Exception as exc:
            logger.error("Unexpected error in Sonarr deletion for ID %d: %s", numeric_id, exc)
            return False

    def _records(self, path: str, params: dict[str, Any]) -> Optional[tuple[list[dict[str, Any]], int]]:
        if not self.is_configured:
            return None
        try:
            resp = requests.get(
                f"{self.url}/api/v3{path}",
                params=params,
                headers=self._headers,
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                logger.error("Sonarr %s failed with HTTP %d: %s", path, resp.status_code, resp.text[:200])
                return None
            data = resp.json()
            records = [r for r in data.get("records", []) if isinstance(r, dict)]
            return records, int(data.get("totalRecords", len(records)))
        except (requests.RequestException, ValueError) as exc:
            logger.error("Sonarr %s error: %s", path, exc)
            return None

    def get_queue(self, page_size: int = 50) -> Optional[tuple[list[dict[str, Any]], int]]:
        """Active episode downloads (`GET /api/v3/queue`) with series and episode metadata attached."""
        return self._records(
            "/queue",
            {"page": 1, "pageSize": page_size, "includeSeries": "true", "includeEpisode": "true"},
        )

    def get_missing(self, page_size: int = 100) -> Optional[tuple[list[dict[str, Any]], int]]:
        """Monitored episodes with no file (`GET /api/v3/wanted/missing`) with series metadata attached."""
        return self._records(
            "/wanted/missing",
            {"page": 1, "pageSize": page_size, "includeSeries": "true", "monitored": "true"},
        )
