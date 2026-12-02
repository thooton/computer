#!/usr/bin/env python3
"""Declarative bootstrap script for the Codespaces cloud workstation.

Reads `config.toml` from the repository root and converges:
  - Secret file hydration & startup reminders from Codespaces User Secrets
  - Git / GitHub CLI authentication and repository cloning
  - Latest `github.com/thooton/oak_public` Linux release installation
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
    log(f"Installed oak {latest_tag} into {install_dir}")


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
    if not raw:
        return

    try:
        entry = json.loads(raw)
    except (ValueError, RecursionError):
        entry = None
    token = entry.get("token") if isinstance(entry, dict) else None
    if not isinstance(token, dict) or not all(
        isinstance(token.get(key), str) and token[key]
        for key in ("access_token", "refresh_token")
    ):
        warn(f"{ANTIGRAVITY_SECRET_ENV} must contain the full Antigravity keyring JSON; skipping import.")
        return

    if dry_run:
        log("[dry-run] Would seed the Antigravity keyring from the Codespaces user secret")
        return
    try:
        subprocess.run(
            ["with-antigravity-keyring", "--seed"],
            input=raw,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=20,
        )
    except FileNotFoundError:
        warn("Antigravity keyring helper is missing; rebuild the Codespace.")
        return
    except (OSError, subprocess.SubprocessError):
        warn("Could not seed the Antigravity keyring; check the Codespaces desktop dependencies.")
        return
    log("Antigravity OS keyring is ready")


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
    [exec] (Antigravity CLI) {{ tilix -w /workspaces -e bash -lc "with-antigravity-keyring agy; exec bash" }} <>
    [separator]
    [exec] (Terminal) {{ tilix -w /workspaces -e bash -il }} <>
    [exec] (File Manager) {{ nautilus ~ }} <>
    [exec] (Text Editor) {{ mousepad }} <>
    [submenu] (System) {{}}
        [exec] (Set Resolution) {{ tilix -t "Set Resolution" -e bash /usr/local/bin/set-resolution }} <>
        [exec] (Edit Application Menu) {{ mousepad ~/.fluxbox/menu }} <>
        [exec] (Passwords and Keys) {{ seahorse }} <>
        [exec] (Top Processes) {{ tilix -t "Top" -e htop }} <>
        [exec] (Disk Utilization) {{ tilix -t "Disk Utilization" -e ncdu / }} <>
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
    log(f"Updated Fluxbox menu at {menu_path}")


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
        configure_fluxbox_menu(cfg, dry_run=args.dry_run)

    ensure_latest_oak(cfg, stage=args.stage, dry_run=args.dry_run)
    configure_antigravity(cfg, stage=args.stage, dry_run=args.dry_run)
    sync_repositories(cfg, stage=args.stage, dry_run=args.dry_run)

    if args.stage == "start":
        # Ensure our menu wasn't overwritten or skipped on first boot
        menu_path = Path.home() / ".fluxbox/menu"
        if not menu_path.exists() or "Workstation Menu" not in menu_path.read_text(encoding="utf-8"):
            configure_fluxbox_menu(cfg, dry_run=args.dry_run)

    log("Bootstrap complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
