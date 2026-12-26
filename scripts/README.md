# Jellyfin Episode Fixer — CLI Reference

[sync_jellyfin_thumbnails.py](./sync_jellyfin_thumbnails.py) is a thin, backward-compatible wrapper around the zero-dependency Python 3.11+ package in [src/jellyfin_episode_fixer/](../src/jellyfin_episode_fixer/) (also installable as `jellyfin-episode-fixer` via [pyproject.toml](../pyproject.toml)).

---

## 1. Modes

| Mode | Example | Behavior |
| :--- | :--- | :--- |
| **Single-episode** *(default)* | `... --image "<path>" --auto-fix-nfo` | Inspect, dry-run, or fix **one** episode by `--image` and/or `--episode`. |
| **`plan` / `audit`** | `... plan --show "Paw Patrol" --season 10` | Read-only single-pass scan: validates every local image, matches against the season, reports ambiguous/unmatched/invalid/missing episodes and `.nfo` mismatches. |
| **`apply`** | `... apply --show "Paw Patrol" --season 10 --auto-fix-nfo` | Single-pass season load with an automatic in-memory pre-edit `.nfo` snapshot; applies matched episodes one at a time (prompts `[y/n/a/q]` unless `--yes`). |

---

## 2. How It Works & Path Mapping

| Layer | Path Pattern | Example |
| :--- | :--- | :--- |
| **Local folder** | `<local_media_root>/<Show>/Season <N>/` (or `Specials/`) | `media/Paw Patrol/Season 10/` |
| **Target host folder** (`--remote-root`) | `<remote_root>/<Show>/Season <N>` | `/path/to/TVShows/Paw Patrol/Season 10` |
| **Thumbnail file** | `<target_dir>/<video_stem>-thumb.<ext>` | `.../Paw.Patrol.S10E36E37...-GROUP-thumb.webp` |
| **Metadata file** | `<target_dir>/<video_stem>.nfo` | `.../Paw.Patrol.S10E36E37...-GROUP.nfo` |
| **Local `.nfo` backup** | `<backup_dir>/<Show>/<SeasonFolder>/<stem>.<utc>.nfo` | `backups/Paw Patrol/Season 10/...nfo` (gitignored) |
| **Jellyfin container path** (`--container-root`) | `/videos/TVShows/<Show>/Season <N>/...` | Stored in `.nfo` `<art><poster>` (auto-detected from existing `.nfo`s when present) |

### Storage Backends (`--transport` / `[nas].transport`)
- **`scp-legacy`** *(default)*: Synology DSM legacy SCP (`scp -O`), preserves Synology `+` ACLs via in-place `cat >` overwrites on `.nfo` files and (by default) existing `-thumb.<same_ext>` thumbnails.
- **`scp`**: Standard SCP/SFTP (Linux, TrueNAS, Unraid, Docker hosts).
- **`local`**: Direct local or mounted SMB/NFS filesystem I/O (no SSH/SCP needed).

### Five Episode-Level Safety Gates
1. **Show & Season Cross-Check:** Infers `<Show>` and `Season <N>` (including `Season 01` and `Specials` → `0`) and verifies against `<showtitle>` / `<season>` in the `.nfo`.
2. **Ground-Truth Filename Priority:** Prefers video filename stems over potentially scrambled `.nfo` `<title>` tags, with Unicode NFKD accent folding and configurable release-tag stripping.
3. **Confidence & Runner-Up Margin:** Requires score `>= 0.80` (`--min-score`) and a `>= 0.12` lead (`--min-margin`) over the 2nd-best episode.
4. **NFO vs. Video Filename Consistency:** Blocks thumbnail upload if `.nfo` `<title>` disagrees with the video filename unless fixed (`--auto-fix-nfo` / `--set-title`) or overridden (`--allow-nfo-mismatch`).
5. **Exact Series & Single-Episode Jellyfin Refresh:** Uses exact case-insensitive Series matching and refreshes only the target episode ID (`Recursive=false`).

### Image, XML & Backup Safety
- **Image validation:** Checks PNG/JPEG/WebP magic bytes and header dimensions (rejects empty files, disguised HTML 403 error pages, and undersized images).
- **UTF-8 everywhere:** SSH and SCP subprocesses decode UTF-8 explicitly (avoids Windows `cp1252` failures).
- **Comment & BOM preservation:** Parses `.nfo` XML with comments intact and preserves original UTF-8 BOM presence.
- **Timestamped `.nfo` backups:** Saves originals under `backups/` before every overwrite (disable with `--no-backup`).
- **Snapshot-safe `--auto-fix-nfo`:** Use `--save-nfo-snapshot` / `--nfo-snapshot` for single-episode loops across scrambled seasons; `apply` mode snapshots automatically in memory.

---

## 3. Authentication & Precedence

Precedence: **`CLI flags` > `Environment variables` > `config.toml` > defaults**.

- **SSH (`scp-legacy` / `scp`):**
  - `auth = "auto"` *(default)*: tries SSH key / `ssh-agent` (`BatchMode=yes`) first without creating temp askpass files, and falls back to password prompt only if key auth is denied.
  - `auth = "key"`: key/agent only (never prompts for password).
  - `auth = "password"`: uses `--password` / `NAS_PASSWORD` / interactive prompt.
