"""Command-line interface for jellyfin-episode-fixer."""

from __future__ import annotations

import argparse
import copy
import posixpath
import sys
import tomllib
import urllib.error
from pathlib import Path, PurePosixPath

from . import __version__
from .config import (
    DEFAULT_MIN_IMAGE_HEIGHT,
    DEFAULT_MIN_IMAGE_WIDTH,
    DEFAULT_MIN_MARGIN,
    DEFAULT_MIN_SCORE,
    VALID_AUTH_MODES,
    VALID_TRANSPORTS,
    AppConfig,
    ShowProfile,
    load_toml_config,
    resolve_app_config,
)
from .images import validate_image_file
from .jellyfin_api import JellyfinClient
from .matching import (
    compute_nfo_filename_score,
    infer_show_and_season,
    plan_season_images,
    resolve_remote_and_container_dirs,
    select_single_episode,
    validate_episode_safety,
)
from .models import EpisodeRecord, PlannedEpisodeAction
from .nfo import (
    build_updated_nfo_xml,
    encode_nfo_bytes,
    load_nfo_snapshot,
    resolve_auto_nfo_fix,
    save_nfo_backup,
    save_nfo_snapshot,
)
from .transport import StorageBackend, create_storage_backend

SUBCOMMANDS = ("plan", "audit", "apply")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jellyfin-episode-fixer",
        description=(
            "Safely inspect, audit, or fix episode thumbnails and NFO metadata on Jellyfin.\n"
            "Modes: default (single episode), `plan`/`audit` (read-only season table), "
            "`apply` (single-pass season load, per-episode gated updates)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", help="Path to TOML config file (default: ./config.toml if present).")
    parser.add_argument("--image", help="Path to a single local episode image (single-episode mode).")
    parser.add_argument("--local-dir", help="Local season folder for `plan`/`audit`/`apply` (default: <local_media_root>/<Show>/Season <N>).")
    parser.add_argument("--local-media-root", help="Local media root (or LOCAL_MEDIA_ROOT / [paths].local_media_root).")
    parser.add_argument("--episode", help="Explicit episode selector (e.g. '36', 'E36', 'S10E36E37').")
    parser.add_argument("--show", help="Show name if not inferred from --image / --local-dir.")
    parser.add_argument("--season", type=int, help="Season number (0 for Specials) if not inferred from path.")
    parser.add_argument("--remote-root", help="Target TVShows root (or REMOTE_ROOT / [paths].remote_root).")
    parser.add_argument("--container-root", help="Jellyfin container TVShows root (or CONTAINER_ROOT / [paths].container_root).")
    parser.add_argument("--remote-dir", help="Optional explicit season directory (validated against <Show>/<SeasonFolder>).")
    parser.add_argument("--backup-dir", help="Local directory for timestamped NFO backups (default: backups).")
    parser.add_argument("--no-backup", action="store_true", help="Skip saving local backup copies before overwriting NFO files.")
    parser.add_argument("--transport", choices=VALID_TRANSPORTS, help="Storage backend: scp-legacy (Synology), scp, or local.")
    parser.add_argument("--host", help="NAS IP or hostname (or NAS_HOST / [nas].host).")
    parser.add_argument("--user", help="SSH username (or NAS_USER / [nas].user).")
    parser.add_argument("--ssh-key", help="Path to SSH private key (or NAS_SSH_KEY / [nas].ssh_key).")
    parser.add_argument("--auth-mode", choices=VALID_AUTH_MODES, help="SSH auth mode: auto, key, or password.")
    parser.add_argument("--password", help="SSH password (or NAS_PASSWORD env var; prompts if unset in password/auto mode).")
    parser.add_argument("--inspect", action="store_true", help="Read-only: display the matched episode's files and NFO details.")
    parser.add_argument("--dry-run", action="store_true", help="Validate and preview planned changes without modifying files.")
    parser.add_argument("--yes", action="store_true", help="In `apply` mode, apply each safe matched episode without prompting.")
    parser.add_argument("--set-title", help="Update <title> (and <originaltitle> unless --set-original-title is set).")
    parser.add_argument("--set-original-title", help="Update <originaltitle> independently.")
    parser.add_argument("--set-plot", help="Update <plot> (Overview) in the NFO.")
    parser.add_argument("--auto-fix-nfo", action="store_true", help="Reconstruct mismatched Title / Original title / Overview from the season NFO pool or snapshot.")
    parser.add_argument("--save-nfo-snapshot", help="Write the loaded season NFO metadata pool to a JSON snapshot file.")
    parser.add_argument("--nfo-snapshot", help="Read the NFO segment pool for --auto-fix-nfo from a saved JSON snapshot file.")
    parser.add_argument("--allow-nfo-mismatch", action="store_true", help="Proceed even if existing NFO <title> disagrees with video filename.")
    parser.add_argument("--min-score", type=float, help=f"Minimum title match score [0-1] (default: {DEFAULT_MIN_SCORE:.2f}).")
    parser.add_argument("--min-margin", type=float, help=f"Minimum score lead over 2nd-best episode (default: {DEFAULT_MIN_MARGIN:.2f}).")
    parser.add_argument("--min-width", type=int, help=f"Minimum image width in pixels; 0 disables (default: {DEFAULT_MIN_IMAGE_WIDTH}).")
    parser.add_argument("--min-height", type=int, help=f"Minimum image height in pixels; 0 disables (default: {DEFAULT_MIN_IMAGE_HEIGHT}).")
    parser.add_argument("--jellyfin-url", help="Optional Jellyfin base URL (e.g. http://192.0.2.10:8096).")
    parser.add_argument("--jellyfin-user", help="Jellyfin username (used if JELLYFIN_API_KEY is not set).")
    parser.add_argument("--jellyfin-password", help="Jellyfin password (or JELLYFIN_PASSWORD env var).")
    parser.add_argument("--jellyfin-api-key", help="Jellyfin API key (prefer JELLYFIN_API_KEY env var).")
    return parser


