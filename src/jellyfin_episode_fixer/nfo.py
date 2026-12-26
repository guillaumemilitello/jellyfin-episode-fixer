"""NFO XML parsing (comment & BOM preserving), backups, snapshots, and auto-fix resolution."""

from __future__ import annotations

import datetime as dt
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from .config import DEFAULT_PREFIX_REGEX, DEFAULT_SEGMENT_SEPARATORS
from .matching import extract_raw_segments_from_stem, normalize_text, similarity
from .models import EpisodeRecord


def parse_nfo_xml(nfo_xml: str) -> ET.Element:
    """Parse NFO XML while preserving XML comments."""
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    return ET.fromstring(nfo_xml.lstrip("\ufeff"), parser=parser)


def populate_episode_from_nfo(rec: EpisodeRecord, nfo_xml: str) -> None:
    """Populate `rec` fields from raw NFO XML text, recording BOM presence."""
    rec.nfo_has_bom = nfo_xml.startswith("\ufeff")
    rec.nfo_xml = nfo_xml
    try:
        root = parse_nfo_xml(nfo_xml)
    except ET.ParseError as exc:
        print(f"Warning: could not parse {rec.nfo_name}: {exc}", file=sys.stderr)
        return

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


def encode_nfo_bytes(nfo_xml: str, has_bom: bool) -> bytes:
    """Encode updated NFO XML preserving original UTF-8 BOM presence."""
    encoding = "utf-8-sig" if has_bom else "utf-8"
    return nfo_xml.lstrip("\ufeff").encode(encoding)


def build_updated_nfo_xml(
    rec: EpisodeRecord,
    new_poster_container_path: str | None,
    set_title: str | None,
    set_original_title: str | None,
    set_plot: str | None,
) -> str | None:
    """Return updated NFO XML string (preserving comments & other tags), or None if unchanged."""
    if not rec.nfo_xml:
        return None

    root = parse_nfo_xml(rec.nfo_xml)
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


def save_nfo_backup(backup_root: Path, show: str, season_folder: str, rec: EpisodeRecord) -> Path | None:
    """Save a timestamped local backup copy of `rec.nfo_xml` before overwriting."""
    if not rec.nfo_xml or not rec.nfo_name:
        return None
    target_dir = backup_root / show / season_folder
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup_path = target_dir / f"{rec.stem}.{stamp}.nfo"
    backup_path.write_bytes(encode_nfo_bytes(rec.nfo_xml, rec.nfo_has_bom))
    return backup_path


def save_nfo_snapshot(snapshot_path: Path, show: str, season_num: int, records: list[EpisodeRecord]) -> Path:
    """Save a JSON snapshot of a season's NFO metadata pool for snapshot-safe batch auto-fixes."""
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "show": show,
        "season": season_num,
        "captured_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "episodes": [r.to_snapshot_dict() for r in records],
    }
    snapshot_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return snapshot_path


def load_nfo_snapshot(snapshot_path: Path) -> list[EpisodeRecord]:
    """Load EpisodeRecord segment pool entries from a saved JSON snapshot file."""
    if not snapshot_path.is_file():
        raise ValueError(f"NFO snapshot file not found: {snapshot_path}")
    payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("episodes"), list):
        raise ValueError(f"Invalid NFO snapshot format: {snapshot_path}")
    return [EpisodeRecord.from_snapshot_dict(item) for item in payload["episodes"] if isinstance(item, dict)]


def resolve_auto_nfo_fix(
    rec: EpisodeRecord,
    pool_records: list[EpisodeRecord],
    *,
    extra_tags: tuple[str, ...] = (),
    separators: tuple[str, ...] = DEFAULT_SEGMENT_SEPARATORS,
    prefix_regex: str = DEFAULT_PREFIX_REGEX,
) -> tuple[str, str, str]:
    """Reconstruct `(title, originaltitle, plot)` for `rec` from `pool_records`."""
    pool: dict[str, tuple[str, str, str]] = {}
    for r in pool_records:
        if not r.title:
            continue
        t_parts = [p.strip() for p in r.title.split(" / ") if p.strip()]
        ot_parts = [p.strip() for p in (r.originaltitle or r.title).split(" / ") if p.strip()]
        p_parts = [p.strip() for p in r.plot.split(" / ") if p.strip()]
        if len(ot_parts) != len(t_parts):
            ot_parts = t_parts
        if len(t_parts) == len(p_parts):
            for t, ot, pl in zip(t_parts, ot_parts, p_parts):
                key = normalize_text(t, extra_tags=extra_tags, prefix_regex=prefix_regex)
                if key:
                    pool.setdefault(key, (t, ot, pl))
        elif len(t_parts) == 1:
            key = normalize_text(t_parts[0], extra_tags=extra_tags, prefix_regex=prefix_regex)
            if key:
                pool.setdefault(key, (t_parts[0], ot_parts[0], r.plot))

    raw_segs = extract_raw_segments_from_stem(rec.stem, extra_tags=extra_tags, separators=separators)
    if not raw_segs:
        raise ValueError(f"Could not extract segment title(s) from video stem '{rec.stem}'.")

    titles: list[str] = []
    orig_titles: list[str] = []
    plots: list[str] = []
    for seg in raw_segs:
        norm_seg = normalize_text(seg, extra_tags=extra_tags, prefix_regex=prefix_regex)
        best_key = max(pool.keys(), key=lambda k: similarity(norm_seg, k), default=None)
        best_sim = similarity(norm_seg, best_key) if best_key else 0.0
        if best_key is None or best_sim < 0.80:
            raise ValueError(
                f"Cannot auto-fix NFO: segment '{seg}' was not confidently found in the season NFO pool "
                f"(best score {best_sim:.2f}). Use --set-title / --set-original-title / --set-plot explicitly."
            )
        t, ot, pl = pool[best_key]
        titles.append(t)
        orig_titles.append(ot)
        if pl:
            plots.append(pl)

    return " / ".join(titles), " / ".join(orig_titles), " / ".join(plots)
