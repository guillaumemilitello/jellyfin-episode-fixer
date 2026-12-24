# PAW Patrol Fandom Episode Thumbnail Download Guide

This guide documents the end-to-end workflow for downloading English episode visuals/thumbnails from the PAW Patrol Fandom wiki (`pawpatrol.fandom.com`) using the Antigravity `browser` subagent and organizing them locally under `media/` (gitignored).

## 1. Folder & Naming Convention

Store visuals per season under `media/Paw Patrol/Season <N>/`:

- **Included episodes**:
  - Every **standalone** episode (e.g., `3`, `6`, `13`, `23`, `26`).
  - Only the **first part (`A`)** of every two-part episode (e.g., `1A`, `2A`, `4A`).
  - **Skip** all `B` parts (`1B`, `2B`, `4B`, etc.).
- **Filename format**: Prefix each downloaded filename with `<EpisodeCode>_` using uppercase `A` for two-part episodes:
  - Examples:
    - `1A_Pups_Save_the_Wacky_Water_Skiers_29.webp`
    - `2A_Pups_Save_a_High-Flying_Hen__28HQ_29.webp`
    - `3_Jungle_Pups_2C_Pups_Find_a_Hidden_Jungle__28HQ_29.webp`

## 2. Step-by-Step Browser Workflow

### Step 1: Collect Episode Links from the Season Page
1. Open `https://pawpatrol.fandom.com/wiki/Season_<N>` (for example, `https://pawpatrol.fandom.com/wiki/Season_10`).
2. Locate the Episode List section (`<ul><li>` episode entries).
3. Extract each episode's code (`1A`, `1B`, `2A`, `3`, ...), title, and wiki page URL.
4. Filter out all `B` parts so only standalone episodes and `A` parts remain.

### Step 2: Select the English Thumbnail on Each Episode Page
1. Open the episode's wiki page (e.g., `https://pawpatrol.fandom.com/wiki/Pups_Save_the_Wacky_Water_Skiers`).
2. Look inside `.portable-infobox` for the WDS image tabs (`.wds-tabs__tab`), typically `English`, `Finnish (Yle)`, `French`, `German (RTL)`, and sometimes `Hebrew`.
3. Ensure the `English` tab is active (has class `wds-is-current`; the image also commonly has `alt="English"`).
4. Click the active infobox image link (`.wds-tab__content.wds-is-current figure.pi-image a.image`) to open Fandom's Lightbox (`[role="dialog"]`), which updates the URL with `?file=<URL-encoded filename>` (e.g., `?file=Pups+Save+the+Wacky+Water+Skiers+%28HQ%29.png`).

### Step 3: Trigger the Full-Size Image Download
1. Inside the Lightbox (`[role="dialog"]`), find the `"See full size image"` link (`[role="dialog"] a`).
2. **Alt+click** (`modifiers: ['Alt']`) `"See full size image"` immediately after opening the Lightbox to download the file to the browser sandbox downloads folder (`browser_sandbox/downloads/`).

## 3. Fandom Wiki Quirks & Pitfalls

- **403 Forbidden on direct CDN links**: Fetching `https://static.wikia.nocookie.net/...` directly without a Fandom referrer fails with HTTP `403 Forbidden`, and `File:` wiki URLs redirect back to `List_of_episodes?file=...`. Always trigger downloads from the episode page Lightbox.
- **Auto-hiding Lightbox bar**: Fandom's Lightbox top/bottom bars auto-hide after brief inactivity, so click `"See full size image"` promptly after opening the Lightbox.
- **Normal click vs. Alt+click**: A normal click opens the image inline in the tab; `Alt+Click` initiates an actual file download.
- **ARIA `getByRole('dialog')` iframe errors**: Fandom pages contain third-party ad/Discord iframes that can cause `SUBFRAME_TREE_UNAVAILABLE` errors with role-tree queries. Use CSS selectors (`[role="dialog"] a`) instead.
- **Automatic `.webp` conversion & character encoding**: Even when the wiki filename ends in `.png` or `.jpg`, `static.wikia.nocookie.net` serves `image/webp` via content negotiation. Browsers save the file with a `.webp` extension and encode punctuation (e.g., `(HQ)` -> `__28HQ_29`, `,` -> `_2C`, `'` -> `_27`, `&` -> `_26`, `!` -> `_21`).
- **Browser `DOWNLOAD_BLOCKED` cases**: Occasionally a browser safety rule blocks a specific download (e.g., Season 10 Episode `6`, `Jungle Pups: Pups Save the Big, Big Animals`). Record the episode's `?file=` Lightbox URL so it can be downloaded manually.

## 4. Copy & Rename into the Workspace

After the `browser` subagent finishes downloading into `<Artifact Directory>/browser_sandbox/downloads/`:
1. Match each downloaded `.webp` file to its episode code (`1A`, `2A`, `3`, `4A`, ...).
2. Copy each file into `media/Paw Patrol/Season <N>/` with `<EpisodeCode>_` prepended to the filename.
3. Verify every expected episode (all standalone and `A`-part episodes) is present and non-empty.

## 5. Syncing Thumbnails & NFO Metadata to Synology NAS / Jellyfin

Use the episode-level Python CLI [sync_jellyfin_thumbnails.py](../../scripts/sync_jellyfin_thumbnails.py) (full documentation in [scripts/README.md](../../scripts/README.md)) after copying [config.example.toml](../../config.example.toml) to `config.toml`:

```powershell
# Inspect a single episode's NFO metadata & thumbnail status:
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --show "Paw Patrol" --season 10 --episode 36 --inspect

# Upload a single episode's thumbnail, fix NFO metadata if scrambled, and refresh that episode in Jellyfin:
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --image "media/Paw Patrol/Season 10/20A_Pups_vs_the_Hum-Flectors__28HQ_29.webp" `
  --auto-fix-nfo
```
