#!/usr/bin/env python3
"""Declarative bootstrap script for the Codespaces cloud workstation.

Reads `config.toml` from the repository root and converges:
  - Secret file hydration & startup reminders from Codespaces User Secrets
  - Git / GitHub CLI authentication and repository cloning
  - Latest `github.com/thooton/oak_public` Linux release installation
  - Private Oak plugins (from a private release) and the command center connection
  - Optional extra APT packages & Antigravity CLI updates
  - Fluxbox desktop menu (Firefox, Google Antigravity, Oak, Terminal)
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config.toml"
MANAGED_RC_START = "# >>> codespaces-workstation >>>"
MANAGED_RC_END = "# <<< codespaces-workstation <<<"
ANTIGRAVITY_SECRET_ENV = "ANTIGRAVITY_KEYRING_JSON"


def log(msg: str) -> None:
    print(f"[bootstrap] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[bootstrap] WARNING: {msg}", file=sys.stderr, flush=True)


def expand_path(raw: str) -> Path:
    return Path(os.path.expandvars(raw)).expanduser()


def run(
    cmd: list[str],
    *,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    check: bool = True,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str] | None:
    if dry_run:
        log(f"[dry-run] Would run: {' '.join(cmd)}")
        return None
    return subprocess.run(
        cmd,
        env=env,
        cwd=str(cwd) if cwd else None,
        check=check,
        text=True,
        capture_output=capture_output,
    )


def resolve_github_token(github_cfg: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return (token_value, env_var_name) using configured token_env then fallbacks."""
    candidates: list[str] = []
    token_env = github_cfg.get("token_env")
    if isinstance(token_env, str) and token_env.strip():
        candidates.append(token_env.strip())
    for fallback in ("GH_TOKEN", "GITHUB_TOKEN"):
        if fallback not in candidates:
            candidates.append(fallback)
    for name in candidates:
        value = os.environ.get(name, "").strip()
        if value:
            return value, name
    return None, None


def update_managed_rc_block(rc_path: Path, lines: list[str], *, dry_run: bool) -> None:
    block = "\n".join([MANAGED_RC_START, *lines, MANAGED_RC_END]) + "\n"
    if dry_run:
        log(f"[dry-run] Would update managed block in {rc_path}")
        return

    existing = rc_path.read_text(encoding="utf-8") if rc_path.exists() else ""
    if MANAGED_RC_START in existing and MANAGED_RC_END in existing:
        before, rest = existing.split(MANAGED_RC_START, 1)
        _, after = rest.split(MANAGED_RC_END, 1)
        updated = before.rstrip("\n") + ("\n\n" if before.strip() else "") + block + after.lstrip("\n")
    else:
        sep = "\n\n" if existing.strip() else ""
        updated = existing.rstrip("\n") + sep + block

    rc_path.parent.mkdir(parents=True, exist_ok=True)
    rc_path.write_text(updated, encoding="utf-8")


