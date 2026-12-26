"""Jellyfin REST API client supporting API key auth and single-episode refreshes."""

from __future__ import annotations

import getpass
import json
import urllib.parse
import urllib.request
from typing import Any

from . import __version__
from .models import EpisodeRecord


class JellyfinClient:
    """Minimal stdlib Jellyfin REST client for exact single-episode refresh."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.username = username
        self.password = password
        self._token: str | None = api_key or None
        self._user_id: str | None = None
        self._series_cache: dict[str, str | None] = {}
        self._episodes_cache: dict[str, list[dict[str, Any]]] = {}

    def _auth_headers(self) -> dict[str, str]:
        if self._token is None:
            self.authenticate()
        assert self._token is not None
        return {"X-Emby-Token": self._token}

    def authenticate(self) -> None:
        if self.api_key:
            self._token = self.api_key
            return
        if not self.username:
            raise ValueError("Jellyfin refresh requires JELLYFIN_API_KEY or --jellyfin-user.")
        pw = self.password or getpass.getpass(f"Jellyfin password for {self.username}: ")
        self.password = pw
        auth_header = (
            f'MediaBrowser Client="jellyfin-episode-fixer", Device="CLI", '
            f'DeviceId="jellyfin-episode-fixer", Version="{__version__}"'
        )
        req = urllib.request.Request(
            f"{self.base_url}/Users/AuthenticateByName",
            data=json.dumps({"Username": self.username, "Pw": pw}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Emby-Authorization": auth_header},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            auth_data = json.loads(resp.read().decode("utf-8"))
        self._token = auth_data["AccessToken"]
        self._user_id = auth_data["User"]["Id"]

    def _get_json(self, path_and_query: str) -> dict[str, Any]:
        req = urllib.request.Request(f"{self.base_url}{path_and_query}", headers=self._auth_headers())
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def _find_series_id(self, show_name: str) -> str | None:
        cache_key = show_name.strip().lower()
        if cache_key in self._series_cache:
            return self._series_cache[cache_key]

        query = urllib.parse.quote(show_name)
        if self._user_id:
            url = f"/Users/{self._user_id}/Items?IncludeItemTypes=Series&Recursive=true&SearchTerm={query}"
        else:
            url = f"/Items?IncludeItemTypes=Series&Recursive=true&SearchTerm={query}"

        candidates = self._get_json(url).get("Items", [])
        # Exact case-insensitive match prevents 'Bluey' colliding with 'Bluey Minisodes'
        exact = [s for s in candidates if str(s.get("Name", "")).strip().lower() == cache_key]
        series_id = str(exact[0]["Id"]) if len(exact) == 1 else None
        if series_id is None:
            print(f"[Jellyfin] Could not uniquely match Series '{show_name}' (found {len(exact)}); skipping refresh.")
        self._series_cache[cache_key] = series_id
        return series_id

    def _get_episodes(self, series_id: str) -> list[dict[str, Any]]:
        if series_id in self._episodes_cache:
            return self._episodes_cache[series_id]

        if self._user_id:
            url = f"/Shows/{series_id}/Episodes?userId={self._user_id}&Fields=Path"
        else:
            url = f"/Items?ParentId={series_id}&IncludeItemTypes=Episode&Recursive=true&Fields=Path"

        items = self._get_json(url).get("Items", [])
        episodes = [item for item in items if isinstance(item, dict)]
        self._episodes_cache[series_id] = episodes
        return episodes

    def refresh_single_episode(
        self,
        show_name: str,
        season_num: int,
        rec: EpisodeRecord,
        container_video_path: str,
    ) -> None:
        """Find the exact episode item in Jellyfin and refresh ONLY that episode."""
        series_id = self._find_series_id(show_name)
        if series_id is None:
            return

        episodes = self._get_episodes(series_id)
        # Match by exact container Path first, falling back to (ParentIndexNumber, IndexNumber)
        matched_ep = next((e for e in episodes if e.get("Path") == container_video_path), None)
        if matched_ep is None and rec.episode is not None:
            matched_ep = next(
                (
                    e
                    for e in episodes
                    if e.get("ParentIndexNumber") == season_num and e.get("IndexNumber") == rec.episode
                ),
                None,
            )

        if matched_ep is None:
            print(f"[Jellyfin] Episode '{rec.video_name}' not found via API; skipping refresh.")
            return

        ep_id = matched_ep["Id"]
        refresh_url = (
            f"{self.base_url}/Items/{ep_id}/Refresh"
            "?Recursive=false&ImageRefreshMode=FullRefresh&MetadataRefreshMode=Default"
            "&ReplaceAllImages=false&ReplaceAllMetadata=false"
        )
        req = urllib.request.Request(refresh_url, headers=self._auth_headers(), method="POST")
        with urllib.request.urlopen(req, timeout=15):
            print(f"[Jellyfin] Refreshed single episode '{matched_ep.get('Name')}' (ID: {ep_id}).")