def _detect_container_dir(records: list[EpisodeRecord], fallback: str) -> str:
    for r in records:
        if r.poster and r.poster.startswith("/") and "/" in r.poster[1:]:
            return posixpath.dirname(r.poster)
    return fallback


def _build_jellyfin_client(cfg: AppConfig) -> JellyfinClient | None:
    if not cfg.jellyfin_url:
        return None
    if not cfg.jellyfin_api_key and not cfg.jellyfin_user:
        return None
    return JellyfinClient(
        cfg.jellyfin_url,
        api_key=cfg.jellyfin_api_key,
        username=cfg.jellyfin_user,
        password=cfg.jellyfin_password,
    )


def _print_episode_summary(
    rec: EpisodeRecord,
    target_dir: str,
    match_score: float,
    extra_tags: tuple[str, ...],
    profile: ShowProfile,
) -> None:
    print("=== Target Episode ===")
    print(f"  Target folder : {target_dir}")
    print(f"  Video file    : {rec.video_name}")
    ep_label = f"S{rec.season:02d}{rec.ep_code_label}" if rec.season is not None else rec.ep_code_label
    print(f"  Episode code  : {ep_label}")
    print(f"  Match score   : {match_score:.2f}")
    print(f"  Current thumb : {', '.join(rec.thumbs) if rec.thumbs else '(none)'}")
    print(f"  NFO file      : {rec.nfo_name or '(missing)'}")
    if rec.nfo_name:
        nfo_vs_file = compute_nfo_filename_score(
            rec,
            extra_tags=extra_tags,
            separators=profile.segment_separators,
            prefix_regex=profile.filename_prefix_regex,
        )
        status = f"OK ({nfo_vs_file:.2f})" if nfo_vs_file >= 0.70 else f"MISMATCH ({nfo_vs_file:.2f} vs video filename!)"
        bom_note = "UTF-8 BOM" if rec.nfo_has_bom else "UTF-8"
        print(f"  NFO status    : {status} [{bom_note}]")
        print(f"  NFO show/seas : {rec.showtitle} / Season {rec.season}")
        print(f"  Title         : {rec.title}")
        print(f"  Original title: {rec.originaltitle}")
        print(f"  Overview      : {rec.plot}")
        print(f"  NFO poster    : {rec.poster or '(empty)'}")


