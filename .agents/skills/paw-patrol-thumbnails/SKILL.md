---
name: paw-patrol-thumbnails
description: >-
  Use this skill when downloading PAW Patrol episode visuals or English thumbnails
  from pawpatrol.fandom.com for a season (standalone episodes and A-parts of 2-part
  episodes), renaming them with episode prefixes under media/Paw Patrol/Season <N>/.
---

# PAW Patrol Fandom Thumbnail Downloader

Follow the complete end-to-end guide in [jellyfin-workflow.md](../../../docs/jellyfin-workflow.md) (and [paw-patrol.md](../../../docs/shows/paw-patrol.md) / [scripts/README.md](../../../scripts/README.md)).

## Quick Procedure

1. **Delegate to `browser` subagent** (`Model: "flash"`) starting at `https://pawpatrol.fandom.com/wiki/Season_<N>`.
2. **Filter episodes**: Keep standalone episodes (`3`, `6`, `13`, ...) and only the first part (`1A`, `2A`, `4A`, ...) of two-part episodes. Skip all `B` parts.
3. **Select English thumbnail**: On each episode page, ensure the `English` tab in `.portable-infobox` (`.wds-tabs__tab` with `wds-is-current`) is selected, click `.wds-tab__content.wds-is-current figure.pi-image a.image` to open the Lightbox (`[role="dialog"]`), then immediately **Alt+click** (`modifiers: ['Alt']`) `"See full size image"` (`[role="dialog"] a`).
   - Do not use `getByRole('dialog')` (avoids `SUBFRAME_TREE_UNAVAILABLE` from ad/Discord iframes).
   - Do not fetch `static.wikia.nocookie.net` directly without a Fandom referrer (returns `403`).
4. **Copy & rename**: Copy downloaded `.webp` files from `<Artifact Directory>/browser_sandbox/downloads/` into `media/Paw Patrol/Season <N>/` prefixed with `<EpisodeCode>_` (uppercase `A`, e.g., `2A_Pups_Save_a_High-Flying_Hen__28HQ_29.webp`).
5. **Verify**: Confirm all selected episodes are present in `media/Paw Patrol/Season <N>/` and report any browser `DOWNLOAD_BLOCKED` URLs to the user.
6. **Sync to Synology NAS / Jellyfin (optional)**: Ensure `config.toml` is configured (see [config.example.toml](../../../config.example.toml)), then use [sync_jellyfin_thumbnails.py](../../../scripts/sync_jellyfin_thumbnails.py) (documented in [scripts/README.md](../../../scripts/README.md)) via `uv run --no-project scripts/sync_jellyfin_thumbnails.py --image "<path>" --auto-fix-nfo` to upload episode thumbnails and fix `.nfo` metadata one episode at a time.
