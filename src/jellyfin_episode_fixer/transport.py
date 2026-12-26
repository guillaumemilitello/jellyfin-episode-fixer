"""Pluggable storage backends: Synology legacy SCP, standard SCP, and local filesystem."""

from __future__ import annotations

import getpass
import os
import posixpath
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Protocol

from .config import AppConfig
from .images import IMAGE_EXTS
from .models import EpisodeRecord
from .nfo import populate_episode_from_nfo

VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts"}


class StorageBackend(Protocol):
    """Common storage operations shared across SSH/SCP and local filesystem modes."""

    def load_episodes(self, target_dir: str) -> list[EpisodeRecord]: ...

    def update_episode(
        self,
        target_dir: str,
        rec: EpisodeRecord,
        image_path: Path | None,
        nfo_bytes: bytes | None,
    ) -> None: ...

    def close(self) -> None: ...


def create_askpass_script(password: str) -> Path:
    """Create a temporary SSH_ASKPASS helper for non-interactive ssh/scp."""
    if os.name == "nt":
        escaped = password.replace("^", "^^").replace("%", "%%")
        for ch in ("&", "|", "<", ">", "(", ")"):
            escaped = escaped.replace(ch, f"^{ch}")
        fd, path = tempfile.mkstemp(suffix=".cmd", prefix="askpass_")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"@echo off\nsetlocal DisableDelayedExpansion\necho {escaped}\n")
        return Path(path)

    fd, path = tempfile.mkstemp(suffix=".sh", prefix="askpass_")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(password)}\n")
    os.chmod(path, 0o700)
    return Path(path)


def _decode_utf8(data: bytes | None) -> str:
    return data.decode("utf-8", errors="replace") if data else ""


def _is_auth_failure(stderr_text: str) -> bool:
    lowered = stderr_text.lower()
    return "permission denied" in lowered or "authentication failed" in lowered


