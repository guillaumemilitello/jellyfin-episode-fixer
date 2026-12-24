# Complete Guide: Fandom Thumbnails & Jellyfin Metadata Fixer (Synology NAS)

This guide documents the end-to-end workflow for updating any TV show or season on a Synology NAS running Jellyfin:
1. Fetching English episode visuals/title cards from Fandom wikis (`*.fandom.com`)
2. Saving and organizing them locally under `media/<Show>/Season <N>/` (gitignored)
3. Inspecting, fixing `.nfo` metadata (`Title`, `Original title`, `Overview`), and uploading thumbnails via SSH using [scripts/sync_jellyfin_thumbnails.py](../scripts/sync_jellyfin_thumbnails.py)
4. Validating the final season in Jellyfin

---

## 1. Folder Structure & Path Mapping

Organize local images to mirror the NAS TV show folder hierarchy:

| Layer | Path Pattern | Example |
| :--- | :--- | :--- |
| **Local folder** | `<local_media_root>/<Show>/Season <N>/` | `media/Paw Patrol/Season 10/` |
| **NAS host folder** (`--remote-root`) | `<remote_root>/<Show>/Season <N>/` | `/path/to/TVShows/Paw Patrol/Season 10/` |
| **NAS thumbnail** | `<video_stem>-thumb.<ext>` | `Paw.Patrol.S10E36E37...-GROUP-thumb.webp` |
| **NAS metadata** | `<video_stem>.nfo` | `Paw.Patrol.S10E36E37...-GROUP.nfo` |
| **Jellyfin container path** (`--container-root`) | `/videos/TVShows/<Show>/Season <N>/...` | Stored in `.nfo` `<art><poster>` (auto-detected from existing `.nfo`s) |

> **Why this structure matters:** [sync_jellyfin_thumbnails.py](../scripts/sync_jellyfin_thumbnails.py) infers `<Show>` and `Season <N>` directly from the local image's parent directories and cross-checks them against `<showtitle>` and `<season>` inside the remote `.nfo`, preventing accidental uploads to the wrong show or season.

---

## 2. Fetching Episode Images from Fandom (`*.fandom.com`)

### A. Which Episodes to Download
1. Open the season's Fandom wiki page (e.g. `https://pawpatrol.fandom.com/wiki/Season_10`).
2. Extract the episode list (`<ul><li>` or episode table):
   - Include every **standalone** episode (e.g. `3`, `6`, `13`, `23`, `26`).
   - For **two-part** episodes (`1A`/`1B`, `2A`/`2B`, ...), download **only the first part (`A`)** and skip `B` parts.

### B. Downloading the English Thumbnail on Each Episode Page
1. Open the episode's wiki page (e.g. `https://pawpatrol.fandom.com/wiki/Pups_Save_the_Wacky_Water_Skiers`).
2. In `.portable-infobox`, check the WDS image tabs (`.wds-tabs__tab` — e.g. `English`, `French`, `German (RTL)`, etc.) and ensure the **`English`** tab is active (`wds-is-current`, image `alt="English"`).
3. Click the active infobox image (`.wds-tab__content.wds-is-current figure.pi-image a.image`) to open Fandom's Lightbox (`[role="dialog"]`), which updates the URL with `?file=<URL-encoded filename>`.
4. Immediately **Alt+click** (`modifiers: ['Alt']`) `"See full size image"` (`[role="dialog"] a`) to trigger a file download.

### C. Fandom Quirks & Workarounds
- **403 Forbidden on direct CDN URLs:** Downloading `https://static.wikia.nocookie.net/...` directly without a Fandom referrer returns HTTP `403`, and `File:` wiki URLs redirect to `List_of_episodes?file=...`. Always trigger downloads from the episode page Lightbox.
- **Auto-hiding Lightbox header:** Fandom's Lightbox bar auto-hides after brief inactivity; click `"See full size image"` right after opening the Lightbox.
- **Normal click vs. Alt+click:** A normal click opens the image inline in the tab; `Alt+Click` downloads the file.
- **Browser automation iframe errors:** Fandom's third-party ad/Discord iframes can cause `SUBFRAME_TREE_UNAVAILABLE` with ARIA role queries (`getByRole('dialog')`). Use CSS selectors (`[role="dialog"] a`) instead.
- **Automatic `.webp` conversion:** Even when `?file=` ends in `.png` or `.jpg`, `static.wikia.nocookie.net` serves `image/webp` via content negotiation and encodes punctuation (`(HQ)` -> `__28HQ_29`, `,` -> `_2C`, `'` -> `_27`, `&` -> `_26`, `!` -> `_21`).
- **`DOWNLOAD_BLOCKED` fallback:** If automated browser download policy blocks a specific image, open its `?file=` Lightbox URL manually, save the image into `media/<Show>/Season <N>/`, and sync it with `--episode`.

---

## 3. Saving & Naming Locally

Save all downloaded visuals into `media/<Show>/Season <N>/` and prefix each filename with its uppercase episode code (`<EpisodeCode>_`):
- `1A_Pups_Save_the_Wacky_Water_Skiers_29.webp`
- `2A_Pups_Save_a_High-Flying_Hen__28HQ_29.webp`
- `3_Jungle_Pups_2C_Pups_Find_a_Hidden_Jungle__28HQ_29.webp`

> **Tip:** Jellyfin stores uploaded `.webp` files natively as `<video_stem>-thumb.webp` without converting them to JPEG—no image conversion is needed.

---

## 4. Syncing Thumbnails & Fixing `.nfo` Metadata via SSH