def write_secret_file(
    target: Path,
    content: bytes,
    mode_str: str,
    *,
    dry_run: bool,
) -> None:
    mode = int(mode_str, 8)
    if dry_run:
        log(f"[dry-run] Would write secret file {target} (mode {oct(mode)})")
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.name == ".ssh":
        os.chmod(target.parent, 0o700)

    fd, tmp_name = tempfile.mkstemp(prefix=".secret-", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def hydrate_secrets(cfg: dict[str, Any], *, dry_run: bool) -> None:
    secrets_cfg = cfg.get("secrets", {})
    expected = secrets_cfg.get("expected_env", [])
    present: list[str] = []
    missing: list[str] = []
    for var_name in expected:
        if os.environ.get(var_name, "").strip():
            present.append(var_name)
        else:
            missing.append(var_name)

    if present:
        log(f"Loaded Codespaces secrets: {', '.join(present)}")
    if missing:
        warn(
            "Missing expected Codespaces User Secrets: "
            + ", ".join(missing)
            + " (configure them at https://github.com/settings/codespaces)"
        )

    for entry in secrets_cfg.get("files", []):
        env_name = entry.get("env", "").strip()
        raw_path = entry.get("path", "").strip()
        if not env_name or not raw_path:
            warn(f"Skipping malformed [[secrets.files]] entry: {entry}")
            continue
        raw_value = os.environ.get(env_name)
        if not raw_value:
            warn(f"Secret env var '{env_name}' is unset; skipping {raw_path}")
            continue

        encoding = entry.get("encoding", "plain").lower()
        mode_str = str(entry.get("mode", "0600"))
        template = entry.get("template")
        target = expand_path(raw_path)

        if encoding == "base64":
            data = base64.b64decode(raw_value.strip())
        elif encoding == "plain":
            rendered = template.format(value=raw_value) if template else raw_value
            data = rendered.encode("utf-8")
        else:
            warn(f"Unsupported encoding '{encoding}' for {raw_path}; expected 'plain' or 'base64'")
            continue

        write_secret_file(target, data, mode_str, dry_run=dry_run)
        log(f"Hydrated {target} from env var '{env_name}'")


def configure_shell_and_git(cfg: dict[str, Any], *, dry_run: bool) -> None:
    github_cfg = cfg.get("github", {})
    desktop_cfg = cfg.get("desktop", {})
    token_env = github_cfg.get("token_env", "").strip()
    default_browser = desktop_cfg.get("default_browser", "firefox").strip() or "firefox"

    rc_lines = [
        'export PATH="$HOME/.local/bin:$PATH"',
        f'export BROWSER="${{BROWSER:-{default_browser}}}"',
    ]
    if token_env and token_env != "GH_TOKEN":
        # Reference env var name dynamically so the secret value is never written to disk.
        rc_lines.append(f'if [ -n "${{{token_env}:-}}" ]; then export GH_TOKEN="${token_env}"; fi')

    for rc_file in (Path.home() / ".bashrc", Path.home() / ".profile"):
        update_managed_rc_block(rc_file, rc_lines, dry_run=dry_run)

    git_name = github_cfg.get("git_name")
    git_email = github_cfg.get("git_email")
    if git_name:
        run(["git", "config", "--global", "user.name", str(git_name)], dry_run=dry_run)
    if git_email:
        run(["git", "config", "--global", "user.email", str(git_email)], dry_run=dry_run)

    token, token_source = resolve_github_token(github_cfg)
    if shutil.which("gh"):
        gh_env = os.environ.copy()
        if token:
            gh_env["GH_TOKEN"] = token
        log(
            "Configuring GitHub CLI git credential helper"
            + (f" (using {token_source})" if token_source else "")
        )
        run(["gh", "auth", "setup-git"], dry_run=dry_run, env=gh_env, check=False)


def install_extra_apt_packages(cfg: dict[str, Any], *, dry_run: bool) -> None:
    packages = [str(p).strip() for p in cfg.get("packages", {}).get("apt", []) if str(p).strip()]
    if not packages:
        return
    log(f"Installing extra APT packages: {', '.join(packages)}")
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    run(["sudo", "apt-get", "update"], dry_run=dry_run, env=env)
    run(["sudo", "apt-get", "install", "-y", "--no-install-recommends", *packages], dry_run=dry_run, env=env)


def fetch_json(url: str, token: str | None = None) -> dict[str, Any]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "codespaces-workstation-bootstrap",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if token and exc.code in (401, 403):
            return fetch_json(url, token=None)
        raise


def download_file(url: str, dest: Path, token: str | None = None) -> None:
    headers = {"User-Agent": "codespaces-workstation-bootstrap"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, dest.open("wb") as out:
            shutil.copyfileobj(resp, out)
    except urllib.error.HTTPError as exc:
        if token and exc.code in (401, 403):
            download_file(url, dest, token=None)
            return
        raise


def verify_sha256(file_path: Path, sha_file_path: Path) -> None:
    expected_line = sha_file_path.read_text(encoding="utf-8").strip().splitlines()[0]
    expected_hash = expected_line.split()[0].lower()
    digest = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    actual_hash = digest.hexdigest().lower()
    if actual_hash != expected_hash:
        raise ValueError(f"SHA-256 mismatch for {file_path.name}: expected {expected_hash}, got {actual_hash}")


def ensure_latest_oak(cfg: dict[str, Any], *, stage: str, dry_run: bool) -> None:
    oak_cfg = cfg.get("oak", {})
    repo = oak_cfg.get("repo", "thooton/oak_public").strip()
    if not repo:
        return
    if stage == "start" and not oak_cfg.get("update_on_start", True):
        return

    install_dir = expand_path(oak_cfg.get("install_dir", "~/.local/share/oak"))
    version_file = install_dir / ".version"
    installed_tag = version_file.read_text(encoding="utf-8").strip() if version_file.exists() else None
    token, _ = resolve_github_token(cfg.get("github", {}))

    try:
        release = fetch_json(f"https://api.github.com/repos/{repo}/releases/latest", token=token)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        warn(f"Could not check latest release for {repo}: {exc}")
        return

    latest_tag = str(release.get("tag_name", "")).strip()
    if not latest_tag:
        warn(f"Latest release for {repo} did not include a tag_name")
        return

    if installed_tag == latest_tag and (install_dir / "oak").exists():
        log(f"oak ({repo}) is already up to date at {latest_tag}")
        return

    log(f"Updating oak ({repo}): {installed_tag or 'none'} -> {latest_tag}")
    if dry_run:
        log(f"[dry-run] Would download and install {repo}@{latest_tag} into {install_dir}")
        return

    tar_url = f"https://github.com/{repo}/releases/download/{latest_tag}/oak-linux-x86_64.tar.gz"
    sha_url = f"{tar_url}.sha256"

    with tempfile.TemporaryDirectory(prefix="oak-install-") as tmp:
        tmp_dir = Path(tmp)
        tar_path = tmp_dir / "oak-linux-x86_64.tar.gz"
        sha_path = tmp_dir / "oak-linux-x86_64.tar.gz.sha256"

        download_file(tar_url, tar_path, token=token)
        download_file(sha_url, sha_path, token=token)
        verify_sha256(tar_path, sha_path)

        stage_dir = tmp_dir / "extracted"
        stage_dir.mkdir()
        with tarfile.open(tar_path, "r:gz") as tf:
            members = tf.getmembers()
            # Strip the single top-level directory (e.g., oak-linux-x86_64/)
            stripped = []
            for m in members:
                parts = Path(m.name).parts
                if len(parts) <= 1:
                    continue
                m.name = str(Path(*parts[1:]))
                stripped.append(m)
            tf.extractall(stage_dir, members=stripped, filter="data")

        if install_dir.exists():
            shutil.rmtree(install_dir)
        install_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(stage_dir), str(install_dir))

    installer = install_dir / "install.sh"
    if installer.exists():
        installer.chmod(installer.stat().st_mode | stat.S_IXUSR)
        run([str(installer)], dry_run=dry_run)
    else:
        local_bin = Path.home() / ".local/bin"
        local_bin.mkdir(parents=True, exist_ok=True)
        oak_bin = local_bin / "oak"
        oak_bin.unlink(missing_ok=True)
        oak_bin.symlink_to(install_dir / "oak")

    version_file.write_text(f"{latest_tag}\n", encoding="utf-8")
    sync_oak_panel_launcher(dry_run=dry_run)
    log(f"Installed oak {latest_tag} into {install_dir}")


def oak_config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (Path(base) if base else Path.home() / ".config") / "oak"


class _StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """Drop Authorization when GitHub redirects an asset to its storage host (which rejects it)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            new.remove_header("Authorization")
        return new


def download_release_asset(asset_api_url: str, dest: Path, token: str | None) -> None:
    headers = {"Accept": "application/octet-stream", "User-Agent": "codespaces-workstation-bootstrap"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(_StripAuthOnRedirect)
    with opener.open(urllib.request.Request(asset_api_url, headers=headers), timeout=120) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def ensure_oak_plugins(cfg: dict[str, Any], *, stage: str, dry_run: bool) -> None:
    """Install the configured private Oak plugins from a GitHub release (Linux .so builds)."""
    plugins_cfg = cfg.get("oak", {}).get("plugins", {})
    repo = str(plugins_cfg.get("repo", "")).strip()
    names = [str(n).strip() for n in plugins_cfg.get("names", []) if str(n).strip()]
    if not repo or not names:
        return
    if stage == "start" and not plugins_cfg.get("update_on_start", True):
        return
    tag = str(plugins_cfg.get("tag", "plugins-latest")).strip()

    github_cfg = dict(cfg.get("github", {}))
    if str(plugins_cfg.get("token_env", "")).strip():
        github_cfg["token_env"] = str(plugins_cfg["token_env"]).strip()
    token, token_source = resolve_github_token(github_cfg)

    try:
        release = fetch_json(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", token=token)
    except urllib.error.HTTPError as exc:
        hint = "" if exc.code != 404 else (
            f" ({token_source or 'no token'} can't see {repo}; set a classic PAT with `repo` scope as "
            f"{plugins_cfg.get('token_env') or github_cfg.get('token_env') or 'GH_TOKEN'})"
        )
        warn(f"Could not read release {repo}@{tag}: HTTP {exc.code}{hint}; skipping Oak plugins")
        return
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        warn(f"Could not read release {repo}@{tag}: {exc}; skipping Oak plugins")
        return

    assets = {a.get("name"): a.get("url") for a in release.get("assets", []) if a.get("name") and a.get("url")}
    plugins_dir = oak_config_dir() / "plugins"
    if not dry_run:
        plugins_dir.mkdir(parents=True, exist_ok=True)

    for name in names:
        lib = f"liboak_plugin_{name}.so"
        if lib not in assets or f"{lib}.sha256" not in assets:
            warn(f"{repo}@{tag} has no {lib} (with .sha256); skipping")
            continue
        target = plugins_dir / lib
        if dry_run:
            log(f"[dry-run] Would install Oak plugin {lib} from {repo}@{tag} into {plugins_dir}")
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="oak-plugin-") as tmp:
                sha_path = Path(tmp) / f"{lib}.sha256"
                download_release_asset(assets[f"{lib}.sha256"], sha_path, token)
                expected = sha_path.read_text(encoding="utf-8").split()[0].lower()
                if target.exists() and sha256_of(target) == expected:
                    log(f"Oak plugin {name} is up to date")
                    continue
                # Download beside the target so the final rename is atomic (Oak may be running).
                fd, part_name = tempfile.mkstemp(prefix=f".{lib}.", dir=str(plugins_dir))
                os.close(fd)
                part = Path(part_name)
                try:
                    download_release_asset(assets[lib], part, token)
                    actual = sha256_of(part)
                    if actual != expected:
                        raise ValueError(f"SHA-256 mismatch: expected {expected}, got {actual}")
                    part.chmod(0o755)
                    os.replace(part, target)
                finally:
                    part.unlink(missing_ok=True)
            log(f"Installed Oak plugin {name} from {repo}@{tag}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError) as exc:
            warn(f"Could not install Oak plugin {name}: {exc}")


def configure_oak_command_center(cfg: dict[str, Any], *, dry_run: bool) -> None:
    """Write Oak's command center connection (~/.config/oak/command.json) from a Codespaces secret."""
    cc_cfg = cfg.get("oak", {}).get("command_center", {})
    token_env = str(cc_cfg.get("token_env", "")).strip()
    if not token_env:
        return
    token = os.environ.get(token_env, "").strip()
    if not token:
        log(f"{token_env} is unset; leaving Oak's command center connection as it is")
        return

    url_env = str(cc_cfg.get("url_env", "")).strip()
    url = (os.environ.get(url_env, "").strip() if url_env else "") or str(cc_cfg.get("url", "")).strip()
    if not url.startswith("https://"):
        warn(f"Command center URL must start with https:// (got {url!r}); not connecting Oak")
        return

    target = oak_config_dir() / "command.json"
    try:
        current = json.loads(target.read_text(encoding="utf-8")) if target.exists() else None
    except (OSError, ValueError):
        current = None
    wanted = {"url": url, "token": token}
    if isinstance(current, dict) and {k: current.get(k) for k in wanted} == wanted:
        log("Oak command center connection is up to date")
        return
    # Keep any other keys Oak may have stored alongside.
    merged = {**(current if isinstance(current, dict) else {}), **wanted}
    write_secret_file(target, (json.dumps(merged, indent=2) + "\n").encode("utf-8"), "0600", dry_run=dry_run)
    log(f"Connected Oak to the command center at {url} (from {token_env})")


def sync_repositories(cfg: dict[str, Any], *, stage: str, dry_run: bool) -> None:
    github_cfg = cfg.get("github", {})
    default_user = str(github_cfg.get("user", "thooton")).strip()
    clone_dir = expand_path(str(github_cfg.get("clone_dir", "/workspaces/repos")))
    repos = github_cfg.get("repos", [])
    pull_on_start = bool(github_cfg.get("pull_on_start", False))

    if not repos:
        return

    token, _ = resolve_github_token(github_cfg)
    git_env = os.environ.copy()
    if token:
        git_env["GH_TOKEN"] = token

    if not dry_run:
        clone_dir.mkdir(parents=True, exist_ok=True)

    for raw_repo in repos:
        spec = str(raw_repo).strip()
        if not spec:
            continue
        full_name = spec if "/" in spec else f"{default_user}/{spec}"
        repo_name = full_name.split("/", 1)[1]
        dest = clone_dir / repo_name

        if dest.exists():
            if stage in ("start", "all") and pull_on_start:
                status = run(
                    ["git", "status", "--porcelain"],
                    dry_run=dry_run,
                    cwd=dest,
                    capture_output=True,
                )
                if dry_run or (status is not None and not status.stdout.strip()):
                    log(f"Pulling latest for {full_name} in {dest}")
                    run(["git", "pull", "--ff-only"], dry_run=dry_run, env=git_env, cwd=dest, check=False)
                else:
                    log(f"Skipping pull for {full_name} (uncommitted changes in {dest})")
            else:
                log(f"Repo already present: {full_name} ({dest})")
            continue

        log(f"Cloning {full_name} into {dest}")
        if shutil.which("gh"):
            res = run(["gh", "repo", "clone", full_name, str(dest)], dry_run=dry_run, env=git_env, check=False)
            if not dry_run and res is not None and res.returncode != 0:
                warn(f"Failed to clone {full_name} via gh (exit {res.returncode}); check token permissions.")
        else:
            url = f"https://github.com/{full_name}.git"
            res = run(["git", "clone", url, str(dest)], dry_run=dry_run, env=git_env, check=False)
            if not dry_run and res is not None and res.returncode != 0:
                warn(f"Failed to clone {full_name} via git (exit {res.returncode}).")


def seed_antigravity_keyring(raw: str | None, *, dry_run: bool) -> None:
    if not raw or not raw.strip():
        log(f"{ANTIGRAVITY_SECRET_ENV} is not set; skipping automatic Antigravity sign-in.")
        return

    payload = raw.strip()
    try:
        entry = json.loads(payload)
    except (ValueError, RecursionError):
        entry = None
    token = entry.get("token") if isinstance(entry, dict) else None
    if not isinstance(token, dict) or not all(
        isinstance(token.get(key), str) and token[key]
        for key in ("access_token", "refresh_token")
    ):
        warn(f"{ANTIGRAVITY_SECRET_ENV} must contain the full Antigravity keyring JSON; skipping import.")
        return

    home = Path.home()
    # Inside containers (e.g. Codespaces where /.dockerenv exists), Antigravity's
    # composite_token_storage switches from the OS keyring to file-based token storage:
    #   - Antigravity Desktop App (language_server): ~/.gemini/jetski-standalone-oauth-token
    #   - Antigravity CLI (agy):                     ~/.gemini/antigravity-cli/antigravity-oauth-token
    token_files = (
        home / ".gemini/jetski-standalone-oauth-token",
        home / ".gemini/antigravity-cli/antigravity-oauth-token",
    )
    seed_hash_path = home / ".cache/antigravity-keyring/seed.sha256"
    new_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    prev_hash = seed_hash_path.read_text(encoding="utf-8").strip() if seed_hash_path.exists() else None
    secret_rotated = prev_hash is not None and prev_hash != new_hash

    if dry_run:
        log("[dry-run] Would seed Antigravity token files and OS keyring from the Codespaces user secret")
        return

    payload_bytes = (payload + "\n").encode("utf-8")
    seeded_files: list[str] = []
    for target in token_files:
        if secret_rotated or not target.exists() or target.stat().st_size == 0:
            write_secret_file(target, payload_bytes, "0600", dry_run=False)
            seeded_files.append(str(target))
    if seeded_files:
        log(f"Seeded Antigravity file token storage ({len(seeded_files)} file(s))")
    else:
        log("Antigravity file token storage is already populated")

    # Also seed the in-memory OS Secret Service for any non-container keyring lookups.
    seed_cmd = ["with-antigravity-keyring", "--seed"]
    if secret_rotated:
        seed_cmd.append("--force")
    try:
        subprocess.run(
            seed_cmd,
            input=payload,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=20,
        )
        log("Antigravity OS keyring is ready")
    except FileNotFoundError:
        warn("Antigravity keyring helper is missing; file token storage is still ready.")
    except (OSError, subprocess.SubprocessError):
        warn("Could not seed the Antigravity OS keyring; file token storage is still ready.")

    write_secret_file(seed_hash_path, (new_hash + "\n").encode("utf-8"), "0600", dry_run=False)


def configure_antigravity(cfg: dict[str, Any], *, stage: str, dry_run: bool) -> None:
    ag_cfg = cfg.get("antigravity", {})
    auth_mode = str(ag_cfg.get("auth_mode", "oauth")).strip().lower()

    if stage == "start" and ag_cfg.get("update_cli_on_start", False):
        log("Updating Antigravity CLI (agy)...")
        run(["bash", "-c", "curl -fsSL https://antigravity.google/cli/install.sh | bash"], dry_run=dry_run, check=False)

    # For OAuth mode, ensure no stale API-key-only provider override blocks OAuth login.
    if auth_mode == "oauth":
        cli_settings = Path.home() / ".gemini/antigravity-cli/settings.json"
        if cli_settings.exists():
            try:
                data = json.loads(cli_settings.read_text(encoding="utf-8"))
                if data.get("modelProvider") == "gemini":
                    log(f"Removing modelProvider='gemini' from {cli_settings} for OAuth mode")
                    if not dry_run:
                        data.pop("modelProvider", None)
                        cli_settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            except (json.JSONDecodeError, OSError) as exc:
                warn(f"Could not inspect {cli_settings}: {exc}")


def sync_oak_panel_launcher(*, dry_run: bool) -> None:
    """Keep the pinned XFCE panel launcher for Oak synced with oak's desktop entry."""
    oak_desktop = Path.home() / ".local/share/applications/oak.desktop"
    launcher_dir = Path.home() / ".config/xfce4/panel/launcher-5"
    if not oak_desktop.exists() or not launcher_dir.parent.exists():
        return
    if dry_run:
        log(f"[dry-run] Would sync {oak_desktop} to {launcher_dir / 'oak.desktop'}")
        return
    launcher_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(oak_desktop, launcher_dir / "oak.desktop")


def resolve_wallpaper_path(desktop_cfg: dict[str, Any]) -> Path | None:
    raw = str(desktop_cfg.get("wallpaper", "assets/wallpaper.png")).strip()
    if raw:
        candidate = expand_path(raw)
        if not candidate.is_absolute():
            candidate = REPO_ROOT / candidate
        if candidate.exists():
            return candidate
    system_default = Path("/usr/share/backgrounds/workstation-wallpaper.png")
    return system_default if system_default.exists() else None


def configure_desktop(cfg: dict[str, Any], *, force: bool, dry_run: bool) -> None:
    """Converge the modern dark XFCE4 desktop, wallpaper, and TigerVNC xstartup."""
    desktop_cfg = cfg.get("desktop", {})
    if not desktop_cfg.get("configure_desktop", True):
        return

    desktop_src = REPO_ROOT / "desktop"
    if not desktop_src.exists():
        return

    home = Path.home()
    xstartup_src = desktop_src / "xstartup"
    xstartup_dst = home / ".vnc/xstartup"
    if xstartup_src.exists() and (force or not xstartup_dst.exists()):
        if dry_run:
            log(f"[dry-run] Would install {xstartup_dst}")
        else:
            xstartup_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(xstartup_src, xstartup_dst)
            xstartup_dst.chmod(0o755)
            log(f"Updated TigerVNC xstartup at {xstartup_dst}")

    # Copy user-local wallpaper so custom config.toml wallpapers work without rebuilding the image.
    wallpaper_src = resolve_wallpaper_path(desktop_cfg)
    wallpaper_target: Path | None = None
    if wallpaper_src is not None:
        ext = wallpaper_src.suffix or ".png"
        user_bg = home / f".local/share/backgrounds/workstation-wallpaper{ext}"
        if dry_run:
            log(f"[dry-run] Would install wallpaper {wallpaper_src} -> {user_bg}")
            wallpaper_target = user_bg
        else:
            user_bg.parent.mkdir(parents=True, exist_ok=True)
            if wallpaper_src.resolve() != user_bg.resolve():
                shutil.copy2(wallpaper_src, user_bg)
            wallpaper_target = user_bg

    # Sync XFCE4 and GTK-3.0 config templates (on create/all, or if missing on start).
    for rel_src, dst_root in (
        (desktop_src / "xfce4", home / ".config/xfce4"),
        (desktop_src / "gtk-3.0", home / ".config/gtk-3.0"),
    ):
        if not rel_src.exists():
            continue
        for src_file in sorted(rel_src.rglob("*")):
            if not src_file.is_file():
                continue
            rel = src_file.relative_to(rel_src)
            dst_file = dst_root / rel
            if not force and dst_file.exists():
                continue
            if dry_run:
                log(f"[dry-run] Would write {dst_file}")
                continue
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            if rel.name == "xfce4-desktop.xml" and wallpaper_target is not None:
                text = src_file.read_text(encoding="utf-8").replace(
                    "/usr/share/backgrounds/workstation-wallpaper.png",
                    str(wallpaper_target),
                )
                dst_file.write_text(text, encoding="utf-8")
            else:
                shutil.copy2(src_file, dst_file)

    # Sync user-local custom application entries.
    apps_src = desktop_src / "applications"
    apps_dst = home / ".local/share/applications"
    if apps_src.exists() and force:
        if dry_run:
            log(f"[dry-run] Would sync custom desktop entries into {apps_dst}")
        else:
            apps_dst.mkdir(parents=True, exist_ok=True)
            for entry in sorted(apps_src.glob("*.desktop")):
                shutil.copy2(entry, apps_dst / entry.name)

    # Ensure pinned taskbar launchers exist.
    panel_launchers: list[tuple[str, list[Path], str]] = [
        (
            "launcher-3",
            [Path("/usr/share/applications/firefox.desktop")],
            "[Desktop Entry]\nType=Application\nName=Firefox\nExec=firefox %u\nIcon=firefox\nTerminal=false\n",
        ),
        (
            "launcher-4",
            [Path("/usr/share/applications/antigravity.desktop")],
            "[Desktop Entry]\nType=Application\nName=Google Antigravity\nExec=/usr/local/bin/antigravity %U\nIcon=applications-development\nTerminal=false\n",
        ),
        (
            "launcher-5",
            [home / ".local/share/applications/oak.desktop"],
            f"[Desktop Entry]\nType=Application\nName=Oak\nExec={home / '.local/bin/oak'}\nIcon=oak\nTerminal=false\n",
        ),
        (
            "launcher-6",
            [
                home / ".local/share/applications/workstation-terminal.desktop",
                Path("/usr/share/applications/workstation-terminal.desktop"),
            ],
            "[Desktop Entry]\nType=Application\nName=Terminal\nExec=xfce4-terminal --working-directory=/workspaces\nIcon=utilities-terminal\nTerminal=false\n",
        ),
        (
            "launcher-7",
            [Path("/usr/share/applications/thunar.desktop")],
            "[Desktop Entry]\nType=Application\nName=Files\nExec=thunar %F\nIcon=system-file-manager\nTerminal=false\n",
        ),
    ]
    panel_dir = home / ".config/xfce4/panel"
    for launcher_name, candidates, fallback in panel_launchers:
        item_name = {
            "launcher-3": "firefox.desktop",
            "launcher-4": "antigravity.desktop",
            "launcher-5": "oak.desktop",
            "launcher-6": "workstation-terminal.desktop",
            "launcher-7": "thunar.desktop",
        }[launcher_name]
        dst = panel_dir / launcher_name / item_name
        if not force and dst.exists():
            continue
        if dry_run:
            log(f"[dry-run] Would populate panel launcher {dst}")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        chosen = next((c for c in candidates if c.exists()), None)
        if chosen is not None:
            shutil.copy2(chosen, dst)
        else:
            dst.write_text(fallback, encoding="utf-8")

    # If XFCE is already running live, apply the wallpaper immediately via xfconf-query.
    if not dry_run and wallpaper_target is not None and shutil.which("xfconf-query") and os.environ.get("DISPLAY"):
        res = run(
            ["xfconf-query", "-c", "xfce4-desktop", "-l"],
            dry_run=False,
            check=False,
            capture_output=True,
        )
        if res is not None and res.returncode == 0:
            for prop in res.stdout.splitlines():
                if prop.endswith("/last-image"):
                    run(
                        ["xfconf-query", "-c", "xfce4-desktop", "-p", prop, "-s", str(wallpaper_target)],
                        dry_run=False,
                        check=False,
                    )

    log("Configured modern XFCE4 desktop")


def configure_fluxbox_menu(cfg: dict[str, Any], *, dry_run: bool) -> None:
    desktop_cfg = cfg.get("desktop", {})
    if not desktop_cfg.get("configure_fluxbox_menu", True):
        return

    menu_path = Path.home() / ".fluxbox/menu"
    oak_bin = Path.home() / ".local/bin/oak"
    menu_content = f"""[begin] (  Workstation Menu  )
    [exec] (Firefox) {{ firefox }} <>
    [exec] (Google Antigravity) {{ /usr/local/bin/antigravity }} <>
    [exec] (Oak) {{ {oak_bin} }} <>
    [exec] (Antigravity CLI) {{ xfce4-terminal --title="Antigravity CLI" --working-directory=/workspaces -e "bash -lc 'with-antigravity-keyring agy; exec bash'" }} <>
    [separator]
    [exec] (Terminal) {{ xfce4-terminal --working-directory=/workspaces }} <>
    [exec] (File Manager) {{ thunar ~ }} <>
    [exec] (Text Editor) {{ mousepad }} <>
    [submenu] (System) {{}}
        [exec] (Display Settings) {{ xfce4-display-settings }} <>
        [exec] (Edit Application Menu) {{ mousepad ~/.fluxbox/menu }} <>
        [exec] (Passwords and Keys) {{ seahorse }} <>
        [exec] (Top Processes) {{ xfce4-terminal --title="Top" -e htop }} <>
        [exec] (Disk Utilization) {{ xfce4-terminal --title="Disk Utilization" -e "ncdu /" }} <>
        [reconfig] (Reload Config)
        [restart] (Restart Fluxbox)
    [end]
[end]
"""
    if dry_run:
        log(f"[dry-run] Would write Fluxbox menu to {menu_path}")
        return

    menu_path.parent.mkdir(parents=True, exist_ok=True)
    menu_path.write_text(menu_content, encoding="utf-8")
    # Also ensure Fluxbox never falls back to a solid white background if ever used.
    overlay_path = Path.home() / ".fluxbox/overlay"
    if not overlay_path.exists():
        overlay_path.write_text(
            "background: flat\nbackground.color: #0f141e\n",
            encoding="utf-8",
        )
    log(f"Updated Fluxbox fallback menu at {menu_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Bootstrap declarative Codespaces workstation from config.toml")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Path to config.toml")
    parser.add_argument(
        "--stage",
        choices=("create", "start", "all"),
        default="all",
        help="Lifecycle stage to execute",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print planned actions without applying them")
    args = parser.parse_args()

    if not args.config.exists():
        warn(f"Config file not found at {args.config}; nothing to do.")
        return 0

    with args.config.open("rb") as f:
        cfg = tomllib.load(f)

    log(f"Running bootstrap (stage={args.stage}, config={args.config})")

    # Don't pass the OAuth payload in the environment of other setup tools.
    ag_secret = os.environ.pop(ANTIGRAVITY_SECRET_ENV, None)
    if str(cfg.get("antigravity", {}).get("auth_mode", "oauth")).strip().lower() == "oauth":
        seed_antigravity_keyring(ag_secret, dry_run=args.dry_run)
    del ag_secret

    # Always refresh secret files & check expected env vars
    hydrate_secrets(cfg, dry_run=args.dry_run)

    if args.stage in ("create", "all"):
        configure_shell_and_git(cfg, dry_run=args.dry_run)
        install_extra_apt_packages(cfg, dry_run=args.dry_run)

    ensure_latest_oak(cfg, stage=args.stage, dry_run=args.dry_run)
    ensure_oak_plugins(cfg, stage=args.stage, dry_run=args.dry_run)
    configure_oak_command_center(cfg, dry_run=args.dry_run)
    configure_antigravity(cfg, stage=args.stage, dry_run=args.dry_run)
    sync_repositories(cfg, stage=args.stage, dry_run=args.dry_run)

    if args.stage in ("create", "all"):
        configure_desktop(cfg, force=True, dry_run=args.dry_run)
        configure_fluxbox_menu(cfg, dry_run=args.dry_run)
    elif args.stage == "start":
        # Seed any missing XFCE desktop/xstartup files without overwriting user tweaks.
        configure_desktop(cfg, force=False, dry_run=args.dry_run)
        sync_oak_panel_launcher(dry_run=args.dry_run)
        # Ensure Fluxbox fallback menu wasn't overwritten or skipped on first boot.
        menu_path = Path.home() / ".fluxbox/menu"
        if not menu_path.exists() or "Workstation Menu" not in menu_path.read_text(encoding="utf-8"):
            configure_fluxbox_menu(cfg, dry_run=args.dry_run)

    log("Bootstrap complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
