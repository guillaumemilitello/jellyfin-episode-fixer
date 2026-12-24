# jellyfin-episode-fixer

A zero-dependency Python CLI toolkit and workflow for replacing poor auto-generated episode thumbnails and repairing mismatched `.nfo` metadata (`<title>`, `<originaltitle>`, `<plot>`, `<art><poster>`) on a Synology NAS running Jellyfin — one safety-gated episode at a time.

Currently documented and tested with **PAW Patrol** (`paw-patrol-thumbnails`) while keeping the sync script and configuration generic for any TV show.

## Features

- **Single-episode safety gates:** Verifies `<Show>/Season <N>` against `.nfo` `<showtitle>`/`<season>`, prefers video filename stems over scrambled `.nfo` titles, enforces match confidence + runner-up margin, blocks uploads on `.nfo` mismatches unless fixed, and refreshes only the target episode in Jellyfin.
- **Synology & Jellyfin friendly:** Uses legacy SCP (`scp -O`), updates `.nfo` files in-place (`cat >`) to preserve Synology `+` ACLs, sets `chmod 644` on uploaded thumbnails, removes stale `-thumb.<other_ext>` files for that episode only, and supports native `.webp` / `.jpg` / `.png`.
- **Metadata repair:** Inspect episode `.nfo` status (`--inspect`), reconstruct scrambled multi-segment titles/plots from the season's `.nfo` pool (`--auto-fix-nfo`), or set explicit `--set-title`, `--set-original-title`, and `--set-plot` values.
- **Clean local config separation:** Personal NAS IPs, SSH usernames, paths, release-group tags, and downloaded images stay in gitignored `config.toml`, `.env`, and `media/`.

## Repository Layout

```text
jellyfin-episode-fixer/
├── .gitignore
├── config.example.toml            # Generic config template (copy to config.toml)
├── .env.example                   # Secret env var template (optional)
├── docs/
│   ├── jellyfin-workflow.md       # End-to-end Fandom -> local -> NAS/Jellyfin guide
│   └── shows/
│       └── paw-patrol.md          # PAW Patrol Fandom download notes
├── scripts/
│   ├── sync_jellyfin_thumbnails.py
│   └── README.md                  # Full CLI flag reference
└── .agents/
    └── skills/
        └── paw-patrol-thumbnails/
            └── SKILL.md           # Agent skill for fetching PAW Patrol thumbnails
```

## Prerequisites

- **Python 3.11+** (or `uv`) — standard library only (`tomllib`, `urllib`, `xml.etree`).
- **OpenSSH** (`ssh` and `scp`) available in `PATH`.

## Quickstart

1. Copy the config template and fill in your local values (`config.toml` is gitignored):

   ```powershell
   Copy-Item config.example.toml config.toml
   ```

2. Optionally export credentials (otherwise the script prompts interactively):

   ```powershell
   $env:NAS_PASSWORD = "your_nas_ssh_password"
   $env:JELLYFIN_PASSWORD = "your_jellyfin_password"
   ```

3. Place downloaded episode visuals under `media/<Show>/Season <N>/` (gitignored), then inspect or dry-run a single episode:

   ```powershell
   # Read-only inspect
   uv run --no-project scripts/sync_jellyfin_thumbnails.py `
     --show "Paw Patrol" --season 10 --episode 36 --inspect

   # Dry-run thumbnail upload
   uv run --no-project scripts/sync_jellyfin_thumbnails.py `
     --image "media/Paw Patrol/Season 10/20A_Pups_vs_the_Hum-Flectors__28HQ_29.webp" `
     --dry-run

   # Apply thumbnail + auto-fix scrambled NFO + refresh single episode in Jellyfin
   uv run --no-project scripts/sync_jellyfin_thumbnails.py `
     --image "media/Paw Patrol/Season 10/20A_Pups_vs_the_Hum-Flectors__28HQ_29.webp" `
     --auto-fix-nfo
   ```

Configuration precedence is **CLI flags > environment variables > `config.toml`**.

## Documentation

- [End-to-End Jellyfin Workflow](docs/jellyfin-workflow.md)
- [CLI Reference (`scripts/sync_jellyfin_thumbnails.py`)](scripts/README.md)
- [PAW Patrol Download Guide](docs/shows/paw-patrol.md)
- [PAW Patrol Agent Skill](.agents/skills/paw-patrol-thumbnails/SKILL.md)