class SshScpBackend:
    """SSH/SCP backend supporting key/agent auth, password fallback, and Synology ACL preservation."""

    def __init__(
        self,
        host: str,
        user: str,
        *,
        legacy_scp: bool,
        preserve_thumb_acl: bool,
        auth_mode: str = "auto",
        password: str | None = None,
        ssh_key: str | None = None,
    ) -> None:
        self.host = host
        self.user = user
        self.legacy_scp = legacy_scp
        self.preserve_thumb_acl = preserve_thumb_acl
        self.auth_mode = auth_mode
        self._password = password
        self.ssh_key = str(Path(ssh_key).expanduser()) if ssh_key else None
        self._askpass_path: Path | None = None

        if self.auth_mode == "password" or (self.auth_mode == "auto" and self._password):
            self._ensure_askpass()

    def _ensure_askpass(self) -> None:
        if self._askpass_path is not None:
            return
        pw = self._password or getpass.getpass(f"SSH password for {self.user}@{self.host}: ")
        self._password = pw
        self._askpass_path = create_askpass_script(pw)

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        if self._askpass_path is not None:
            env["SSH_ASKPASS"] = str(self._askpass_path)
            env["SSH_ASKPASS_REQUIRE"] = "force"
            env["DISPLAY"] = "dummy"
        return env

    def _ssh_opts(self, *, batch_mode: bool = False) -> list[str]:
        opts = ["-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10"]
        if self.ssh_key:
            opts.extend(["-i", self.ssh_key])
        if batch_mode:
            opts.extend(["-o", "BatchMode=yes"])
        return opts

    def _run_ssh(self, remote_cmd: str, stdin_text: str | None = None) -> str:
        # In `auto` mode without a password/askpass yet, try BatchMode (SSH key / agent) first
        try_batch = self.auth_mode == "key" or (self.auth_mode == "auto" and self._askpass_path is None)
        stdin_bytes = stdin_text.replace("\r\n", "\n").encode("utf-8") if stdin_text is not None else None

        cmd = ["ssh", *self._ssh_opts(batch_mode=try_batch), f"{self.user}@{self.host}", remote_cmd]
        res = subprocess.run(cmd, env=self._build_env(), input=stdin_bytes, capture_output=True)
        stdout_str = _decode_utf8(res.stdout)
        stderr_str = _decode_utf8(res.stderr)

        if res.returncode != 0 and try_batch and self.auth_mode == "auto" and _is_auth_failure(stderr_str):
            self._ensure_askpass()
            cmd_pw = ["ssh", *self._ssh_opts(batch_mode=False), f"{self.user}@{self.host}", remote_cmd]
            res = subprocess.run(cmd_pw, env=self._build_env(), input=stdin_bytes, capture_output=True)
            stdout_str = _decode_utf8(res.stdout)
            stderr_str = _decode_utf8(res.stderr)

        if res.returncode != 0:
            raise RuntimeError(f"SSH failed ({res.returncode}): {stderr_str.strip()}")
        return stdout_str

    def _run_scp(self, local_path: Path, remote_path: str) -> None:
        scp_cmd = ["scp"]
        if self.legacy_scp:
            scp_cmd.append("-O")
        scp_cmd.extend(self._ssh_opts(batch_mode=(self.auth_mode == "key")))
        scp_cmd.extend([str(local_path), f"{self.user}@{self.host}:{remote_path}"])
        res = subprocess.run(scp_cmd, env=self._build_env(), capture_output=True)
        if res.returncode != 0:
            stderr_str = _decode_utf8(res.stderr)
            raise RuntimeError(f"SCP upload failed ({res.returncode}): {stderr_str.strip()}")

    def load_episodes(self, target_dir: str) -> list[EpisodeRecord]:
        file_marker = "===DIR_LIST_END==="
        nfo_marker = "===NFO_BOUNDARY==="
        q_dir = shlex.quote(target_dir)
        script = (
            f"if [ ! -d {q_dir} ]; then echo 'ERR_NO_DIR' >&2; exit 2; fi\n"
            f"ls -1 {q_dir}\n"
            f'echo "{file_marker}"\n'
            f"for f in {q_dir}/*.nfo; do\n"
            f'  [ -f "$f" ] || continue\n'
            f'  b=$(basename "$f")\n'
            f'  [ "$b" = "season.nfo" ] && continue\n'
            f'  echo "{nfo_marker}$b"\n'
            f'  cat "$f"\n'
            f'  echo ""\n'
            f"done\n"
        )
        out = self._run_ssh("bash -s", stdin_text=script)
        listing_part, _, nfos_part = out.partition(file_marker)

        all_files = [line.strip() for line in listing_part.splitlines() if line.strip()]
        videos = sorted(f for f in all_files if PurePosixPath(f).suffix.lower() in VIDEO_EXTS)
        thumbs_by_stem: dict[str, list[str]] = {}
        for f in all_files:
            p = PurePosixPath(f)
            if p.suffix.lower() in IMAGE_EXTS and p.stem.endswith("-thumb"):
                base_stem = p.stem[: -len("-thumb")]
                thumbs_by_stem.setdefault(base_stem, []).append(f)

        nfos_by_name: dict[str, str] = {}
        for chunk in nfos_part.split(nfo_marker):
            chunk = chunk.lstrip("\r\n")
            if not chunk:
                continue
            name, _, xml_body = chunk.partition("\n")
            nfos_by_name[name.strip()] = xml_body.rstrip("\r\n")

        records: list[EpisodeRecord] = []
        for v in videos:
            stem = PurePosixPath(v).stem
            nfo_name = f"{stem}.nfo" if f"{stem}.nfo" in nfos_by_name else None
            rec = EpisodeRecord(
                video_name=v,
                thumbs=sorted(thumbs_by_stem.get(stem, [])),
                nfo_name=nfo_name,
                nfo_xml=None,
            )
            if nfo_name:
                populate_episode_from_nfo(rec, nfos_by_name[nfo_name])
            records.append(rec)
        return records

    def update_episode(
        self,
        target_dir: str,
        rec: EpisodeRecord,
        image_path: Path | None,
        nfo_bytes: bytes | None,
    ) -> None:
        pid_tag = os.getpid()
        bash_lines: list[str] = ["set -e"]

        if image_path is not None:
            ext = image_path.suffix.lower()
            remote_tmp_img = f"/tmp/jellyfin_fixer_{pid_tag}_img{ext}"
            self._run_scp(image_path, remote_tmp_img)

            target_thumb_name = f"{rec.stem}-thumb{ext}"
            target_thumb = posixpath.join(target_dir, target_thumb_name)

            for other_ext in IMAGE_EXTS:
                if other_ext != ext:
                    stale = posixpath.join(target_dir, f"{rec.stem}-thumb{other_ext}")
                    bash_lines.append(f"rm -f {shlex.quote(stale)}")

            if self.preserve_thumb_acl and target_thumb_name in rec.thumbs:
                # Overwrite existing thumbnail in-place to preserve Synology ACLs (+) and inode
                bash_lines.append(f"cat {shlex.quote(remote_tmp_img)} > {shlex.quote(target_thumb)}")
                bash_lines.append(f"rm -f {shlex.quote(remote_tmp_img)}")
            else:
                bash_lines.append(f"chmod 644 {shlex.quote(remote_tmp_img)}")
                bash_lines.append(f"mv -f {shlex.quote(remote_tmp_img)} {shlex.quote(target_thumb)}")

        if nfo_bytes is not None and rec.nfo_name is not None:
            with tempfile.TemporaryDirectory() as tmpdir:
                local_nfo = Path(tmpdir) / rec.nfo_name
                local_nfo.write_bytes(nfo_bytes)
                remote_tmp_nfo = f"/tmp/jellyfin_fixer_{pid_tag}.nfo"
                self._run_scp(local_nfo, remote_tmp_nfo)

            target_nfo = posixpath.join(target_dir, rec.nfo_name)
            # Overwrite in-place via `cat >` to preserve Synology ACLs (+) and ownership
            bash_lines.append(f"cat {shlex.quote(remote_tmp_nfo)} > {shlex.quote(target_nfo)}")
            bash_lines.append(f"rm -f {shlex.quote(remote_tmp_nfo)}")

        if len(bash_lines) > 1:
            self._run_ssh("bash -s", stdin_text="\n".join(bash_lines) + "\n")

    def close(self) -> None:
        if self._askpass_path is not None and self._askpass_path.exists():
            self._askpass_path.unlink()
            self._askpass_path = None