### Prerequisites
- **Python 3.11+** (or `uv`, e.g. `uv run --no-project scripts/sync_jellyfin_thumbnails.py ...`). Zero third-party Python packages are required.
- **OpenSSH** (`ssh` and `scp`) in `PATH`.
- **Configuration file:** Copy [config.example.toml](../config.example.toml) to `config.toml` (gitignored) and set `[paths]`, `[nas]`, and optionally `[jellyfin]` and `[matching].extra_release_tags`.
- **Environment variables** (recommended so passwords stay out of command history):
  ```powershell
  $env:NAS_PASSWORD = "your_nas_ssh_password"
  $env:JELLYFIN_PASSWORD = "your_jellyfin_admin_password"
  ```
  *(If omitted, the script prompts interactively. When passing passwords on the PowerShell command line, always wrap them in single quotes `'...'` so `$` characters are not expanded as PowerShell variables.)*

### Why Episode-Level Sync Is Safer
[sync_jellyfin_thumbnails.py](../scripts/sync_jellyfin_thumbnails.py) operates strictly on **one episode per invocation** and enforces five safety gates:
1. **Show & Season verification:** Cross-checks `<Show>/Season <N>` against `<showtitle>` and `<season>` in the remote `.nfo`.
2. **Filename ground truth:** When video filenames contain episode titles (e.g. `Show.S10E03E04.Episode.Title.mkv`), matching uses the `.mkv` stem rather than a potentially scrambled `.nfo` `<title>` (falling back to `.nfo` `<title>` only for generic filenames like `Show.S01E03.1080p.mkv`).
3. **Confidence & runner-up margin:** Requires match score `>= 0.80` (`--min-score`) and a `>= 0.12` lead (`--min-margin`) over the 2nd-best episode, or requires `--episode` explicitly.
4. **NFO consistency gate:** Blocks thumbnail upload if `.nfo` `<title>` disagrees with the `.mkv` filename unless you also fix metadata (`--auto-fix-nfo` / `--set-title`) or pass `--allow-nfo-mismatch`.
5. **Synology ACLs & single-episode Jellyfin refresh:** Uses `scp -O` (legacy SCP, compatible with Synology when SFTP is disabled), writes `.nfo` changes in-place (`cat > target.nfo`) to preserve Synology `+` ACLs, sets `chmod 644` on uploaded thumbnails, deletes stale `-thumb.<other_ext>` for that episode only, updates `<art><poster>`, and refreshes **only that single episode** in Jellyfin (using an exact Series name match so near-duplicates like `Bluey` vs. `Bluey Minisodes` never collide).

### Common Commands

*(Commands below assume `config.toml` holds your NAS host, user, remote root, and Jellyfin URL/user; override any value with CLI flags or env vars.)*

#### 1. Inspect a Single Episode's `.nfo` Metadata & Thumbnail Status (Read-Only)
Prints the video filename, current `-thumb.*`, `<showtitle>`, `<season>`, full `Title`, `Original title`, `Overview` (`<plot>`), `<poster>`, and an `OK` / `MISMATCH` check:
```powershell
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --show "Paw Patrol" --season 10 --episode 36 --inspect
```

#### 2. Preview Uploading One Episode Thumbnail (`--dry-run`)
```powershell
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --image "media/Paw Patrol/Season 10/20A_Pups_vs_the_Hum-Flectors__28HQ_29.webp" `
  --dry-run
```

#### 3. Upload One Episode Thumbnail + Fix Scrambled `.nfo` + Refresh Jellyfin
If Jellyfin scraped episodes in the wrong order, `--auto-fix-nfo` reconstructs `Title`, `Original title`, and `Overview` for that single episode from the season's existing `.nfo` files (and leaves them untouched if already `OK`):
```powershell
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --image "media/Paw Patrol/Season 10/20A_Pups_vs_the_Hum-Flectors__28HQ_29.webp" `
  --auto-fix-nfo
```

#### 4. Handle Shortened Filenames or Explicit Episode Overrides
If a manually saved image has a shortened filename that scores below `0.80` (e.g. `6_Jungle_Pups2C_Big_Animals_29.webp`), target the episode explicitly and lower `--min-score`:
```powershell
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --image "media/Paw Patrol/Season 10/6_Jungle_Pups2C_Big_Animals_29.webp" `
  --episode 10 --min-score 0.70
```

#### 5. Explicitly Set `Title`, `Original title`, or `Overview` on One Episode
Useful when an episode's metadata isn't in another `.nfo` in the folder (e.g. fetching from `https://www.thetvdb.com/series/<show>/seasons/official/<N>`) or for bilingual/French shows:
```powershell
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --show "Paw Patrol" --season 10 --episode 36 `
  --set-title "Pups vs. the Hum-Flectors / Pups Save a Capybara" `
  --set-original-title "Pups vs. the Hum-Flectors / Pups Save a Capybara" `
  --set-plot "First segment overview... / Second segment overview..."
```

#### 6. Process a Full Local Season Folder One Episode at a Time
Loops through every image in the folder while keeping each episode as an isolated, safety-gated transaction:
```powershell
Get-ChildItem "media/Paw Patrol/Season 10/*.webp" | ForEach-Object {
  uv run --no-project scripts/sync_jellyfin_thumbnails.py `
    --image $_.FullName `
    --auto-fix-nfo
}
```

For the full CLI flag reference, see [scripts/README.md](../scripts/README.md).

---

## 5. Validating in Jellyfin

After syncing:
1. Open the season page in Jellyfin (`http://<nas-host>:8096/web/index.html`) or run `/browser` to validate.
2. Hard-reload the season page and verify:
   - Every episode displays its own `/Items/<id>/Images/Primary` thumbnail (no generic show fallback image and no broken icons).
   - Every episode's **Title**, **Original title**, and **Overview** match its actual video file.