def _print_plan_table(
    show: str,
    season_folder: str,
    target_dir: str,
    local_dir: Path,
    actions: list[PlannedEpisodeAction],
    missing_episodes: list[EpisodeRecord],
) -> None:
    counts = {"matched": 0, "ambiguous": 0, "unmatched": 0, "invalid": 0}
    for act in actions:
        counts[act.status] = counts.get(act.status, 0) + 1

    print(f"=== Season Plan: {show} / {season_folder} ===")
    print(f"  Local folder  : {local_dir}")
    print(f"  Target folder : {target_dir}")
    print(
        f"  Summary       : {counts['matched']} matched, {counts['ambiguous']} ambiguous, "
        f"{counts['unmatched']} unmatched, {counts['invalid']} invalid, "
        f"{len(missing_episodes)} missing thumbnails\n"
    )

    if actions:
        print(f"{'STATUS':<10} {'SCORE':<6} {'EP':<9} {'NFO':<9} {'IMG':<14} {'IMAGE FILE'}")
        print("-" * 96)
        for act in actions:
            img_name = Path(act.image_path).name
            ep_label = act.episode.ep_code_label if act.episode else "-"
            score_label = f"{act.score:.2f}" if act.episode else "-"
            if act.nfo_score is None:
                nfo_label = "-"
            elif act.nfo_score >= 0.70:
                nfo_label = "OK"
            else:
                nfo_label = "MISMATCH"
            if act.image_info and act.image_info.width and act.image_info.height:
                dim_label = f"{act.image_info.fmt} {act.image_info.width}x{act.image_info.height}"
            elif act.image_info:
                dim_label = act.image_info.fmt
            else:
                dim_label = "invalid"
            print(f"{act.status.upper():<10} {score_label:<6} {ep_label:<9} {nfo_label:<9} {dim_label:<14} {img_name}")
            if act.reason:
                print(f"           -> {act.reason}")
            if act.status == "ambiguous" and act.episode and act.runner_up:
                print(f"           -> 1) {act.score:.2f} {act.episode.video_name}")
                print(f"           -> 2) {act.runner_up_score:.2f} {act.runner_up.video_name}")
            if act.image_info and act.image_info.warnings:
                for w in act.image_info.warnings:
                    print(f"           -> Warning: {w}")

    if missing_episodes:
        print("\n=== Episodes Without Matched Local Image ===")
        for rec in missing_episodes:
            thumb_note = f"thumb={','.join(rec.thumbs)}" if rec.thumbs else "no thumb"
            print(f"  - {rec.ep_code_label:<9} {rec.video_name} ({thumb_note})")


def _execute_episode_update(
    *,
    backend: StorageBackend,
    cfg: AppConfig,
    show: str,
    season_num: int,
    season_folder: str,
    target_dir: str,
    container_dir: str,
    rec: EpisodeRecord,
    image_path: Path | None,
    pool_records: list[EpisodeRecord],
    extra_tags: tuple[str, ...],
    profile: ShowProfile,
    set_title: str | None,
    set_original_title: str | None,
    set_plot: str | None,
    auto_fix_nfo: bool,
    allow_nfo_mismatch: bool,
    dry_run: bool,
    no_backup: bool,
    jf_client: JellyfinClient | None,
) -> bool:
    """Validate and apply updates for ONE episode. Returns True if applied (or would apply in dry-run)."""
    target_title = set_title
    target_orig_title = set_original_title
    target_plot = set_plot

    if auto_fix_nfo:
        nfo_vs_file = compute_nfo_filename_score(
            rec,
            extra_tags=extra_tags,
            separators=profile.segment_separators,
            prefix_regex=profile.filename_prefix_regex,
        )
        if nfo_vs_file < 0.70:
            auto_t, auto_ot, auto_pl = resolve_auto_nfo_fix(
                rec,
                pool_records,
                extra_tags=extra_tags,
                separators=profile.segment_separators,
                prefix_regex=profile.filename_prefix_regex,
            )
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
        allow_nfo_mismatch=allow_nfo_mismatch,
        updating_metadata=(target_title is not None or target_orig_title is not None),
        extra_tags=extra_tags,
        separators=profile.segment_separators,
        prefix_regex=profile.filename_prefix_regex,
    )

    new_poster_path: str | None = None
    if image_path is not None:
        new_poster_path = posixpath.join(container_dir, f"{rec.stem}-thumb{image_path.suffix.lower()}")

    updated_nfo_xml = build_updated_nfo_xml(rec, new_poster_path, target_title, target_orig_title, target_plot)

    print("\n=== Planned Episode Actions ===")
    if image_path is not None:
        thumb_name = f"{rec.stem}-thumb{image_path.suffix.lower()}"
        dest_display = str(Path(target_dir) / thumb_name) if cfg.transport == "local" else posixpath.join(target_dir, thumb_name)
        action_word = "Overwrite in-place" if (cfg.preserve_thumb_acl and thumb_name in rec.thumbs) else "Upload thumb"
        print(f"  {action_word:<16}: {image_path.name} -> {dest_display}")
        stale = [t for t in rec.thumbs if PurePosixPath(t).suffix.lower() != image_path.suffix.lower()]
        if stale:
            print(f"  Remove stale    : {', '.join(stale)}")
    if updated_nfo_xml is not None:
        bom_note = "UTF-8 BOM" if rec.nfo_has_bom else "UTF-8"
        print(f"  Update NFO      : {rec.nfo_name} (in-place, {bom_note}, preserving ACLs)")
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
        print("  Update NFO      : (already up to date)")

    if dry_run:
        print("Dry run: no files were modified for this episode.")
        return True

    nfo_bytes = encode_nfo_bytes(updated_nfo_xml, rec.nfo_has_bom) if updated_nfo_xml is not None else None
    if nfo_bytes is not None and not no_backup:
        backup_path = save_nfo_backup(Path(cfg.backup_dir), show, season_folder, rec)
        if backup_path is not None:
            print(f"  Backup saved    : {backup_path}")

    backend.update_episode(target_dir, rec, image_path, nfo_bytes)
    print("Update complete for this episode.")

    if jf_client is not None:
        container_video_path = posixpath.join(container_dir, rec.video_name)
        jf_client.refresh_single_episode(show, season_num, rec, container_video_path)
    return True