- **Jellyfin API refresh:**
  - Prefer `JELLYFIN_API_KEY` (env var only — never read from `config.toml`).
  - Falls back to `--jellyfin-user` + `JELLYFIN_PASSWORD` / prompt if no API key is set.

---

## 4. CLI Flags

| Flag | Env Var / Config Key | Default | Description |
| :--- | :--- | :--- | :--- |
| `--config <path>` | *(auto `./config.toml`)* | *(auto)* | Path to TOML config file. |
| `--image <path>` | *(none)* | *(none)* | Local episode image file (single-episode mode). |
| `--local-dir <dir>` | *(none)* | *(auto)* | Local season folder for `plan`/`audit`/`apply`. |
| `--local-media-root <dir>` | `LOCAL_MEDIA_ROOT` / `[paths].local_media_root` | `media` | Root folder for local `<Show>/Season <N>/` directories. |
| `--episode <sel>` | *(none)* | *(auto)* | Explicit episode selector (`36`, `E36`, `S10E36E37`, or substring). |
| `--show <name>` | *(from path)* | *(none)* | Show name if not inferred from path. |
| `--season <int>` | *(from path)* | *(none)* | Season number (`0` for `Specials`). |
| `--inspect` | *(none)* | `false` | Read-only single-episode summary. |
| `--dry-run` | *(none)* | `false` | Preview changes without modifying files. |
| `--yes` | *(none)* | `false` | Auto-confirm safe matched episodes in `apply` mode. |
| `--auto-fix-nfo` | *(none)* | `false` | Reconstruct mismatched metadata from season `.nfo` pool or snapshot. |
| `--save-nfo-snapshot <path>` | *(none)* | *(none)* | Save loaded season `.nfo` metadata pool as JSON. |
| `--nfo-snapshot <path>` | *(none)* | *(none)* | Use saved JSON snapshot for `--auto-fix-nfo`. |
| `--set-title <str>` | *(none)* | *(none)* | Set `<title>` (and `<originaltitle>` unless overridden). |
| `--set-original-title <str>` | *(none)* | *(none)* | Set `<originaltitle>` independently. |
| `--set-plot <str>` | *(none)* | *(none)* | Set `<plot>` (`Overview`). |
| `--allow-nfo-mismatch` | *(none)* | `false` | Allow thumbnail upload despite `.nfo` title mismatch. |
| `--backup-dir <dir>` | `BACKUP_DIR` / `[paths].backup_dir` | `backups` | Local directory for pre-write `.nfo` backups. |
| `--no-backup` | *(none)* | `false` | Disable local `.nfo` backups. |
| `--transport <mode>` | `NAS_TRANSPORT` / `[nas].transport` | `scp-legacy` | `scp-legacy`, `scp`, or `local`. |
| `--host <host>` | `NAS_HOST` / `[nas].host` | *(required for SSH)* | NAS IP or hostname. |
| `--user <user>` | `NAS_USER` / `[nas].user` | *(required for SSH)* | SSH username. |
| `--ssh-key <path>` | `NAS_SSH_KEY` / `[nas].ssh_key` | *(none)* | Path to SSH private key. |
| `--auth-mode <mode>` | `NAS_AUTH_MODE` / `[nas].auth` | `auto` | `auto`, `key`, or `password`. |
| `--password <pw>` | `NAS_PASSWORD` | *(prompt)* | SSH password. |
| `--remote-root <dir>` | `REMOTE_ROOT` / `[paths].remote_root` | *(required)* | Target TVShows root directory. |
| `--container-root <dir>` | `CONTAINER_ROOT` / `[paths].container_root` | `/videos/TVShows` | Jellyfin container root for `<art><poster>`. |
| `--remote-dir <dir>` | *(none)* | *(auto)* | Explicit season folder (validated against `<Show>/<SeasonFolder>`). |
| `--min-score <float>` | `[matching].min_score` | `0.80` | Minimum title match score `[0.0–1.0]`. |
| `--min-margin <float>` | `[matching].min_margin` | `0.12` | Minimum lead over 2nd-best episode. |
| `--min-width <int>` | `[matching].min_image_width` | `160` | Minimum image width in pixels (`0` disables). |
| `--min-height <int>` | `[matching].min_image_height` | `90` | Minimum image height in pixels (`0` disables). |
| `--jellyfin-url <url>` | `JELLYFIN_URL` / `[jellyfin].url` | *(none)* | Jellyfin base URL for single-episode refresh. |
| `--jellyfin-api-key <key>` | `JELLYFIN_API_KEY` | *(none)* | Scoped Jellyfin API key (preferred). |
| `--jellyfin-user <user>` | `JELLYFIN_USER` / `[jellyfin].user` | *(none)* | Jellyfin username (password fallback). |
| `--jellyfin-password <pw>` | `JELLYFIN_PASSWORD` | *(prompt)* | Jellyfin password. |

TOML-only matching & show profile keys in `config.toml`:
- `[nas].preserve_thumb_acl` — overwrite existing `-thumb.<same_ext>` files in-place (defaults to `true` for `scp-legacy`).
- `[matching].extra_release_tags` — global list of extra release-group tags to strip during matching.
- `[shows."<Show>"]` — per-show `source`, `wiki_base_url`, `language`, `episode_structure` (`"single"` | `"two-part-a-only"`), `segment_separators`, `extra_release_tags`, and `filename_prefix_regex`.
