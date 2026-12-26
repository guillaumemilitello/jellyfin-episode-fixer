"""TOML configuration loading and precedence helpers (stdlib only)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CONTAINER_ROOT = "/videos/TVShows"
DEFAULT_LOCAL_MEDIA_ROOT = "media"
DEFAULT_BACKUP_DIR = "backups"
DEFAULT_TRANSPORT = "scp-legacy"
DEFAULT_AUTH_MODE = "auto"
DEFAULT_MIN_SCORE = 0.80
DEFAULT_MIN_MARGIN = 0.12
DEFAULT_MIN_IMAGE_WIDTH = 160
DEFAULT_MIN_IMAGE_HEIGHT = 90
DEFAULT_SEGMENT_SEPARATORS: tuple[str, ...] = (" - ", ".-.")
DEFAULT_PREFIX_REGEX = r"^\d+[a-z]?_"

VALID_TRANSPORTS = ("scp-legacy", "scp", "local")
VALID_AUTH_MODES = ("auto", "key", "password")


@dataclass
class ShowProfile:
    """Per-show acquisition and matching rules loaded from `[shows."<Name>"]`."""

    name: str
    source: str = "manual"
    wiki_base_url: str = ""
    language: str = "English"
    episode_structure: str = "single"  # "single" | "two-part-a-only"
    segment_separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS
    extra_release_tags: tuple[str, ...] = ()
    filename_prefix_regex: str = DEFAULT_PREFIX_REGEX


@dataclass
class AppConfig:
    """Resolved runtime settings across CLI flags, environment variables, and config.toml."""

    local_media_root: str = DEFAULT_LOCAL_MEDIA_ROOT
    remote_root: str | None = None
    container_root: str = DEFAULT_CONTAINER_ROOT
    backup_dir: str = DEFAULT_BACKUP_DIR
    host: str | None = None
    user: str | None = None
    password: str | None = None
    ssh_key: str | None = None
    auth_mode: str = DEFAULT_AUTH_MODE
    transport: str = DEFAULT_TRANSPORT
    preserve_thumb_acl: bool = True
    jellyfin_url: str | None = None
    jellyfin_user: str | None = None
    jellyfin_password: str | None = None
    jellyfin_api_key: str | None = None
    min_score: float = DEFAULT_MIN_SCORE
    min_margin: float = DEFAULT_MIN_MARGIN
    min_image_width: int = DEFAULT_MIN_IMAGE_WIDTH
    min_image_height: int = DEFAULT_MIN_IMAGE_HEIGHT
    extra_release_tags: tuple[str, ...] = ()
    shows: dict[str, ShowProfile] = field(default_factory=dict)

    def profile_for_show(self, show_name: str) -> ShowProfile:
        """Return matching ShowProfile (case-insensitive) or defaults."""
        if show_name in self.shows:
            return self.shows[show_name]
        lowered = show_name.strip().lower()
        for key, profile in self.shows.items():
            if key.strip().lower() == lowered:
                return profile
        return ShowProfile(name=show_name)

    def release_tags_for_show(self, show_name: str) -> tuple[str, ...]:
        """Combine global and show-specific extra release tags."""
        profile = self.profile_for_show(show_name)
        seen: list[str] = []
        for tag in (*self.extra_release_tags, *profile.extra_release_tags):
            cleaned = tag.strip()
            if cleaned and cleaned.lower() not in {t.lower() for t in seen}:
                seen.append(cleaned)
        return tuple(seen)


def find_repo_root() -> Path:
    """Return the repository root directory containing `src/`."""
    return Path(__file__).resolve().parent.parent.parent


def load_toml_config(config_path: Path | None) -> dict[str, Any]:
    """Load TOML config from `--config`, repo root `config.toml`, or CWD `config.toml`."""
    candidates: list[Path]
    if config_path is not None:
        if not config_path.is_file():
            raise ValueError(f"Config file not found: {config_path}")
        candidates = [config_path]
    else:
        candidates = [find_repo_root() / "config.toml", Path.cwd() / "config.toml"]

    for candidate in candidates:
        if candidate.is_file():
            with candidate.open("rb") as f:
                data = tomllib.load(f)
            if not isinstance(data, dict):
                raise ValueError(f"Invalid TOML config in {candidate}")
            return data
    return {}


def _resolve_setting(
    cli_val: Any,
    env_name: str | None,
    cfg_section: dict[str, Any],
    cfg_key: str,
    default: Any = None,
) -> Any:
    if cli_val is not None:
        return cli_val
    if env_name:
        env_val = os.environ.get(env_name)
        if env_val not in (None, ""):
            return env_val
    cfg_val = cfg_section.get(cfg_key)
    if cfg_val not in (None, ""):
        return cfg_val
    return default


def _parse_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return default


def _parse_str_tuple(raw: Any, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    if isinstance(raw, list):
        items = tuple(str(x) for x in raw if str(x))
        return items if items else default
    return default


def _parse_shows(raw_shows: dict[str, Any]) -> dict[str, ShowProfile]:
    profiles: dict[str, ShowProfile] = {}
    for show_name, section in raw_shows.items():
        if not isinstance(section, dict):
            continue
        # Accept legacy `two_part_policy` key cleanly alongside `episode_structure`
        ep_structure = str(
            section.get("episode_structure") or section.get("two_part_policy") or "single"
        ).strip()
        profiles[show_name] = ShowProfile(
            name=show_name,
            source=str(section.get("source") or "manual").strip(),
            wiki_base_url=str(section.get("wiki_base_url") or "").strip(),
            language=str(section.get("language") or "English").strip(),
            episode_structure=ep_structure,
            segment_separators=_parse_str_tuple(section.get("segment_separators"), DEFAULT_SEGMENT_SEPARATORS),
            extra_release_tags=_parse_str_tuple(section.get("extra_release_tags")),
            filename_prefix_regex=str(section.get("filename_prefix_regex") or DEFAULT_PREFIX_REGEX),
        )
    return profiles


def resolve_app_config(args: Any, raw_cfg: dict[str, Any]) -> AppConfig:
    """Resolve AppConfig with precedence: CLI flags > env vars > config.toml > defaults."""
    paths_cfg = raw_cfg.get("paths", {}) if isinstance(raw_cfg.get("paths"), dict) else {}
    nas_cfg = raw_cfg.get("nas", {}) if isinstance(raw_cfg.get("nas"), dict) else {}
    jf_cfg = raw_cfg.get("jellyfin", {}) if isinstance(raw_cfg.get("jellyfin"), dict) else {}
    match_cfg = raw_cfg.get("matching", {}) if isinstance(raw_cfg.get("matching"), dict) else {}
    shows_cfg = raw_cfg.get("shows", {}) if isinstance(raw_cfg.get("shows"), dict) else {}

    transport = str(_resolve_setting(args.transport, "NAS_TRANSPORT", nas_cfg, "transport", DEFAULT_TRANSPORT)).lower()
    if transport not in VALID_TRANSPORTS:
        raise ValueError(f"Unsupported transport '{transport}'. Expected one of: {', '.join(VALID_TRANSPORTS)}.")

    auth_mode = str(_resolve_setting(args.auth_mode, "NAS_AUTH_MODE", nas_cfg, "auth", DEFAULT_AUTH_MODE)).lower()
    if auth_mode not in VALID_AUTH_MODES:
        raise ValueError(f"Unsupported auth mode '{auth_mode}'. Expected one of: {', '.join(VALID_AUTH_MODES)}.")

    preserve_thumb_acl = _parse_bool(
        nas_cfg.get("preserve_thumb_acl"),
        default=(transport == "scp-legacy"),
    )

    return AppConfig(
        local_media_root=str(
            _resolve_setting(args.local_media_root, "LOCAL_MEDIA_ROOT", paths_cfg, "local_media_root", DEFAULT_LOCAL_MEDIA_ROOT)
        ),
        remote_root=_resolve_setting(args.remote_root, "REMOTE_ROOT", paths_cfg, "remote_root"),
        container_root=str(
            _resolve_setting(args.container_root, "CONTAINER_ROOT", paths_cfg, "container_root", DEFAULT_CONTAINER_ROOT)
        ),
        backup_dir=str(_resolve_setting(args.backup_dir, "BACKUP_DIR", paths_cfg, "backup_dir", DEFAULT_BACKUP_DIR)),
        host=_resolve_setting(args.host, "NAS_HOST", nas_cfg, "host"),
        user=_resolve_setting(args.user, "NAS_USER", nas_cfg, "user"),
        password=_resolve_setting(args.password, "NAS_PASSWORD", {}, ""),
        ssh_key=_resolve_setting(args.ssh_key, "NAS_SSH_KEY", nas_cfg, "ssh_key"),
        auth_mode=auth_mode,
        transport=transport,
        preserve_thumb_acl=preserve_thumb_acl,
        jellyfin_url=_resolve_setting(args.jellyfin_url, "JELLYFIN_URL", jf_cfg, "url"),
        jellyfin_user=_resolve_setting(args.jellyfin_user, "JELLYFIN_USER", jf_cfg, "user"),
        jellyfin_password=_resolve_setting(args.jellyfin_password, "JELLYFIN_PASSWORD", {}, ""),
        # API key is accepted only via CLI flag or env var — never read from config.toml
        jellyfin_api_key=_resolve_setting(args.jellyfin_api_key, "JELLYFIN_API_KEY", {}, ""),
        min_score=float(_resolve_setting(args.min_score, None, match_cfg, "min_score", DEFAULT_MIN_SCORE)),
        min_margin=float(_resolve_setting(args.min_margin, None, match_cfg, "min_margin", DEFAULT_MIN_MARGIN)),
        min_image_width=int(
            _resolve_setting(args.min_width, None, match_cfg, "min_image_width", DEFAULT_MIN_IMAGE_WIDTH)
        ),
        min_image_height=int(
            _resolve_setting(args.min_height, None, match_cfg, "min_image_height", DEFAULT_MIN_IMAGE_HEIGHT)
        ),
        extra_release_tags=_parse_str_tuple(match_cfg.get("extra_release_tags")),
        shows=_parse_shows(shows_cfg),
    )
