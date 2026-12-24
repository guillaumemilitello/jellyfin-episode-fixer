# Jellyfin / Synology NAS Episode Thumbnail & Metadata Fixer

[sync_jellyfin_thumbnails.py](./sync_jellyfin_thumbnails.py) is a zero-dependency Python 3.11+ CLI tool that inspects, validates, and fixes **one TV episode at a time** on a Synology NAS backing Jellyfin.

---

## 1. How It Works & Path Mapping

The script maps a local episode image inside `media/<Show>/Season <N>/` to its matching video and `.nfo` file on the Synology NAS, updates them safely, and optionally refreshes that single episode in Jellyfin:

| Layer | Path Pattern | Example |
| :--- | :--- | :--- |
| **Local image (`--image`)** | `<local_media_root>/<Show>/Season <N>/<image>` | `media/Paw Patrol/Season 10/20A_Pups_vs_the_Hum-Flectors__28HQ_29.webp` |
| **NAS host folder (`--remote-root`)** | `<remote_root>/<Show>/Season <N>` | `/path/to/TVShows/Paw Patrol/Season 10` |
| **NAS thumbnail file** | `<remote_dir>/<video_stem>-thumb.<ext>` | `.../Paw.Patrol.S10E36E37...-GROUP-thumb.webp` |
| **NAS metadata file** | `<remote_dir>/<video_stem>.nfo` | `.../Paw.Patrol.S10E36E37...-GROUP.nfo` |
| **Jellyfin container path (`--container-root`)** | `/videos/TVShows/<Show>/Season <N>/...` | Stored in `.nfo` `<art><poster>` (auto-detected from existing `.nfo`s when present) |

### Synology & Jellyfin Specifics Handled Automatically
- **Legacy SCP (`scp -O`):** Uses `-O` so file transfers succeed on Synology DSM when the SFTP subsystem is disabled.
- **Preserves Synology ACLs (`+`):** Jellyfin `.nfo` files on the NAS carry Synology ACL permissions (`-rwxrwxrwx+`). Instead of unlinking and replacing `.nfo` files via `mv /tmp/...` (which clobbers ACLs with `0600`), the script overwrites `.nfo` content **in-place** (`cat /tmp/... > target.nfo`) and sets `chmod 644` on uploaded thumbnails.
- **Native `.webp` / `.jpg` / `.png` support:** Jellyfin stores uploaded `.webp` thumbnails verbatim as `<video_stem>-thumb.webp`. When uploading a new thumbnail, the script deletes stale `-thumb.<other_ext>` files (such as an older scraper `-thumb.jpg`) for **that single episode only** and updates `<art><poster>` inside the `.nfo`.

---

## 2. Five Episode-Level Safety Gates

Because the script operates on **one episode per run**, every invocation passes five checks before modifying any file:

1. **Show & Season Cross-Check:** Infers `<Show>` and `Season <N>` from `--image`'s parent directories and verifies they match `<showtitle>` and `<season>` inside the remote `.nfo`.
2. **Ground-Truth Filename Priority:** When `.mkv` filenames include episode titles (e.g. `Paw.Patrol.S10E03E04.Pups.Save.a.High-Flying.Hen...mkv`), matching compares against the `.mkv` filename stem rather than `.nfo` `<title>` so scrambled Jellyfin metadata on another episode cannot hijack matching. For generic filenames (`Show.S01E03.1080p.mkv`), it falls back to `.nfo` `<title>`.
3. **Confidence & Runner-Up Margin:** Requires a match score `>= 0.80` (`--min-score`) and at least a `0.12` lead (`--min-margin`) over the second-best episode in the season (otherwise aborts and asks for `--episode`).
4. **NFO vs. Video Filename Consistency:** Blocks thumbnail upload if the episode's existing `.nfo` `<title>` disagrees with its `.mkv` filename unless you also fix the `.nfo` (`--auto-fix-nfo` or `--set-title`) or pass `--allow-nfo-mismatch`.
5. **Exact Series & Single-Episode Jellyfin Refresh:** Requires an exact case-insensitive Series name match (preventing collisions like `Bluey` vs. `Bluey Minisodes`), matches the episode by container `Path` / `(Season, Episode)`, and refreshes **only that episode ID** (`Recursive=false`).

---

## 3. Prerequisites & Configuration

- **Python 3.11+** (or `uv`, via `uv run --no-project scripts/sync_jellyfin_thumbnails.py ...`) — uses only the Python standard library (`tomllib` for config).
- **OpenSSH** (`ssh` and `scp` in `PATH`).
- **Configuration file:** Copy [config.example.toml](../config.example.toml) to `config.toml` (gitignored) and set your NAS host, user, paths, and optional Jellyfin / matching settings.
- **Precedence:** `CLI flags` > `Environment variables` > `config.toml`.
- **Credentials:** Set environment variables for non-interactive runs, or omit them to be prompted securely:
  ```powershell
  $env:NAS_PASSWORD = "your_ssh_password"
  $env:JELLYFIN_PASSWORD = "your_jellyfin_password"
  ```

---

## 4. CLI Reference

