#!/usr/bin/env python3
"""Episode-level thumbnail & NFO fixer for Synology NAS + Jellyfin.

Operates on ONE episode at a time to prevent bulk mis-mapping across a season:
1. Infers `<Show>/Season <N>` from `--image` (e.g. `media/Paw Patrol/Season 10/20A_...webp`)
   and maps it safely to `<remote-root>/<Show>/Season <N>` using POSIX paths.
2. Fetches the remote episode list and `.nfo` XML metadata, then cross-checks
   `<showtitle>` and `<season>` in the `.nfo` against the local `<Show>` and `<Season>`
   so an image can never be uploaded to the wrong show or season.
3. Matches the target episode unambiguously (by explicit `--episode` and/or normalized
   title similarity with a minimum confidence and runner-up margin check), and verifies
   that the video filename and `.nfo` `<title>` agree before writing anything.
4. Uploads ONLY that episode's `<video_stem>-thumb.<ext>` (with `chmod 644`), removes
   stale `-thumb.<other_ext>` for that episode only, updates `<art><poster>` (and
   optional `--set-title` / `--set-original-title` / `--set-plot`) in-place inside
   the `.nfo` to preserve Synology ACLs, and optionally refreshes ONLY that single
   episode item via the Jellyfin REST API.

Configuration precedence: CLI flags > environment variables > config.toml (`--config`).
Requires Python 3.11+ and OpenSSH (`ssh` / `scp`) in PATH. No third-party packages.
"""

from __future__ import annotations

import argparse
import difflib
import getpass
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts"}
IMAGE_EXTS = {".webp", ".jpg", ".jpeg", ".png"}

BASE_RELEASE_TAGS = (
    "1080p",
    "720p",
    "2160p",
    r"web-?dl",
    "nf",
    "amzn",
    r"ddp5\.?1",
    "x264",
    r"h\.?264",
)
DEFAULT_SEGMENT_SEPARATORS = (" - ", ".-.")
EXTRA_RELEASE_TAGS: tuple[str, ...] = ()
SEGMENT_SEPARATORS: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS
DEFAULT_CONTAINER_ROOT = "/videos/TVShows"
DEFAULT_MIN_SCORE = 0.80
DEFAULT_MIN_MARGIN = 0.12

HEX_ESCAPES = {
    "_28": "(",
    "_29": ")",
    "_2c": ",",
    "_27": "'",
    "_26": "&",
    "_21": "!",
    "_3a": ":",
    "_3f": "?",
    "_2b": "+",
    "_2f": "/",
}


@dataclass
class EpisodeRecord:
    """Represents a single remote video episode and its parsed NFO metadata."""

    video_name: str
    thumbs: list[str]
    nfo_name: str | None
    nfo_xml: str | None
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


def build_release_tag_pattern(extra_tags: tuple[str, ...] = ()) -> str:
    """Build a regex alternation matching standard and config-provided release tags."""
    tags = list(BASE_RELEASE_TAGS)
    for tag in extra_tags:
        cleaned = tag.strip()
        if cleaned:
            tags.append(re.escape(cleaned))
    return "(?:" + "|".join(tags) + ")"


def build_segment_split_pattern(separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS) -> str:
    """Build a regex matching configured episode segment separators."""
    parts = [re.escape(sep) if sep.strip() != "-" else r"\s+-\s+" for sep in separators if sep]
    if not parts:
        parts = [r"\.\-\.", r"\s+-\s+"]
    return "|".join(parts)


def load_config(config_path: Path | None) -> dict[str, Any]:
    """Load TOML config from `--config`, repo root `config.toml`, or CWD `config.toml`."""
    candidates: list[Path]
    if config_path is not None:
        if not config_path.is_file():
            raise ValueError(f"Config file not found: {config_path}")
        candidates = [config_path]
    else:
        repo_root = Path(__file__).resolve().parent.parent
        candidates = [repo_root / "config.toml", Path.cwd() / "config.toml"]

    for candidate in candidates:
        if candidate.is_file():
            with candidate.open("rb") as f:
                data = tomllib.load(f)
            if not isinstance(data, dict):
                raise ValueError(f"Invalid TOML config in {candidate}")
            return data
    return {}


