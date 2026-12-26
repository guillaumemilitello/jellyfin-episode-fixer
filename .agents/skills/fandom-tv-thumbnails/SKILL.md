---
name: fandom-tv-thumbnails
description: >-
  Generic Fandom wiki episode thumbnail downloader for any TV show configured
  under `[shows."<Name>"]` in config.toml. Downloads episode visuals (respecting
  language tab and single vs two-part-a-only rules) into media/<Show>/Season <N>/.
---

# Generic Fandom TV Thumbnail Downloader

Use this skill for any TV show configured in `config.toml` under `[shows."<Show>"]` (see [config.example.toml](../../../config.example.toml)). For PAW Patrol specifically, [paw-patrol-thumbnails](../paw-patrol-thumbnails/SKILL.md) and [docs/shows/paw-patrol.md](../../../docs/shows/paw-patrol.md) remain available as a ready-to-use preset.

## Procedure

1. **Read the show profile** from `config.toml` (`[shows."<Show>"]`):
   - `wiki_base_url` (e.g. `https://<show>.fandom.com`)
   - `language` (preferred `.wds-tabs__tab` tab, default `English`)
   - `episode_structure` (`single` or `two-part-a-only`; also accepts legacy `two_part_policy = "a-part-only"`)
2. **Delegate to `browser` subagent** (`Model: "flash"`) starting at `<wiki_base_url>/wiki/Season_<N>` (or the show's season list page).
3. **Filter episodes**:
   - If `episode_structure = "single"`, include every episode.
   - If `episode_structure = "two-part-a-only"`, include standalone episodes and only the first (`A`) part of two-part episodes; skip `B` parts.
4. **Select the configured language tab & download via Lightbox**:
   - In `.portable-infobox`, ensure the tab matching `language` has `wds-is-current`.
   - Click `.wds-tab__content.wds-is-current figure.pi-image a.image` to open `[role="dialog"]`.
   - Immediately **Alt+click** (`modifiers: ['Alt']`) `"See full size image"` (`[role="dialog"] a`).
   - Avoid `getByRole('dialog')` (third-party iframes can cause `SUBFRAME_TREE_UNAVAILABLE`).
   - Do not fetch `static.wikia.nocookie.net` directly without a Fandom referrer (returns HTTP `403`).
5. **Copy & rename** into `media/<Show>/Season <N>/` (or `media/<Show>/Specials/` for Season 0), prefixed with `<EpisodeCode>_`.
6. **Audit & apply safely**:
   - Preview matches, image integrity, and NFO status in one pass:
     `uv run --no-project scripts/sync_jellyfin_thumbnails.py plan --show "<Show>" --season <N>`
   - Apply one episode at a time (snapshot-safe `.nfo` auto-fix + backups):
     `uv run --no-project scripts/sync_jellyfin_thumbnails.py apply --show "<Show>" --season <N> --auto-fix-nfo`