def _resolve_local_season_dir(args: argparse.Namespace, cfg: AppConfig, show: str | None, season_folder: str | None) -> Path:
    if args.local_dir:
        return Path(args.local_dir)
    if show and season_folder:
        return Path(cfg.local_media_root) / show / season_folder
    raise ValueError("Provide --local-dir or --show and --season.")


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    mode = "single"
    if raw_argv and raw_argv[0] in SUBCOMMANDS:
        mode = raw_argv[0]
        raw_argv = raw_argv[1:]

    args = build_parser().parse_args(raw_argv)

    try:
        raw_cfg = load_toml_config(Path(args.config) if args.config else None)
        cfg = resolve_app_config(args, raw_cfg)
    except (ValueError, tomllib.TOMLDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not cfg.remote_root and not args.remote_dir:
        print(
            "Error: missing required setting: --remote-root / REMOTE_ROOT / [paths].remote_root. "
            "Copy config.example.toml to config.toml or pass CLI flags.",
            file=sys.stderr,
        )
        return 1

    image_path: Path | None = None
    local_dir_arg: Path | None = Path(args.local_dir) if args.local_dir else None

    if mode == "single":
        if args.image:
            image_path = Path(args.image)
            try:
                img_info = validate_image_file(
                    image_path,
                    min_width=cfg.min_image_width,
                    min_height=cfg.min_image_height,
                )
                for w in img_info.warnings:
                    print(f"Warning: {w}", file=sys.stderr)
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1

        has_meta_edit = any(
            [
                args.set_title is not None,
                args.set_original_title is not None,
                args.set_plot is not None,
                args.auto_fix_nfo,
            ]
        )
        if not args.inspect and not args.save_nfo_snapshot and image_path is None and not has_meta_edit:
            print(
                "Error: provide --image, metadata flags (--set-title / --set-original-title / --set-plot / --auto-fix-nfo), "
                "--inspect, --save-nfo-snapshot, or use a subcommand (`plan`, `audit`, `apply`).",
                file=sys.stderr,
            )
            return 1

    try:
        show, season_num, season_folder = infer_show_and_season(
            image_path, args.show, args.season, local_dir=local_dir_arg
        )
        profile = cfg.profile_for_show(show)
        extra_tags = cfg.release_tags_for_show(show)
        target_dir, container_dir = resolve_remote_and_container_dirs(
            cfg.remote_root or "",
            cfg.container_root,
            show,
            season_folder,
            args.remote_dir,
            is_local=(cfg.transport == "local"),
        )
        backend = create_storage_backend(cfg)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    try:
        records = backend.load_episodes(target_dir)
        if not records:
            print(f"Error: no video files found in {target_dir}", file=sys.stderr)
            return 1

        container_dir = _detect_container_dir(records, container_dir)

        if args.save_nfo_snapshot:
            snap_path = save_nfo_snapshot(Path(args.save_nfo_snapshot), show, season_num, records)
            print(f"Saved NFO snapshot to {snap_path}")

        if args.nfo_snapshot:
            pool_records = load_nfo_snapshot(Path(args.nfo_snapshot))
        else:
            # Snapshot pre-edit metadata once so batch fixes never overwrite displaced segments mid-run
            pool_records = copy.deepcopy(records)

        if mode in ("plan", "audit"):
            local_dir = _resolve_local_season_dir(args, cfg, show, season_folder)
            actions, missing = plan_season_images(
                local_dir,
                records,
                cfg.min_score,
                cfg.min_margin,
                cfg.min_image_width,
                cfg.min_image_height,
                extra_tags=extra_tags,
                separators=profile.segment_separators,
                prefix_regex=profile.filename_prefix_regex,
            )
            _print_plan_table(show, season_folder, target_dir, local_dir, actions, missing)
            return 0

        jf_client = _build_jellyfin_client(cfg) if not args.dry_run else None

        if mode == "apply":
            local_dir = _resolve_local_season_dir(args, cfg, show, season_folder)
            actions, missing = plan_season_images(
                local_dir,
                records,
                cfg.min_score,
                cfg.min_margin,
                cfg.min_image_width,
                cfg.min_image_height,
                extra_tags=extra_tags,
                separators=profile.segment_separators,
                prefix_regex=profile.filename_prefix_regex,
            )
            _print_plan_table(show, season_folder, target_dir, local_dir, actions, missing)
            matched = [a for a in actions if a.status == "matched" and a.episode is not None]
            if not matched:
                print("\nNo safe matched images to apply.")
                return 0

            apply_all = bool(args.yes or args.dry_run)
            failures = 0
            for act in matched:
                assert act.episode is not None
                rec = act.episode
                img = Path(act.image_path)
                print(f"\n--- [{rec.ep_code_label}] {img.name} -> {rec.video_name} (score {act.score:.2f}) ---")
                if not apply_all:
                    reply = input("Apply this episode? [y]es / [n]o / [a]ll / [q]uit: ").strip().lower()
                    if reply == "q":
                        print("Stopped by user.")
                        break
                    if reply == "a":
                        apply_all = True
                    elif reply != "y":
                        print("Skipped.")
                        continue
                try:
                    _execute_episode_update(
                        backend=backend,
                        cfg=cfg,
                        show=show,
                        season_num=season_num,
                        season_folder=season_folder,
                        target_dir=target_dir,
                        container_dir=container_dir,
                        rec=rec,
                        image_path=img,
                        pool_records=pool_records,
                        extra_tags=extra_tags,
                        profile=profile,
                        set_title=None,
                        set_original_title=None,
                        set_plot=None,
                        auto_fix_nfo=args.auto_fix_nfo,
                        allow_nfo_mismatch=args.allow_nfo_mismatch,
                        dry_run=args.dry_run,
                        no_backup=args.no_backup,
                        jf_client=jf_client,
                    )
                except (ValueError, RuntimeError, urllib.error.URLError) as exc:
                    failures += 1
                    print(f"Skipped due to error: {exc}", file=sys.stderr)
            return 1 if failures else 0

        # Single-episode mode (default, backward compatible)
        if args.save_nfo_snapshot and not args.inspect and image_path is None and not (
            args.set_title is not None or args.set_original_title is not None or args.set_plot is not None or args.auto_fix_nfo
        ):
            return 0

        rec, score = select_single_episode(
            records,
            args.episode,
            image_path,
            cfg.min_score,
            cfg.min_margin,
            extra_tags=extra_tags,
            separators=profile.segment_separators,
            prefix_regex=profile.filename_prefix_regex,
        )
        _print_episode_summary(rec, target_dir, score, extra_tags, profile)

        if args.inspect:
            return 0

        _execute_episode_update(
            backend=backend,
            cfg=cfg,
            show=show,
            season_num=season_num,
            season_folder=season_folder,
            target_dir=target_dir,
            container_dir=container_dir,
            rec=rec,
            image_path=image_path,
            pool_records=pool_records,
            extra_tags=extra_tags,
            profile=profile,
            set_title=args.set_title,
            set_original_title=args.set_original_title,
            set_plot=args.set_plot,
            auto_fix_nfo=args.auto_fix_nfo,
            allow_nfo_mismatch=args.allow_nfo_mismatch,
            dry_run=args.dry_run,
            no_backup=args.no_backup,
            jf_client=jf_client,
        )
    except (ValueError, RuntimeError, urllib.error.URLError) as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1
    finally:
        backend.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
