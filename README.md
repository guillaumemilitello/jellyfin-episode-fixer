# jellyfin-episode-fixer

A zero-dependency Python 3.11+ CLI toolkit and workflow for replacing poor auto-generated episode thumbnails and repairing mismatched `.nfo` metadata (`<title>`, `<originaltitle>`, `<plot>`, `<art><poster>`) on Jellyfin — one safety-gated episode at a time.

Works out of the box with **PAW Patrol** (`paw-patrol-thumbnails`) while staying generic for any TV show via `[shows."<Name>"]` profiles in `config.toml` and the reusable `fandom-tv-thumbnails` skill.

## Features

- **Single-episode safety gates:** Verifies `<Show>/Season <N>` (or `Specials` / Season `0`) against `.nfo` `<showtitle>`/`<season>`, folds Unicode accents for international titles, prefers video filename stems over scrambled `.nfo` titles, enforces confidence + runner-up margin, blocks uploads on `.nfo` mismatches unless fixed, and refreshes only the target episode in Jellyfin.
- **Season `plan` / `audit` & `apply` modes:** Connect once to audit an entire season (matched, ambiguous, unmatched, invalid images, missing thumbnails, and NFO mismatches), then apply updates safely one episode at a time with an automatic pre-edit `.nfo` snapshot.
- **Image validation:** Verifies PNG/JPEG/WebP magic bytes and dimensions before uploading (catches empty files, HTML 403 error pages, and undersized placeholders).
- **Pluggable storage backends:** `scp-legacy` (Synology DSM `scp -O` + ACL-preserving in-place `.nfo` and thumbnail overwrites), `scp` (standard SCP/SFTP), and `local` (direct local/SMB/NFS filesystem).
- **Safer authentication:** Supports SSH key/agent auth (`auth = "auto" | "key"`, `--ssh-key`) and scoped Jellyfin API keys (`JELLYFIN_API_KEY`) without creating temp password files or logging in with admin passwords per episode.
- **Safe `.nfo` editing:** Preserves XML comments and UTF-8 BOM presence, saves timestamped local `.nfo` backups under `backups/` before writes, and supports JSON snapshots (`--save-nfo-snapshot` / `--nfo-snapshot`) for scrambled seasons.
- **Clean local config separation:** Personal IPs, SSH usernames, paths, release-group tags, backups, and downloaded images stay in gitignored `config.toml`, `.env`, `backups/`, and `media/`.

## Repository Layout

```text
jellyfin-episode-fixer/
├── .gitignore
├── pyproject.toml                 # Packaging, CLI entrypoint, Ruff config (0 runtime deps)
├── config.example.toml            # Generic config template (copy to config.toml)
├── .env.example                   # Secret env var template (optional)
├── .github/workflows/ci.yml       # Syntax compile + Ruff lint CI
├── src/jellyfin_episode_fixer/    # Core package (config, matching, images, nfo, transport, jellyfin_api, cli)
├── scripts/
│   ├── sync_jellyfin_thumbnails.py  # Backward-compatible CLI wrapper
│   └── README.md                    # Full CLI reference
├── docs/
│   ├── jellyfin-workflow.md       # End-to-end Fandom -> local -> NAS/Jellyfin guide
│   └── shows/
│       └── paw-patrol.md          # PAW Patrol Fandom download notes
└── .agents/skills/
    ├── paw-patrol-thumbnails/     # PAW Patrol preset skill
    └── fandom-tv-thumbnails/      # Generic multi-show Fandom skill
```

## Prerequisites

- **Python 3.11+** (or `uv`) — standard library only (zero runtime dependencies).
- **OpenSSH** (`ssh` and `scp`) in `PATH` (not needed when using `transport = "local"`).

## Quickstart

1. Copy the config template and adjust it for your environment (`config.toml` is gitignored):

   ```powershell
   Copy-Item config.example.toml config.toml
   ```

2. Configure auth via SSH keys and/or environment variables (secrets never belong in `config.toml`):

   ```powershell
   $env:JELLYFIN_API_KEY = "your_jellyfin_api_key"   # Recommended over username/password
   $env:NAS_SSH_KEY = "$HOME/.ssh/id_ed25519"        # Or leave unset to use ssh-agent / prompt
   ```

3. Place downloaded episode visuals under `media/<Show>/Season <N>/` (or `Specials/`), then audit and apply:

   ```powershell
   # Read-only season plan/audit (single connection)
   uv run --no-project scripts/sync_jellyfin_thumbnails.py plan --show "Paw Patrol" --season 10

   # Dry-run apply across matched episodes (snapshot-safe NFO auto-fix)
   uv run --no-project scripts/sync_jellyfin_thumbnails.py apply --show "Paw Patrol" --season 10 --auto-fix-nfo --dry-run

   # Live interactive apply (prompts per episode; add --yes to auto-confirm safe matches)
   uv run --no-project scripts/sync_jellyfin_thumbnails.py apply --show "Paw Patrol" --season 10 --auto-fix-nfo

   # Single-episode mode remains fully supported
   uv run --no-project scripts/sync_jellyfin_thumbnails.py --show "Paw Patrol" --season 10 --episode 36 --inspect
   uv run --no-project scripts/sync_jellyfin_thumbnails.py --image "media/Paw Patrol/Season 10/20A_Pups_vs_the_Hum-Flectors__28HQ_29.webp" --auto-fix-nfo
   ```

If installed as a package (`uv tool install .` or `pip install -e .`), you can also invoke `jellyfin-episode-fixer` directly. Configuration precedence is **CLI flags > environment variables > `config.toml`**.

## Documentation

- [End-to-End Jellyfin Workflow](docs/jellyfin-workflow.md)
- [CLI Reference (`scripts/README.md`)](scripts/README.md)
- [PAW Patrol Download Guide](docs/shows/paw-patrol.md)
- [PAW Patrol Agent Skill](.agents/skills/paw-patrol-thumbnails/SKILL.md)
- [Generic Fandom Agent Skill](.agents/skills/fandom-tv-thumbnails/SKILL.md)