| Flag | Env Var / Config Key | Default | Description |
| :--- | :--- | :--- | :--- |
| `--config <path>` | *(auto `./config.toml`)* | *(auto)* | Path to TOML config file. |
| `--image <path>` | *(none)* | *(none)* | Local episode image file inside `<Show>/Season <N>/`. |
| `--episode <sel>` | *(none)* | *(auto)* | Explicit episode selector (`36`, `E36`, `S10E36E37`, or filename substring). |
| `--show <name>` | *(from `--image`)* | *(none)* | Show folder name (required when `--image` is not passed). |
| `--season <int>` | *(from `--image`)* | *(none)* | Season number (required when `--image` is not passed). |
| `--inspect` | *(none)* | `false` | Read-only: print matched video, current `-thumb.*`, full NFO `Title`, `Original title`, `Overview`, `<poster>`, and NFO consistency status. |
| `--dry-run` | *(none)* | `false` | Validate and preview all planned file/NFO changes without modifying the NAS. |
| `--auto-fix-nfo` | *(none)* | `false` | Reconstruct `Title`, `Original title`, and `Overview` (`<plot>`) for this episode from the season's existing `.nfo` segment pool when Jellyfin scraped episodes out of order. |
| `--set-title <str>` | *(none)* | *(none)* | Explicitly set `<title>` (and `<originaltitle>` unless `--set-original-title` is also given). |
| `--set-original-title <str>` | *(none)* | *(none)* | Explicitly set `<originaltitle>` independently (useful for bilingual/French shows). |
| `--set-plot <str>` | *(none)* | *(none)* | Explicitly set `<plot>` (`Overview`) in the `.nfo`. |
| `--allow-nfo-mismatch` | *(none)* | `false` | Allow thumbnail upload even if `.nfo` `<title>` disagrees with the video filename. |
| `--host <host>` | `NAS_HOST` / `[nas].host` | *(required)* | Synology NAS IP or hostname. |
| `--user <user>` | `NAS_USER` / `[nas].user` | *(required)* | Synology SSH username. |
| `--password <pw>` | `NAS_PASSWORD` | *(prompt)* | Synology SSH password (prompts if unset). |
| `--remote-root <dir>` | `REMOTE_ROOT` / `[paths].remote_root` | *(required)* | NAS host root directory for TV shows (unless `--remote-dir` is given). |
| `--container-root <dir>` | `CONTAINER_ROOT` / `[paths].container_root` | `/videos/TVShows` | Jellyfin container root path written into `.nfo` `<art><poster>` (auto-detected from existing `.nfo`s when available). |
| `--remote-dir <dir>` | *(none)* | *(auto)* | Explicit remote season folder (still validated against `<Show>/Season <N>`). |
| `--min-score <float>` | `[matching].min_score` | `0.80` | Minimum title similarity score `[0.0–1.0]`. |
| `--min-margin <float>` | `[matching].min_margin` | `0.12` | Minimum score lead over the 2nd-best episode when `--episode` is omitted. |
| `--jellyfin-url <url>` | `JELLYFIN_URL` / `[jellyfin].url` | *(none)* | Jellyfin base URL (e.g. `http://192.0.2.10:8096`) to refresh the updated episode. |
| `--jellyfin-user <user>` | `JELLYFIN_USER` / `[jellyfin].user` | *(none)* | Jellyfin username for single-episode API refresh. |
| `--jellyfin-password <pw>` | `JELLYFIN_PASSWORD` | *(prompt)* | Jellyfin password (prompts if unset). |

Additional TOML-only matching options in `config.toml`:
- `[matching].extra_release_tags` — list of extra release-group tags to strip from video filenames during title matching (e.g. `["mygroup"]`).
- `[shows."<Show>"].segment_separators` — optional list of segment delimiters for multi-segment episodes (default: `[" - ", ".-."]`).

---

## 5. Common Workflows

*(Assumes `config.toml` is configured locally.)*

### A. Inspect a Single Episode's Metadata (Read-Only)
```powershell
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --show "Paw Patrol" --season 10 --episode 36 --inspect
```

### B. Preview & Upload One Episode Thumbnail
```powershell
# 1. Dry-run preview
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --image "media/Paw Patrol/Season 10/20A_Pups_vs_the_Hum-Flectors__28HQ_29.webp" `
  --dry-run

# 2. Live upload + single-episode Jellyfin refresh
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --image "media/Paw Patrol/Season 10/20A_Pups_vs_the_Hum-Flectors__28HQ_29.webp"
```

### C. Fix Mismatched NFO Metadata (`Title`, `Original title`, `Overview`)
```powershell
# Auto-fix from the season's NFO segment pool (when episodes were scraped in the wrong order):
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --show "Paw Patrol" --season 10 --episode 36 --auto-fix-nfo

# Or set explicit metadata values on one episode:
uv run --no-project scripts/sync_jellyfin_thumbnails.py `
  --show "Paw Patrol" --season 10 --episode 36 `
  --set-title "Pups vs. the Hum-Flectors / Pups Save a Capybara" `
  --set-original-title "Pups vs. the Hum-Flectors / Pups Save a Capybara" `
  --set-plot "First segment plot... / Second segment plot..."
```

### D. Loop Over a Local Season Folder One Episode at a Time
Each image still runs as an isolated single-episode transaction with all five safety checks:
```powershell
Get-ChildItem "media/Paw Patrol/Season 10/*.webp" | ForEach-Object {
  uv run --no-project scripts/sync_jellyfin_thumbnails.py `
    --image $_.FullName `
    --auto-fix-nfo
}
```
> **Note on `--auto-fix-nfo` in scrambled seasons:** Because `--auto-fix-nfo` reads the segment pool live from the NAS `.nfo` files on each run, fixing an earlier episode in-place overwrites its old `.nfo` and can remove a displaced segment needed by a later episode in the loop. Always run `--dry-run` first to preview (and save) the reconstructed `<title>` / `<plot>`, and pass `--set-title` / `--set-original-title` / `--set-plot` for any episode whose displaced segment was already overwritten.
