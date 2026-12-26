"""Episode matching, Unicode accent folding, release-tag parsing, and season planning."""

from __future__ import annotations

import difflib
import os
import posixpath
import re
import unicodedata
from pathlib import Path, PurePosixPath

from .config import DEFAULT_PREFIX_REGEX, DEFAULT_SEGMENT_SEPARATORS
from .images import IMAGE_EXTS, validate_image_file
from .models import EpisodeRecord, PlannedEpisodeAction

# Strictly unambiguous technical release tokens (avoid common English title words)
BASE_RELEASE_TAGS: tuple[str, ...] = (
    "1080p",
    "720p",
    "480p",
    "2160p",
    "4k",
    r"web-?dl",
    r"web-?rip",
    r"blu-?ray",
    "bdrip",
    "nf",
    "amzn",
    "dsnp",
    "atvp",
    "hulu",
    "hmax",
    "pmtp",
    r"ddp?5\.?1",
    r"dd5\.?1",
    "aac",
    "ac3",
    "eac3",
    "dts",
    "x264",
    "x265",
    r"h\.?264",
    r"h\.?265",
    "hevc",
    "10bit",
    "8bit",
    "repack",
    "proper",
    r"hdr10?",
    "sdr",
)

HEX_ESCAPES: dict[str, str] = {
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


def fold_accents(text: str) -> str:
    """Fold Unicode diacritics to ASCII equivalents (e.g. 'Éléphant' -> 'Elephant')."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def normalize_text(
    text: str,
    extra_tags: tuple[str, ...] = (),
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
) -> str:
    """Normalize a filename or title into lowercase ASCII alphanumeric tokens."""
    s = fold_accents(text).lower()
    for code, ch in HEX_ESCAPES.items():
        s = s.replace(code, ch)

    # Strip file extension if present
    s = re.sub(r"\.(?:webp|jpg|jpeg|png|mkv|mp4|avi|m4v|mov|ts|nfo)$", "", s)
    # Strip leading episode prefixes like 20A_, 3_ (configurable per show)
    if prefix_regex:
        s = re.sub(prefix_regex, "", s, flags=re.IGNORECASE)
    s = re.sub(r"^.*?s\d+e\d+(?:e\d+)?[\._\s-]*", "", s)
    # Strip Fandom / release tags
    s = re.sub(r"[\(_\s-]*(?:hq|title[\s_]*card)[\)\s_]*$", "", s)
    release_pat = build_release_tag_pattern(extra_tags)
    s = re.sub(rf"(?:^|[\._\s-]){release_pat}(?:[\._\s-]|$).*", "", s, flags=re.IGNORECASE)

    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def extract_raw_segments_from_stem(
    video_stem: str,
    extra_tags: tuple[str, ...] = (),
    separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS,
) -> list[str]:
    """Extract raw (human-readable) segment title(s) from a video filename stem."""
    cleaned = re.sub(r"^.*?s\d+e\d+(?:e\d+)?[\._\s-]*", "", video_stem, flags=re.IGNORECASE)
    release_pat = build_release_tag_pattern(extra_tags)
    cleaned = re.sub(
        rf"[\._\s-]*{release_pat}(?:[\._\s-]|$).*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    split_pat = build_segment_split_pattern(separators)
    return [p.replace(".", " ").strip() for p in re.split(split_pat, cleaned) if p.strip()]


def extract_segments_from_stem(
    video_stem: str,
    extra_tags: tuple[str, ...] = (),
    separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS,
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
) -> list[str]:
    """Extract normalized segment title(s) from a video filename stem."""
    raw = extract_raw_segments_from_stem(video_stem, extra_tags=extra_tags, separators=separators)
    parts = [normalize_text(p, extra_tags=extra_tags, prefix_regex=prefix_regex) for p in raw]
    return [p for p in parts if p]


def extract_first_segment_from_stem(
    video_stem: str,
    extra_tags: tuple[str, ...] = (),
    separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS,
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
) -> str:
    segs = extract_segments_from_stem(
        video_stem, extra_tags=extra_tags, separators=separators, prefix_regex=prefix_regex
    )
    return segs[0] if segs else ""


def extract_first_segment_from_title(
    nfo_title: str,
    extra_tags: tuple[str, ...] = (),
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
) -> str:
    first_part = nfo_title.split(" / ", maxsplit=1)[0]
    return normalize_text(first_part, extra_tags=extra_tags, prefix_regex=prefix_regex)


def similarity(a: str, b: str) -> float:
    """Compute token-overlap + sequence similarity in [0.0, 1.0]."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
        if len(shorter) >= 10:
            return 0.92 + 0.08 * (len(shorter) / len(longer))
    a_tokens = set(a.split())
    b_tokens = set(b.split())
    overlap = len(a_tokens & b_tokens) / max(1, min(len(a_tokens), len(b_tokens)))
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    return 0.55 * overlap + 0.45 * seq


def compute_nfo_filename_score(
    rec: EpisodeRecord,
    extra_tags: tuple[str, ...] = (),
    separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS,
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
) -> float:
    """Compare NFO `<title>` against video filename stem segment-by-segment."""
    if not rec.title:
        return 0.0
    stem_segs = extract_segments_from_stem(
        rec.stem, extra_tags=extra_tags, separators=separators, prefix_regex=prefix_regex
    )
    if not stem_segs:
        return 1.0
    title_segs = [
        normalize_text(p, extra_tags=extra_tags, prefix_regex=prefix_regex)
        for p in rec.title.split(" / ")
        if p.strip()
    ]
    if not title_segs:
        return 0.0
    if len(stem_segs) == len(title_segs):
        return min(similarity(ts, ss) for ts, ss in zip(title_segs, stem_segs))
    return min(
        similarity(title_segs[0], stem_segs[0]),
        similarity(
            normalize_text(rec.title, extra_tags=extra_tags, prefix_regex=prefix_regex),
            normalize_text(rec.stem, extra_tags=extra_tags, prefix_regex=prefix_regex),
        ),
    )


def parse_season_folder_name(folder_name: str) -> int | None:
    """Parse season number from folder names like 'Season 10', 'Season_01', or 'Specials'."""
    name = folder_name.strip()
    if re.fullmatch(r"specials?", name, flags=re.IGNORECASE):
        return 0
    m = re.fullmatch(r"season[\s_]*(\d+)", name, flags=re.IGNORECASE)
    if m:
        return int(m.group(1))
    return None


def infer_show_and_season(
    image_path: Path | None,
    explicit_show: str | None,
    explicit_season: int | None,
    local_dir: Path | None = None,
) -> tuple[str, int, str]:
    """Infer `<Show>` and `<Season N>`/`Specials` from image path, local dir, or CLI flags."""
    inferred_show: str | None = None
    inferred_season_num: int | None = None
    inferred_season_folder: str | None = None

    season_dir: Path | None = None
    if image_path is not None:
        season_dir = image_path.resolve().parent
    elif local_dir is not None:
        season_dir = local_dir.resolve()

    if season_dir is not None:
        parsed_season = parse_season_folder_name(season_dir.name)
        if parsed_season is not None:
            inferred_season_num = parsed_season
            inferred_season_folder = season_dir.name
            inferred_show = season_dir.parent.name

    show = explicit_show or inferred_show
    season_num = explicit_season if explicit_season is not None else inferred_season_num

    if not show or season_num is None:
        raise ValueError(
            "Could not infer <Show> and <Season N> from path. "
            "Place images inside '<Show>/Season <N>/' (or 'Specials/') or pass --show and --season explicitly."
        )

    if inferred_show and explicit_show and normalize_text(inferred_show) != normalize_text(explicit_show):
        raise ValueError(f"Local folder show '{inferred_show}' disagrees with --show '{explicit_show}'.")
    if inferred_season_num is not None and explicit_season is not None and inferred_season_num != explicit_season:
        raise ValueError(f"Local folder season '{inferred_season_num}' disagrees with --season '{explicit_season}'.")

    if inferred_season_num == season_num and inferred_season_folder:
        season_folder = inferred_season_folder
    elif season_num == 0:
        season_folder = "Specials"
    else:
        season_folder = f"Season {season_num}"

    return show, season_num, season_folder


def resolve_remote_and_container_dirs(
    remote_root: str,
    container_root: str,
    show: str,
    season_folder: str,
    explicit_remote_dir: str | None,
    *,
    is_local: bool = False,
) -> tuple[str, str]:
    """Map `<Show>/<SeasonFolder>` to target storage path and Jellyfin container POSIX path."""
    if is_local:
        if explicit_remote_dir:
            target = Path(explicit_remote_dir).expanduser().resolve()
            if (
                normalize_text(target.name) != normalize_text(season_folder)
                or normalize_text(target.parent.name) != normalize_text(show)
            ):
                raise ValueError(
                    f"Safety check failed: --remote-dir '{target}' does not end with '{show}{os.sep}{season_folder}'."
                )
            remote_dir = str(target)
        else:
            remote_dir = str(Path(remote_root).expanduser() / show / season_folder)
    else:
        if explicit_remote_dir:
            remote_dir = posixpath.normpath(explicit_remote_dir)
            r_path = PurePosixPath(remote_dir)
            if (
                normalize_text(r_path.name) != normalize_text(season_folder)
                or normalize_text(r_path.parent.name) != normalize_text(show)
            ):
                raise ValueError(
                    f"Safety check failed: --remote-dir '{remote_dir}' does not end with '{show}/{season_folder}'."
                )
        else:
            remote_dir = posixpath.join(remote_root.rstrip("/"), show, season_folder)

    container_dir = posixpath.join(container_root.rstrip("/"), show, season_folder)
    return remote_dir, container_dir


def matches_episode_selector(rec: EpisodeRecord, selector: str) -> bool:
    """Check whether `rec` matches an explicit `--episode` selector (e.g. '36', 'E36', 'S10E36E37')."""
    sel = selector.strip().lower()
    if sel.isdigit():
        num = int(sel)
        if rec.episode == num or rec.episode_end == num:
            return True
        return bool(re.search(rf"s\d+e0*{num}(?:e|\b|\.)", rec.video_name, flags=re.IGNORECASE))

    m = re.fullmatch(r"e0*(\d+)", sel)
    if m:
        num = int(m.group(1))
        if rec.episode == num or rec.episode_end == num:
            return True
        return bool(re.search(rf"s\d+e0*{num}(?:e|\b|\.)", rec.video_name, flags=re.IGNORECASE))

    return sel in rec.video_name.lower()


def episode_title_score(
    norm_img: str,
    rec: EpisodeRecord,
    extra_tags: tuple[str, ...] = (),
    separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS,
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
) -> float:
    """Score `norm_img` against `rec`, preferring the video filename stem over potentially scrambled NFO titles."""
    seg_stem = extract_first_segment_from_stem(
        rec.stem, extra_tags=extra_tags, separators=separators, prefix_regex=prefix_regex
    )
    if seg_stem:
        return max(
            similarity(norm_img, seg_stem),
            similarity(norm_img, normalize_text(rec.stem, extra_tags=extra_tags, prefix_regex=prefix_regex)),
        )
    return max(
        similarity(norm_img, extract_first_segment_from_title(rec.title, extra_tags=extra_tags, prefix_regex=prefix_regex)),
        similarity(norm_img, normalize_text(rec.title, extra_tags=extra_tags, prefix_regex=prefix_regex)),
    )


def select_single_episode(
    records: list[EpisodeRecord],
    episode_selector: str | None,
    image_path: Path | None,
    min_score: float,
    min_margin: float,
    *,
    extra_tags: tuple[str, ...] = (),
    separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS,
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
) -> tuple[EpisodeRecord, float]:
    """Select and validate a single target episode without ambiguity."""
    if episode_selector:
        candidates = [r for r in records if matches_episode_selector(r, episode_selector)]
        if not candidates:
            raise ValueError(f"No episode matched --episode '{episode_selector}'.")
        if len(candidates) > 1:
            names = ", ".join(r.video_name for r in candidates)
            raise ValueError(f"Ambiguous --episode '{episode_selector}' matched {len(candidates)} files: {names}")
        target = candidates[0]
        score = 1.0
        if image_path is not None:
            norm_img = normalize_text(image_path.name, extra_tags=extra_tags, prefix_regex=prefix_regex)
            score = episode_title_score(
                norm_img, target, extra_tags=extra_tags, separators=separators, prefix_regex=prefix_regex
            )
            if score < min_score:
                raise ValueError(
                    f"Safety block: --episode '{episode_selector}' selected '{target.video_name}', "
                    f"but image '{image_path.name}' only scored {score:.2f} (< --min-score {min_score:.2f})."
                )
        return target, score

    if image_path is None:
        raise ValueError("Provide --episode (for --inspect / metadata edit) or --image (to match an episode image).")

    norm_img = normalize_text(image_path.name, extra_tags=extra_tags, prefix_regex=prefix_regex)
    scored: list[tuple[float, EpisodeRecord]] = [
        (
            episode_title_score(
                norm_img, r, extra_tags=extra_tags, separators=separators, prefix_regex=prefix_regex
            ),
            r,
        )
        for r in records
    ]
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
    *,
    extra_tags: tuple[str, ...] = (),
    separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS,
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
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
        nfo_vs_file = compute_nfo_filename_score(
            rec, extra_tags=extra_tags, separators=separators, prefix_regex=prefix_regex
        )
        if nfo_vs_file < 0.70 and not allow_nfo_mismatch:
            raise ValueError(
                f"NFO metadata mismatch on '{rec.video_name}'!\n"
                f"  NFO <title>: {rec.title}\n"
                f"  Video stem : {rec.stem}\n"
                f"Fix the episode's NFO metadata using --set-title / --set-plot / --auto-fix-nfo "
                f"(or pass --allow-nfo-mismatch)."
            )


def plan_season_images(
    local_dir: Path,
    records: list[EpisodeRecord],
    min_score: float,
    min_margin: float,
    min_width: int,
    min_height: int,
    *,
    extra_tags: tuple[str, ...] = (),
    separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS,
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
) -> tuple[list[PlannedEpisodeAction], list[EpisodeRecord]]:
    """Validate and match all local images in `local_dir` against `records` in one pass.

    Returns `(actions, missing_episodes)`.
    """
    if not local_dir.is_dir():
        raise ValueError(f"Local season directory not found: {local_dir}")

    image_files = sorted(
        p for p in local_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    )

    actions: list[PlannedEpisodeAction] = []
    matched_video_names: set[str] = set()

    for img in image_files:
        try:
            img_info = validate_image_file(img, min_width=min_width, min_height=min_height)
        except ValueError as exc:
            actions.append(PlannedEpisodeAction(image_path=str(img), status="invalid", reason=str(exc)))
            continue

        norm_img = normalize_text(img.name, extra_tags=extra_tags, prefix_regex=prefix_regex)
        scored = [
            (
                episode_title_score(
                    norm_img, r, extra_tags=extra_tags, separators=separators, prefix_regex=prefix_regex
                ),
                r,
            )
            for r in records
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        if not scored:
            actions.append(
                PlannedEpisodeAction(
                    image_path=str(img),
                    status="unmatched",
                    reason="No episodes found in target season folder.",
                    image_info=img_info,
                )
            )
            continue

        best_score, best_rec = scored[0]
        runner_up_score, runner_up = scored[1] if len(scored) > 1 else (0.0, None)
        nfo_score = (
            compute_nfo_filename_score(
                best_rec, extra_tags=extra_tags, separators=separators, prefix_regex=prefix_regex
            )
            if best_rec.title
            else None
        )

        if best_score < min_score:
            actions.append(
                PlannedEpisodeAction(
                    image_path=str(img),
                    status="unmatched",
                    reason=f"Best score {best_score:.2f} < min-score {min_score:.2f}",
                    episode=best_rec,
                    score=best_score,
                    runner_up=runner_up,
                    runner_up_score=runner_up_score,
                    nfo_score=nfo_score,
                    image_info=img_info,
                )
            )
        elif (best_score - runner_up_score) < min_margin:
            actions.append(
                PlannedEpisodeAction(
                    image_path=str(img),
                    status="ambiguous",
                    reason=f"Margin {best_score - runner_up_score:.2f} < min-margin {min_margin:.2f}",
                    episode=best_rec,
                    score=best_score,
                    runner_up=runner_up,
                    runner_up_score=runner_up_score,
                    nfo_score=nfo_score,
                    image_info=img_info,
                )
            )
        else:
            matched_video_names.add(best_rec.video_name)
            actions.append(
                PlannedEpisodeAction(
                    image_path=str(img),
                    status="matched",
                    episode=best_rec,
                    score=best_score,
                    runner_up=runner_up,
                    runner_up_score=runner_up_score,
                    nfo_score=nfo_score,
                    image_info=img_info,
                )
            )

    missing_episodes = [r for r in records if r.video_name not in matched_video_names]
    return actions, missing_episodes
