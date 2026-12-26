"""Data models for jellyfin-episode-fixer."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath


@dataclass
class EpisodeRecord:
    """Represents a single remote or local video episode and its parsed NFO metadata."""

    video_name: str
    thumbs: list[str]
    nfo_name: str | None
    nfo_xml: str | None
    nfo_has_bom: bool = False
    showtitle: str = ""
    season: int | None = None
    episode: int | None = None
    episode_end: int | None = None
    title: str = ""
    originaltitle: str = ""
    plot: str = ""
    poster: str = ""

    @property
    def stem(self) -> str:
        return PurePosixPath(self.video_name).stem

    @property
    def ep_code_label(self) -> str:
        if self.episode is not None and self.episode_end is not None:
            return f"E{self.episode:02d}-E{self.episode_end:02d}"
        if self.episode is not None:
            return f"E{self.episode:02d}"
        m = re.search(r"(S\d+E\d+(?:E\d+)?)", self.video_name, flags=re.IGNORECASE)
        return m.group(1).upper() if m else "?"

    def to_snapshot_dict(self) -> dict[str, object]:
        return {
            "video_name": self.video_name,
            "showtitle": self.showtitle,
            "season": self.season,
            "episode": self.episode,
            "episode_end": self.episode_end,
            "title": self.title,
            "originaltitle": self.originaltitle,
            "plot": self.plot,
        }

    @classmethod
    def from_snapshot_dict(cls, data: dict[str, object]) -> EpisodeRecord:
        season_raw = data.get("season")
        ep_raw = data.get("episode")
        ep_end_raw = data.get("episode_end")
        return cls(
            video_name=str(data.get("video_name", "")),
            thumbs=[],
            nfo_name=None,
            nfo_xml=None,
            showtitle=str(data.get("showtitle", "")),
            season=int(season_raw) if isinstance(season_raw, int) else None,
            episode=int(ep_raw) if isinstance(ep_raw, int) else None,
            episode_end=int(ep_end_raw) if isinstance(ep_end_raw, int) else None,
            title=str(data.get("title", "")),
            originaltitle=str(data.get("originaltitle", "")),
            plot=str(data.get("plot", "")),
        )


@dataclass
class ImageInfo:
    """Validated image metadata extracted from file magic bytes and headers."""

    fmt: str  # "webp" | "jpeg" | "png"
    width: int | None
    height: int | None
    size_bytes: int
    ext_matches_format: bool
    warnings: list[str] = field(default_factory=list)


@dataclass
class PlannedEpisodeAction:
    """Result of matching a single local image against a season's episode list."""

    image_path: str
    status: str  # "matched" | "ambiguous" | "unmatched" | "invalid"
    reason: str = ""
    episode: EpisodeRecord | None = None
    score: float = 0.0
    runner_up: EpisodeRecord | None = None
    runner_up_score: float = 0.0
    nfo_score: float | None = None
    image_info: ImageInfo | None = None
