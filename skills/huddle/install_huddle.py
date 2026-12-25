#!/usr/bin/env python3
"""Cross-platform downloader and installer for DevriesL/huddle."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_VERSION = "2.3.1"
REPO = "DevriesL/huddle"
LATEST_API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"


def detect_platform() -> str:
    """Map current OS and CPU architecture to huddle release platform suffix."""
    system = platform.system()
    machine = platform.machine().lower()

    if system == "Windows" and machine in ("amd64", "x86_64"):
        return "windows-x64"
    if system == "Darwin" and machine in ("arm64", "aarch64"):
        return "macos-arm64"
    if system == "Linux" and machine in ("x86_64", "amd64"):
        return "linux-x64"
    if system == "Linux" and machine in ("aarch64", "arm64"):
        return "linux-arm64"

    raise RuntimeError(
        f"Unsupported platform: system={system!r}, machine={machine!r}. "
        "Supported: windows-x64, macos-arm64, linux-x64, linux-arm64."
    )


def apply_proxy(proxy: str | None) -> None:
    """Optionally override HTTP_PROXY and HTTPS_PROXY in current process env."""
    if not proxy:
        return
    os.environ["HTTP_PROXY"] = proxy
    os.environ["HTTPS_PROXY"] = proxy
    os.environ["http_proxy"] = proxy
    os.environ["https_proxy"] = proxy


def resolve_version(version: str) -> str:
    """Resolve 'latest' via GitHub Releases API or normalize explicit version."""
    v = version.strip()
    if v.lower() != "latest":
        return v.lstrip("v")

    req = urllib.request.Request(
        LATEST_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "agy-codex-huddle-installer",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tag = str(data.get("tag_name", "")).strip()
    if not tag:
        raise RuntimeError("GitHub API did not return tag_name for latest release.")
    return tag.lstrip("v")


def build_download_url(version: str, plat: str) -> str:
    """Construct GitHub release zip URL for the resolved version and platform."""
    return f"https://github.com/DevriesL/huddle/releases/download/v{version}/huddle-{version}-{plat}.zip"


def find_installer_binary(extract_dir: Path) -> Path:
    """Locate huddle.cmd (Windows) or huddle (POSIX) inside extracted archive."""
    is_win = platform.system() == "Windows"
    rel_candidates = (
        [Path("huddle/bin/huddle.cmd"), Path("bin/huddle.cmd")]
        if is_win
        else [Path("huddle/bin/huddle"), Path("bin/huddle")]
    )
    for rel in rel_candidates:
        candidate = extract_dir / rel
        if candidate.is_file():
            return candidate

    target_name = "huddle.cmd" if is_win else "huddle"
    for found in extract_dir.rglob(target_name):
        if found.is_file() and found.parent.name == "bin":
            return found

    raise FileNotFoundError(
        f"Could not find {target_name} in extracted archive at {extract_dir}"
    )


def download_file(url: str, dest: Path) -> None:
    """Download URL to dest with a standard User-Agent header."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "agy-codex-huddle-installer"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Download and install DevriesL/huddle for the current platform."
    )
    parser.add_argument(
        "--version",
        default=DEFAULT_VERSION,
        help=f"Huddle version to install (default: {DEFAULT_VERSION}, or 'latest').",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print detected platform, download URL, and install command without executing.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Pass --yes to `huddle install` to apply changes without prompting.",
    )
    parser.add_argument(
        "--proxy",
        default=None,
        help="Optional HTTP/HTTPS proxy URL (e.g. http://127.0.0.1:7897).",
    )
    args = parser.parse_args(argv)

    apply_proxy(args.proxy)

    try:
        plat = detect_platform()
        ver = resolve_version(args.version)
    except Exception as exc:
        print(f"[huddle-install] Error: {exc}", file=sys.stderr)
        return 1

    url = build_download_url(ver, plat)
    bin_rel = "huddle/bin/huddle.cmd" if platform.system() == "Windows" else "huddle/bin/huddle"
    install_args = ["install"] + (["--yes"] if args.yes else [])

    print(f"Platform : {plat}")
    print(f"Version  : v{ver}")
    print(f"URL      : {url}")
    print(f"Command  : {bin_rel} {' '.join(install_args)}")

    if args.dry_run:
        print("[dry-run] No files downloaded or modified.")
        return 0

    with tempfile.TemporaryDirectory(prefix="huddle-install-") as tmp_str:
        tmp_dir = Path(tmp_str)
        zip_path = tmp_dir / f"huddle-{ver}-{plat}.zip"
        extract_dir = tmp_dir / "extracted"

        print(f"Downloading {url} ...")
        try:
            download_file(url, zip_path)
        except Exception as exc:
            print(f"[huddle-install] Download failed: {exc}", file=sys.stderr)
            return 1

        print(f"Extracting {zip_path.name} ...")
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_dir)

        launcher = find_installer_binary(extract_dir)
        if platform.system() != "Windows":
            mode = launcher.stat().st_mode
            launcher.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            for bin_file in launcher.parent.rglob("*"):
                if bin_file.is_file():
                    bmode = bin_file.stat().st_mode
                    bin_file.chmod(bmode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        cmd = [str(launcher), *install_args]
        print(f"Running: {' '.join(cmd)}")
        proc = subprocess.run(cmd, cwd=str(extract_dir))
        if proc.returncode != 0:
            print(
                f"[huddle-install] Installer exited with code {proc.returncode}.",
                file=sys.stderr,
            )
            return proc.returncode

    print("\nInstallation finished.")
    print("Please reopen your terminal and herdr, then run: huddle doctor")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