def normalize_text(text: str) -> str:
    """Normalize a filename or title into lowercase alphanumeric tokens."""
    s = text.lower()
    for code, ch in HEX_ESCAPES.items():
        s = s.replace(code, ch)

    # Strip file extension if present
    s = re.sub(r"\.(?:webp|jpg|jpeg|png|mkv|mp4|avi|m4v|mov|ts|nfo)$", "", s)
    # Strip leading episode prefixes like 20A_, 3_, S10E36E37
    s = re.sub(r"^\d+[a-z]?_", "", s)
    s = re.sub(r"^.*?s\d+e\d+(?:e\d+)?[\._\s-]*", "", s)
    # Strip Fandom / release tags
    s = re.sub(r"[\(_\s-]*(?:hq|title[\s_]*card)[\)\s_]*$", "", s)
    release_pat = build_release_tag_pattern(EXTRA_RELEASE_TAGS)
    s = re.sub(rf"\b{release_pat}\b.*", "", s)

    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def extract_segments_from_stem(video_stem: str) -> list[str]:
    """Extract normalized segment title(s) from a video filename stem."""
    cleaned = re.sub(r"^.*?s\d+e\d+(?:e\d+)?[\._\s-]*", "", video_stem, flags=re.IGNORECASE)
    release_pat = build_release_tag_pattern(EXTRA_RELEASE_TAGS)
    cleaned = re.sub(
        rf"[\._\s]*{release_pat}.*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    split_pat = build_segment_split_pattern(SEGMENT_SEPARATORS)
    parts = [normalize_text(p) for p in re.split(split_pat, cleaned) if p.strip()]
    return [p for p in parts if p]


def extract_first_segment_from_stem(video_stem: str) -> str:
    """Extract normalized first segment title from a video filename stem."""
    segs = extract_segments_from_stem(video_stem)
    return segs[0] if segs else ""


def extract_first_segment_from_title(nfo_title: str) -> str:
    """Extract normalized first segment title from an NFO `<title>`."""
    first_part = nfo_title.split(" / ", maxsplit=1)[0]
    return normalize_text(first_part)


def compute_nfo_filename_score(rec: EpisodeRecord) -> float:
    """Compare NFO `<title>` against video filename stem segment-by-segment."""
    if not rec.title:
        return 0.0
    stem_segs = extract_segments_from_stem(rec.stem)
    if not stem_segs:
        return 1.0
    title_segs = [normalize_text(p) for p in rec.title.split(" / ") if p.strip()]
    if not title_segs:
        return 0.0
    if len(stem_segs) == len(title_segs):
        return min(similarity(ts, ss) for ts, ss in zip(title_segs, stem_segs))
    return min(
        similarity(title_segs[0], stem_segs[0]),
        similarity(normalize_text(rec.title), normalize_text(rec.stem)),
    )


def similarity(a: str, b: str) -> float:
    """Compute token-overlap + sequence similarity in [0.0, 1.0]."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        # High score when full title is contained (e.g. missing 'Jungle Pups:' prefix)
        shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
        if len(shorter) >= 10:
            return 0.92 + 0.08 * (len(shorter) / len(longer))
    a_tokens = set(a.split())
    b_tokens = set(b.split())
    overlap = len(a_tokens & b_tokens) / max(1, min(len(a_tokens), len(b_tokens)))
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    return 0.55 * overlap + 0.45 * seq


def infer_show_and_season(
    image_path: Path | None,
    explicit_show: str | None,
    explicit_season: int | None,
) -> tuple[str, int, str]:
    """Infer `<Show>` and `<Season N>` from `--image`'s parent directories or CLI flags.

    Expected local layout: `<local_root>/<Show>/Season <N>/<image_file>`.
    Returns `(show_name, season_number, season_folder_name)`.
    """
    inferred_show: str | None = None
    inferred_season_num: int | None = None
    inferred_season_folder: str | None = None

    if image_path is not None:
        resolved = image_path.resolve()
        season_dir = resolved.parent
        show_dir = season_dir.parent
        m = re.match(r"^season[\s_]*(\d+)$", season_dir.name, flags=re.IGNORECASE)
        if m:
            inferred_season_num = int(m.group(1))
            inferred_season_folder = season_dir.name
            inferred_show = show_dir.name

    show = explicit_show or inferred_show
    season_num = explicit_season if explicit_season is not None else inferred_season_num

    if not show or season_num is None:
        raise ValueError(
            "Could not infer <Show> and <Season N> from path. "
            "Place the image inside '<Show>/Season <N>/' or pass --show and --season explicitly."
        )

    if inferred_show and explicit_show and normalize_text(inferred_show) != normalize_text(explicit_show):
        raise ValueError(
            f"Local folder show '{inferred_show}' disagrees with --show '{explicit_show}'."
        )
    if inferred_season_num is not None and explicit_season is not None and inferred_season_num != explicit_season:
        raise ValueError(
            f"Local folder season '{inferred_season_num}' disagrees with --season '{explicit_season}'."
        )

    season_folder = inferred_season_folder if (inferred_season_num == season_num and inferred_season_folder) else f"Season {season_num}"
    return show, season_num, season_folder


def resolve_remote_and_container_dirs(
    remote_root: str,
    container_root: str,
    show: str,
    season_folder: str,
    explicit_remote_dir: str | None,
) -> tuple[str, str]:
    """Map `<Show>/Season <N>` to remote NAS POSIX path and Jellyfin container POSIX path."""
    if explicit_remote_dir:
        remote_dir = posixpath.normpath(explicit_remote_dir)
        # Verify the explicit remote_dir still ends with matching Show / Season names
        r_path = PurePosixPath(remote_dir)
        if normalize_text(r_path.name) != normalize_text(season_folder) or normalize_text(r_path.parent.name) != normalize_text(show):
            raise ValueError(
                f"Safety check failed: --remote-dir '{remote_dir}' does not end with '{show}/{season_folder}'."
            )
    else:
        remote_dir = posixpath.join(remote_root.rstrip("/"), show, season_folder)

    container_dir = posixpath.join(container_root.rstrip("/"), show, season_folder)
    return remote_dir, container_dir


def create_askpass_script(password: str) -> Path:
    """Create a temporary SSH_ASKPASS helper for non-interactive ssh/scp."""
    if os.name == "nt":
        escaped = password.replace("^", "^^").replace("%", "%%")
        for ch in ("&", "|", "<", ">", "(", ")"):
            escaped = escaped.replace(ch, f"^{ch}")
        fd, path = tempfile.mkstemp(suffix=".cmd", prefix="askpass_")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"@echo off\nsetlocal DisableDelayedExpansion\necho {escaped}\n")
        return Path(path)

    fd, path = tempfile.mkstemp(suffix=".sh", prefix="askpass_")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(password)}\n")
    os.chmod(path, 0o700)
    return Path(path)


def build_ssh_env(askpass_path: Path | None) -> dict[str, str]:
    env = os.environ.copy()
    if askpass_path is not None:
        env["SSH_ASKPASS"] = str(askpass_path)
        env["SSH_ASKPASS_REQUIRE"] = "force"
        env["DISPLAY"] = "dummy"
    return env


def run_ssh(host: str, user: str, remote_cmd: str, env: dict[str, str], stdin_text: str | None = None) -> str:
    cmd = [
        "ssh",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=10",
        f"{user}@{host}",
        remote_cmd,
    ]
    stdin_bytes = stdin_text.replace("\r\n", "\n").encode("utf-8") if stdin_text is not None else None
    res = subprocess.run(cmd, env=env, input=stdin_bytes, capture_output=True)
    stdout_str = res.stdout.decode("utf-8", errors="replace")
    stderr_str = res.stderr.decode("utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(f"SSH failed ({res.returncode}): {stderr_str.strip()}")
    return stdout_str


def load_remote_episodes(host: str, user: str, remote_dir: str, env: dict[str, str]) -> list[EpisodeRecord]:
    """Fetch directory listing and all episode `.nfo` contents from `remote_dir`."""
    file_marker = "===DIR_LIST_END==="
    nfo_marker = "===NFO_BOUNDARY==="
    q_dir = shlex.quote(remote_dir)
    script = (
        f"if [ ! -d {q_dir} ]; then echo 'ERR_NO_DIR' >&2; exit 2; fi\n"
        f"ls -1 {q_dir}\n"
        f'echo "{file_marker}"\n'
        f"for f in {q_dir}/*.nfo; do\n"
        f'  [ -f "$f" ] || continue\n'
        f'  b=$(basename "$f")\n'
        f'  [ "$b" = "season.nfo" ] && continue\n'
        f'  echo "{nfo_marker}$b"\n'
        f'  cat "$f"\n'
        f'  echo ""\n'
        f"done\n"
    )
    out = run_ssh(host, user, "bash -s", env, stdin_text=script)
    listing_part, _, nfos_part = out.partition(file_marker)

    all_files = [line.strip() for line in listing_part.splitlines() if line.strip()]
    videos = sorted(f for f in all_files if PurePosixPath(f).suffix.lower() in VIDEO_EXTS)
    thumbs_by_stem: dict[str, list[str]] = {}
    for f in all_files:
        p = PurePosixPath(f)
        if p.suffix.lower() in IMAGE_EXTS and p.stem.endswith("-thumb"):
            base_stem = p.stem[: -len("-thumb")]
            thumbs_by_stem.setdefault(base_stem, []).append(f)

    nfos_by_name: dict[str, str] = {}
    for chunk in nfos_part.split(nfo_marker):
        chunk = chunk.lstrip("\r\n")
        if not chunk:
            continue
        name, _, xml_body = chunk.partition("\n")
        nfos_by_name[name.strip()] = xml_body.strip()

    records: list[EpisodeRecord] = []
    for v in videos:
        stem = PurePosixPath(v).stem
        nfo_name = f"{stem}.nfo" if f"{stem}.nfo" in nfos_by_name else None
        nfo_xml = nfos_by_name.get(nfo_name) if nfo_name else None
        rec = EpisodeRecord(
            video_name=v,
            thumbs=sorted(thumbs_by_stem.get(stem, [])),
            nfo_name=nfo_name,
            nfo_xml=nfo_xml,
        )
        if nfo_xml:
            try:
                root = ET.fromstring(nfo_xml.lstrip("\ufeff"))
                rec.showtitle = (root.findtext("showtitle") or "").strip()
                rec.title = (root.findtext("title") or "").strip()
                rec.originaltitle = (root.findtext("originaltitle") or "").strip()
                rec.plot = (root.findtext("plot") or "").strip()
                rec.poster = (root.findtext("art/poster") or "").strip()
                if (s_txt := (root.findtext("season") or "").strip()).isdigit():
                    rec.season = int(s_txt)
                if (e_txt := (root.findtext("episode") or "").strip()).isdigit():
                    rec.episode = int(e_txt)
                if (ee_txt := (root.findtext("episodenumberend") or "").strip()).isdigit():
                    rec.episode_end = int(ee_txt)
            except ET.ParseError as exc:
                print(f"Warning: could not parse {nfo_name}: {exc}", file=sys.stderr)
        records.append(rec)

    return records


def matches_episode_selector(rec: EpisodeRecord, selector: str) -> bool:
    """Check whether `rec` matches an explicit `--episode` selector (e.g. '36', 'E36', 'S10E36E37')."""
    sel = selector.strip().lower()
    if sel.isdigit():
        num = int(sel)
        if rec.episode == num or rec.episode_end == num:
            return True
        return bool(re.search(rf"s\d+e0*{num}(?:e|\b|\.)", rec.video_name, flags=re.IGNORECASE))

    # Match S10E36E37, E36, or exact substring of video filename
    m = re.fullmatch(r"e0*(\d+)", sel)
    if m:
        num = int(m.group(1))
        if rec.episode == num or rec.episode_end == num:
            return True
        return bool(re.search(rf"s\d+e0*{num}(?:e|\b|\.)", rec.video_name, flags=re.IGNORECASE))

    return sel in rec.video_name.lower()


def episode_title_score(norm_img: str, rec: EpisodeRecord) -> float:
    """Score `norm_img` against `rec`, preferring the video filename stem over potentially scrambled NFO titles."""
    seg_stem = extract_first_segment_from_stem(rec.stem)
    if seg_stem:
        # Video filename carries an episode title (ground truth); do not let a scrambled NFO title hijack matching
        return max(
            similarity(norm_img, seg_stem),
            similarity(norm_img, normalize_text(rec.stem)),
        )
    # Generic filename like 'Show.S01E03.1080p.mkv' without episode title -> match against NFO <title>
    return max(
        similarity(norm_img, extract_first_segment_from_title(rec.title)),
        similarity(norm_img, normalize_text(rec.title)),
    )


def select_single_episode(
    records: list[EpisodeRecord],
    episode_selector: str | None,
    image_path: Path | None,
    min_score: float,
    min_margin: float,
) -> tuple[EpisodeRecord, float]:
    """Select and validate a single target episode without ambiguity."""
    if episode_selector:
        candidates = [r for r in records if matches_episode_selector(r, episode_selector)]
        if not candidates:
            raise ValueError(f"No remote episode matched --episode '{episode_selector}'.")
        if len(candidates) > 1:
            names = ", ".join(r.video_name for r in candidates)
            raise ValueError(f"Ambiguous --episode '{episode_selector}' matched {len(candidates)} files: {names}")
        target = candidates[0]
        score = 1.0
        if image_path is not None:
            norm_img = normalize_text(image_path.name)
            score = episode_title_score(norm_img, target)
            if score < min_score:
                raise ValueError(
                    f"Safety block: --episode '{episode_selector}' selected '{target.video_name}', "
                    f"but image '{image_path.name}' only scored {score:.2f} (< --min-score {min_score:.2f})."
                )
        return target, score

    if image_path is None:
        raise ValueError("Provide --episode (for --inspect / metadata edit) or --image (to match an episode image).")

    norm_img = normalize_text(image_path.name)
    scored: list[tuple[float, EpisodeRecord]] = [(episode_title_score(norm_img, r), r) for r in records]

    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best_rec = scored[0]
    runner_up_score = scored[1][0] if len(scored) > 1 else 0.0

    if best_score < min_score:
        raise ValueError(
            f"No confident match for '{image_path.name}'. Best candidate was "
            f"'{best_rec.video_name}' with score {best_score:.2f} (< --min-score {min_score:.2f}). "
            f"Pass --episode explicitly if intended."
        )
    if (best_score - runner_up_score) < min_margin:
        runner_up = scored[1][1]
        raise ValueError(
            f"Ambiguous match for '{image_path.name}':\n"
            f"  1) {best_score:.2f} - {best_rec.video_name}\n"
            f"  2) {runner_up_score:.2f} - {runner_up.video_name}\n"
            f"Pass --episode explicitly to disambiguate."
        )
    return best_rec, best_score


def validate_episode_safety(
    rec: EpisodeRecord,
    expected_show: str,
    expected_season: int,
    allow_nfo_mismatch: bool,
    updating_metadata: bool,
) -> None:
    """Verify show/season identity and NFO-vs-filename consistency for the episode."""
    if rec.showtitle and normalize_text(rec.showtitle) != normalize_text(expected_show):
        raise ValueError(
            f"Show mismatch! Local folder expects show '{expected_show}', "
            f"but NFO <showtitle> is '{rec.showtitle}'."
        )
    if rec.season is not None and rec.season != expected_season:
        raise ValueError(
            f"Season mismatch! Local folder expects Season {expected_season}, "
            f"but NFO <season> is {rec.season}."
        )

    if rec.title and not updating_metadata:
        nfo_vs_file = compute_nfo_filename_score(rec)
        if nfo_vs_file < 0.70 and not allow_nfo_mismatch:
            raise ValueError(
                f"NFO metadata mismatch on '{rec.video_name}'!\n"
                f"  NFO <title>: {rec.title}\n"
                f"  Video stem : {rec.stem}\n"
                f"Fix the episode's NFO metadata using --set-title / --set-plot (or pass --allow-nfo-mismatch)."
            )


def resolve_auto_nfo_fix(rec: EpisodeRecord, all_records: list[EpisodeRecord]) -> tuple[str, str, str]:
    """Reconstruct (title, originaltitle, plot) for `rec` from the season's existing NFO segment pool."""
    # Build segment pool: normalized_segment_title -> (title, original_title, plot)
    pool: dict[str, tuple[str, str, str]] = {}
    for r in all_records:
        if not r.title:
            continue
        t_parts = [p.strip() for p in r.title.split(" / ") if p.strip()]
        ot_parts = [p.strip() for p in (r.originaltitle or r.title).split(" / ") if p.strip()]
        p_parts = [p.strip() for p in r.plot.split(" / ") if p.strip()]
        if len(ot_parts) != len(t_parts):
            ot_parts = t_parts
        if len(t_parts) == len(p_parts):
            for t, ot, pl in zip(t_parts, ot_parts, p_parts):
                pool.setdefault(normalize_text(t), (t, ot, pl))
        elif len(t_parts) == 1:
            pool.setdefault(normalize_text(t_parts[0]), (t_parts[0], ot_parts[0], r.plot))

    # Extract segment names from `rec.stem`
    cleaned = re.sub(r"^.*?s\d+e\d+(?:e\d+)?[\._\s-]*", "", rec.stem, flags=re.IGNORECASE)
    release_pat = build_release_tag_pattern(EXTRA_RELEASE_TAGS)
    cleaned = re.sub(
        rf"[\._\s]*{release_pat}.*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    split_pat = build_segment_split_pattern(SEGMENT_SEPARATORS)
    raw_segs = [p.replace(".", " ").strip() for p in re.split(split_pat, cleaned) if p.strip()]
    if not raw_segs:
        raise ValueError(f"Could not extract segment title(s) from video stem '{rec.stem}'.")

    titles: list[str] = []
    orig_titles: list[str] = []
    plots: list[str] = []
    for seg in raw_segs:
        norm_seg = normalize_text(seg)
        best_key = max(pool.keys(), key=lambda k: similarity(norm_seg, k), default=None)
        best_sim = similarity(norm_seg, best_key) if best_key else 0.0
        if best_key is None or best_sim < 0.80:
            raise ValueError(
                f"Cannot auto-fix NFO: segment '{seg}' was not confidently found in this season's NFO files "
                f"(best score {best_sim:.2f}). Use --set-title / --set-original-title / --set-plot explicitly."
            )
        t, ot, pl = pool[best_key]
        titles.append(t)
        orig_titles.append(ot)
        if pl:
            plots.append(pl)

    return " / ".join(titles), " / ".join(orig_titles), " / ".join(plots)


def build_updated_nfo_xml(
    rec: EpisodeRecord,
    new_poster_container_path: str | None,
    set_title: str | None,
    set_original_title: str | None,
    set_plot: str | None,
) -> str | None:
    """Return updated NFO XML string (preserving all other tags), or None if no NFO update."""
    if not rec.nfo_xml:
        return None

    root = ET.fromstring(rec.nfo_xml.lstrip("\ufeff"))
    changed = False

    if set_title is not None:
        el = root.find("title")
        if el is None:
            el = ET.SubElement(root, "title")
        if el.text != set_title:
            el.text = set_title
            changed = True

    effective_orig = set_original_title if set_original_title is not None else set_title
    if effective_orig is not None:
        orig_el = root.find("originaltitle")
        if orig_el is None:
            orig_el = ET.SubElement(root, "originaltitle")
        if orig_el.text != effective_orig:
            orig_el.text = effective_orig
            changed = True

    if set_plot is not None:
        plot_el = root.find("plot")
        if plot_el is None:
            plot_el = ET.SubElement(root, "plot")
        if plot_el.text != set_plot:
            plot_el.text = set_plot
            changed = True

    if new_poster_container_path is not None:
        art_el = root.find("art")
        if art_el is None:
            art_el = ET.SubElement(root, "art")
        poster_el = art_el.find("poster")
        if poster_el is None:
            poster_el = ET.SubElement(art_el, "poster")
        if poster_el.text != new_poster_container_path:
            poster_el.text = new_poster_container_path
            changed = True

    if not changed:
        return None

    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def update_single_episode_on_nas(
    host: str,
    user: str,
    remote_dir: str,
    rec: EpisodeRecord,
    image_path: Path | None,
    updated_nfo_xml: str | None,
    env: dict[str, str],
) -> None:
    """Upload thumbnail and/or update NFO in-place for ONE episode on the NAS."""
    pid_tag = os.getpid()
    bash_lines: list[str] = ["set -e"]

    if image_path is not None:
        ext = image_path.suffix.lower()
        remote_tmp_img = f"/tmp/thumbsync_{pid_tag}_img{ext}"
        scp_cmd = [
            "scp", "-O", "-o", "StrictHostKeyChecking=accept-new",
            str(image_path), f"{user}@{host}:{remote_tmp_img}",
        ]
        res = subprocess.run(scp_cmd, env=env, text=True, capture_output=True)
        if res.returncode != 0:
            raise RuntimeError(f"SCP image upload failed ({res.returncode}): {res.stderr.strip()}")

        target_thumb = posixpath.join(remote_dir, f"{rec.stem}-thumb{ext}")
        bash_lines.append(f"chmod 644 {shlex.quote(remote_tmp_img)}")
        for other_ext in IMAGE_EXTS:
            if other_ext != ext:
                stale = posixpath.join(remote_dir, f"{rec.stem}-thumb{other_ext}")
                bash_lines.append(f"rm -f {shlex.quote(stale)}")
        bash_lines.append(f"mv -f {shlex.quote(remote_tmp_img)} {shlex.quote(target_thumb)}")

    if updated_nfo_xml is not None and rec.nfo_name is not None:
        with tempfile.TemporaryDirectory() as tmpdir:
            local_nfo = Path(tmpdir) / rec.nfo_name
            local_nfo.write_text(updated_nfo_xml, encoding="utf-8-sig")
            remote_tmp_nfo = f"/tmp/thumbsync_{pid_tag}.nfo"
            scp_cmd = [
                "scp", "-O", "-o", "StrictHostKeyChecking=accept-new",
                str(local_nfo), f"{user}@{host}:{remote_tmp_nfo}",
            ]
            res = subprocess.run(scp_cmd, env=env, text=True, capture_output=True)
            if res.returncode != 0:
                raise RuntimeError(f"SCP NFO upload failed ({res.returncode}): {res.stderr.strip()}")

        target_nfo = posixpath.join(remote_dir, rec.nfo_name)
        # Overwrite in-place via `cat >` to preserve existing Synology ACLs (+) and ownership
        bash_lines.append(f"cat {shlex.quote(remote_tmp_nfo)} > {shlex.quote(target_nfo)}")
        bash_lines.append(f"rm -f {shlex.quote(remote_tmp_nfo)}")

    if len(bash_lines) > 1:
        run_ssh(host, user, "bash -s", env, stdin_text="\n".join(bash_lines) + "\n")


def refresh_single_episode_in_jellyfin(
    base_url: str,
    username: str,
    password: str,
    show_name: str,
    season_num: int,
    rec: EpisodeRecord,
    container_video_path: str,
) -> None:
    """Find the exact episode item in Jellyfin and refresh ONLY that episode."""
    base_url = base_url.rstrip("/")
    auth_header = (
        'MediaBrowser Client="jellyfin-episode-fixer", Device="CLI", '
        'DeviceId="jellyfin-episode-fixer", Version="0.1.0"'
    )

    req = urllib.request.Request(
        f"{base_url}/Users/AuthenticateByName",
        data=json.dumps({"Username": username, "Pw": password}).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Emby-Authorization": auth_header},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        auth_data = json.loads(resp.read().decode("utf-8"))

    token = auth_data["AccessToken"]
    user_id = auth_data["User"]["Id"]
    headers = {"X-Emby-Token": token}

    # Exact case-insensitive match on Series Name (prevents 'Bluey' matching 'Bluey Minisodes')
    search_url = (
        f"{base_url}/Users/{user_id}/Items"
        f"?IncludeItemTypes=Series&Recursive=true&SearchTerm={urllib.parse.quote(show_name)}"
    )
    with urllib.request.urlopen(urllib.request.Request(search_url, headers=headers), timeout=15) as resp:
        candidates = json.loads(resp.read().decode("utf-8")).get("Items", [])

    exact_series = [s for s in candidates if s.get("Name", "").strip().lower() == show_name.strip().lower()]
    if len(exact_series) != 1:
        print(f"[Jellyfin] Could not uniquely match Series '{show_name}' (found {len(exact_series)}); skipping refresh.")
        return

    series_id = exact_series[0]["Id"]
    eps_url = f"{base_url}/Shows/{series_id}/Episodes?userId={user_id}&Fields=Path"
    with urllib.request.urlopen(urllib.request.Request(eps_url, headers=headers), timeout=15) as resp:
        episodes = json.loads(resp.read().decode("utf-8")).get("Items", [])

    # Match by exact container Path first, falling back to (ParentIndexNumber, IndexNumber)
    matched_ep = next((e for e in episodes if e.get("Path") == container_video_path), None)
    if matched_ep is None and rec.episode is not None:
        matched_ep = next(
            (
                e for e in episodes
                if e.get("ParentIndexNumber") == season_num and e.get("IndexNumber") == rec.episode
            ),
            None,
        )

    if matched_ep is None:
        print(f"[Jellyfin] Episode '{rec.video_name}' not found via API; skipping refresh.")
        return

    ep_id = matched_ep["Id"]
    refresh_url = (
        f"{base_url}/Items/{ep_id}/Refresh"
        "?Recursive=false&ImageRefreshMode=FullRefresh&MetadataRefreshMode=Default"
        "&ReplaceAllImages=false&ReplaceAllMetadata=false"
    )
    with urllib.request.urlopen(urllib.request.Request(refresh_url, headers=headers, method="POST"), timeout=15):
        print(f"[Jellyfin] Refreshed single episode '{matched_ep.get('Name')}' (ID: {ep_id}).")


def print_episode_summary(rec: EpisodeRecord, remote_dir: str, match_score: float) -> None:
    print("=== Target Episode ===")
    print(f"  Remote folder : {remote_dir}")
    print(f"  Video file    : {rec.video_name}")
    ep_label = f"S{rec.season:02d}{rec.ep_code_label}" if rec.season is not None else rec.ep_code_label
    print(f"  Episode code  : {ep_label}")
    print(f"  Match score   : {match_score:.2f}")
    print(f"  Current thumb : {', '.join(rec.thumbs) if rec.thumbs else '(none)'}")
    print(f"  NFO file      : {rec.nfo_name or '(missing)'}")
    if rec.nfo_name:
        nfo_vs_file = compute_nfo_filename_score(rec)
        status = f"OK ({nfo_vs_file:.2f})" if nfo_vs_file >= 0.70 else f"MISMATCH ({nfo_vs_file:.2f} vs video filename!)"
        print(f"  NFO status    : {status}")
        print(f"  NFO show/seas : {rec.showtitle} / Season {rec.season}")
        print(f"  Title         : {rec.title}")
        print(f"  Original title: {rec.originaltitle}")
        print(f"  Overview      : {rec.plot}")
        print(f"  NFO poster    : {rec.poster or '(empty)'}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Safely inspect or fix a SINGLE episode's thumbnail and NFO metadata on a Synology NAS / Jellyfin."
    )
    parser.add_argument("--config", help="Path to TOML config file (default: ./config.toml if present).")
    parser.add_argument("--image", help="Path to a single local episode image (e.g. 'media/Paw Patrol/Season 10/20A_...webp').")
    parser.add_argument("--episode", help="Explicit episode number/selector (e.g. '36', 'E36', 'S10E36E37').")
    parser.add_argument("--show", help="Show name if not inferred from --image's parent directories.")
    parser.add_argument("--season", type=int, help="Season number if not inferred from --image's parent directories.")
    parser.add_argument("--remote-root", help="Remote NAS TVShows root (or REMOTE_ROOT / config.toml [paths].remote_root).")
    parser.add_argument("--container-root", help="Jellyfin container TVShows root used in NFO <poster> (or CONTAINER_ROOT / config.toml [paths].container_root).")
    parser.add_argument("--remote-dir", help="Optional explicit remote season directory (validated against <Show>/Season <N>).")
    parser.add_argument("--host", help="NAS IP or hostname (or NAS_HOST / config.toml [nas].host).")
    parser.add_argument("--user", help="SSH username (or NAS_USER / config.toml [nas].user).")
    parser.add_argument("--password", help="SSH password (or NAS_PASSWORD env var; prompts if unset).")
    parser.add_argument("--inspect", action="store_true", help="Read-only: display the matched episode's files and NFO details.")
    parser.add_argument("--dry-run", action="store_true", help="Validate and preview all episode changes without modifying the NAS.")
    parser.add_argument("--set-title", help="Update <title> (and <originaltitle> unless --set-original-title is set) in this episode's NFO.")
    parser.add_argument("--set-original-title", help="Update <originaltitle> independently in this episode's NFO.")
    parser.add_argument("--set-plot", help="Update <plot> (Overview) in this episode's NFO.")
    parser.add_argument("--auto-fix-nfo", action="store_true", help="Auto-resolve mismatched Title / Original title / Overview for this single episode from the season's NFO files.")
    parser.add_argument("--allow-nfo-mismatch", action="store_true", help="Proceed even if existing NFO <title> disagrees with video filename.")
    parser.add_argument("--min-score", type=float, help=f"Minimum title match score [0-1] (default: {DEFAULT_MIN_SCORE:.2f}).")
    parser.add_argument("--min-margin", type=float, help=f"Minimum score lead over 2nd-best episode when --episode is omitted (default: {DEFAULT_MIN_MARGIN:.2f}).")
    parser.add_argument("--jellyfin-url", help="Optional Jellyfin URL (e.g. http://192.0.2.10:8096) to refresh this single episode.")
    parser.add_argument("--jellyfin-user", help="Jellyfin username for single-episode API refresh.")
    parser.add_argument("--jellyfin-password", help="Jellyfin password (or JELLYFIN_PASSWORD env var; prompts if unset).")
    return parser.parse_args()


def _resolve_setting(cli_val: Any, env_name: str | None, cfg_section: dict[str, Any], cfg_key: str, default: Any = None) -> Any:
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


def main() -> int:
    global EXTRA_RELEASE_TAGS, SEGMENT_SEPARATORS

    args = parse_args()

    try:
        cfg = load_config(Path(args.config) if args.config else None)
    except (ValueError, tomllib.TOMLDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    paths_cfg = cfg.get("paths", {}) if isinstance(cfg.get("paths"), dict) else {}
    nas_cfg = cfg.get("nas", {}) if isinstance(cfg.get("nas"), dict) else {}
    jf_cfg = cfg.get("jellyfin", {}) if isinstance(cfg.get("jellyfin"), dict) else {}
    match_cfg = cfg.get("matching", {}) if isinstance(cfg.get("matching"), dict) else {}
    shows_cfg = cfg.get("shows", {}) if isinstance(cfg.get("shows"), dict) else {}

    host = _resolve_setting(args.host, "NAS_HOST", nas_cfg, "host")
    user = _resolve_setting(args.user, "NAS_USER", nas_cfg, "user")
    password = _resolve_setting(args.password, "NAS_PASSWORD", {}, "")
    remote_root = _resolve_setting(args.remote_root, "REMOTE_ROOT", paths_cfg, "remote_root")
    container_root = _resolve_setting(
        args.container_root, "CONTAINER_ROOT", paths_cfg, "container_root", DEFAULT_CONTAINER_ROOT
    )
    jellyfin_url = _resolve_setting(args.jellyfin_url, "JELLYFIN_URL", jf_cfg, "url")
    jellyfin_user = _resolve_setting(args.jellyfin_user, "JELLYFIN_USER", jf_cfg, "user")
    jellyfin_password = _resolve_setting(args.jellyfin_password, "JELLYFIN_PASSWORD", {}, "")
    min_score = float(_resolve_setting(args.min_score, None, match_cfg, "min_score", DEFAULT_MIN_SCORE))
    min_margin = float(_resolve_setting(args.min_margin, None, match_cfg, "min_margin", DEFAULT_MIN_MARGIN))

    raw_extra_tags = match_cfg.get("extra_release_tags", [])
    EXTRA_RELEASE_TAGS = tuple(str(t) for t in raw_extra_tags) if isinstance(raw_extra_tags, list) else ()

    image_path: Path | None = None
    if args.image:
        image_path = Path(args.image)
        if not image_path.is_file():
            print(f"Error: image file not found: {image_path}", file=sys.stderr)
            return 1
        if image_path.suffix.lower() not in IMAGE_EXTS:
            print(f"Error: unsupported image extension '{image_path.suffix}'.", file=sys.stderr)
            return 1

    has_meta_edit = any([args.set_title is not None, args.set_original_title is not None, args.set_plot is not None, args.auto_fix_nfo])
    if not args.inspect and image_path is None and not has_meta_edit:
        print(
            "Error: provide --image, metadata flags (--set-title / --set-original-title / --set-plot / --auto-fix-nfo), or --inspect.",
            file=sys.stderr,
        )
        return 1

    missing_required: list[str] = []
    if not host:
        missing_required.append("--host / NAS_HOST / [nas].host")
    if not user:
        missing_required.append("--user / NAS_USER / [nas].user")
    if not remote_root and not args.remote_dir:
        missing_required.append("--remote-root / REMOTE_ROOT / [paths].remote_root")
    if missing_required:
        print(
            f"Error: missing required settings: {', '.join(missing_required)}. "
            "Copy config.example.toml to config.toml or pass CLI flags.",
            file=sys.stderr,
        )
        return 1

    try:
        show, season_num, season_folder = infer_show_and_season(image_path, args.show, args.season)
        show_profile = shows_cfg.get(show, {}) if isinstance(shows_cfg.get(show), dict) else {}
        raw_seps = show_profile.get("segment_separators")
        SEGMENT_SEPARATORS = (
            tuple(str(s) for s in raw_seps)
            if isinstance(raw_seps, list) and raw_seps
            else DEFAULT_SEGMENT_SEPARATORS
        )
        remote_dir, container_dir = resolve_remote_and_container_dirs(
            remote_root or "", container_root, show, season_folder, args.remote_dir
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    ssh_password = password or getpass.getpass(f"SSH password for {user}@{host}: ")
    askpass_path = create_askpass_script(ssh_password)

    try:
        env = build_ssh_env(askpass_path)
        records = load_remote_episodes(host, user, remote_dir, env)
        if not records:
            print(f"Error: no video files found in {remote_dir}", file=sys.stderr)
            return 1

        # Infer container_dir directly from any existing local NFO <poster> in this folder if available
        for r in records:
            if r.poster and r.poster.startswith("/") and "/" in r.poster[1:]:
                container_dir = posixpath.dirname(r.poster)
                break

        rec, score = select_single_episode(records, args.episode, image_path, min_score, min_margin)
        print_episode_summary(rec, remote_dir, score)

        if args.inspect:
            return 0

        target_title = args.set_title
        target_orig_title = args.set_original_title
        target_plot = args.set_plot
        if args.auto_fix_nfo:
            nfo_vs_file = compute_nfo_filename_score(rec)
            if nfo_vs_file < 0.70:
                auto_t, auto_ot, auto_pl = resolve_auto_nfo_fix(rec, records)
                if target_title is None:
                    target_title = auto_t
                if target_orig_title is None:
                    target_orig_title = auto_ot
                if target_plot is None and auto_pl:
                    target_plot = auto_pl

        validate_episode_safety(
            rec,
            expected_show=show,
            expected_season=season_num,
            allow_nfo_mismatch=args.allow_nfo_mismatch,
            updating_metadata=(target_title is not None or target_orig_title is not None),
        )

        new_poster_path: str | None = None
        if image_path is not None:
            new_poster_path = posixpath.join(container_dir, f"{rec.stem}-thumb{image_path.suffix.lower()}")

        updated_nfo_xml = build_updated_nfo_xml(rec, new_poster_path, target_title, target_orig_title, target_plot)

        print("\n=== Planned Episode Actions ===")
        if image_path is not None:
            print(f"  Upload thumb : {image_path.name} -> {remote_dir}/{rec.stem}-thumb{image_path.suffix.lower()}")
            stale = [t for t in rec.thumbs if PurePosixPath(t).suffix.lower() != image_path.suffix.lower()]
            if stale:
                print(f"  Remove stale : {', '.join(stale)}")
        if updated_nfo_xml is not None:
            print(f"  Update NFO   : {rec.nfo_name} (in-place, preserving Synology ACLs)")
            if new_poster_path and new_poster_path != rec.poster:
                print(f"    <poster>        : {new_poster_path}")
            if target_title is not None:
                print(f"    <title>         : {target_title}")
            effective_orig = target_orig_title if target_orig_title is not None else target_title
            if effective_orig is not None:
                print(f"    <originaltitle> : {effective_orig}")
            if target_plot is not None:
                print(f"    <plot>          : {target_plot}")
        elif rec.nfo_name:
            print("  Update NFO   : (already up to date)")

        if args.dry_run:
            print("\nDry run complete: no files were modified.")
            return 0

        update_single_episode_on_nas(host, user, remote_dir, rec, image_path, updated_nfo_xml, env)
        print("\nNAS update complete for this episode.")

        if jellyfin_url and jellyfin_user:
            jf_pw = jellyfin_password or getpass.getpass(f"Jellyfin password for {jellyfin_user}: ")
            container_video_path = posixpath.join(container_dir, rec.video_name)
            refresh_single_episode_in_jellyfin(
                jellyfin_url, jellyfin_user, jf_pw, show, season_num, rec, container_video_path
            )

    except (ValueError, RuntimeError, urllib.error.URLError) as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1
    finally:
        if askpass_path.exists():
            askpass_path.unlink()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