class LocalBackend:
    """Direct local/SMB/NFS filesystem backend (no SSH/SCP required)."""

    def __init__(self, *, preserve_thumb_acl: bool = True) -> None:
        self.preserve_thumb_acl = preserve_thumb_acl

    def load_episodes(self, target_dir: str) -> list[EpisodeRecord]:
        season_path = Path(target_dir)
        if not season_path.is_dir():
            raise RuntimeError(f"Local season folder not found: {season_path}")

        all_files = sorted(p for p in season_path.iterdir() if p.is_file())
        videos = [p for p in all_files if p.suffix.lower() in VIDEO_EXTS]

        thumbs_by_stem: dict[str, list[str]] = {}
        nfos_by_name: dict[str, Path] = {}
        for p in all_files:
            ext = p.suffix.lower()
            if ext in IMAGE_EXTS and p.stem.endswith("-thumb"):
                base_stem = p.stem[: -len("-thumb")]
                thumbs_by_stem.setdefault(base_stem, []).append(p.name)
            elif ext == ".nfo" and p.name.lower() != "season.nfo":
                nfos_by_name[p.name] = p

        records: list[EpisodeRecord] = []
        for v in videos:
            nfo_name = f"{v.stem}.nfo" if f"{v.stem}.nfo" in nfos_by_name else None
            rec = EpisodeRecord(
                video_name=v.name,
                thumbs=sorted(thumbs_by_stem.get(v.stem, [])),
                nfo_name=nfo_name,
                nfo_xml=None,
            )
            if nfo_name:
                raw_bytes = nfos_by_name[nfo_name].read_bytes()
                populate_episode_from_nfo(rec, raw_bytes.decode("utf-8", errors="replace"))
            records.append(rec)
        return records

    def update_episode(
        self,
        target_dir: str,
        rec: EpisodeRecord,
        image_path: Path | None,
        nfo_bytes: bytes | None,
    ) -> None:
        season_path = Path(target_dir)

        if image_path is not None:
            ext = image_path.suffix.lower()
            target_thumb = season_path / f"{rec.stem}-thumb{ext}"
            for other_ext in IMAGE_EXTS:
                if other_ext != ext:
                    stale = season_path / f"{rec.stem}-thumb{other_ext}"
                    if stale.exists():
                        stale.unlink()

            if self.preserve_thumb_acl and target_thumb.exists():
                with target_thumb.open("r+b") as dst:
                    dst.write(image_path.read_bytes())
                    dst.truncate()
            else:
                shutil.copyfile(image_path, target_thumb)

        if nfo_bytes is not None and rec.nfo_name is not None:
            target_nfo = season_path / rec.nfo_name
            if target_nfo.exists():
                with target_nfo.open("r+b") as dst:
                    dst.write(nfo_bytes)
                    dst.truncate()
            else:
                target_nfo.write_bytes(nfo_bytes)

    def close(self) -> None:
        return None


def create_storage_backend(cfg: AppConfig) -> StorageBackend:
    """Instantiate the configured storage backend."""
    if cfg.transport == "local":
        return LocalBackend(preserve_thumb_acl=cfg.preserve_thumb_acl)
    if not cfg.host or not cfg.user:
        raise ValueError(
            "Missing required SSH settings: --host / NAS_HOST / [nas].host and --user / NAS_USER / [nas].user "
            "(or set transport = 'local' for direct filesystem/SMB/NFS access)."
        )
    return SshScpBackend(
        host=cfg.host,
        user=cfg.user,
        legacy_scp=(cfg.transport == "scp-legacy"),
        preserve_thumb_acl=cfg.preserve_thumb_acl,
        auth_mode=cfg.auth_mode,
        password=cfg.password,
        ssh_key=cfg.ssh_key,
    )
