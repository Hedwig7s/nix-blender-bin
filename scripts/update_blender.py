#!/usr/bin/env python3
"""Update the generated `blender_latest` derivation from Blender's release API."""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

API_URL = "https://download.blender.org/api/v1/releases/"
DOWNLOAD_ROOT = "https://download.blender.org/release"
START_MARKER = "# BEGIN AUTO-GENERATED BLENDER LATEST PACKAGE"
END_MARKER = "# END AUTO-GENERATED BLENDER LATEST PACKAGE"
LINUX_ARCHIVE_RE = re.compile(
    r"blender-(?P<version>\d+\.\d+\.\d+)-linux-x64\.tar\.xz/?$"
)
SHA256_RE = re.compile(r"(?<![0-9a-fA-F])([0-9a-fA-F]{64})(?![0-9a-fA-F])")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
USER_AGENT = "blender-nix-flake-updater/1.0 (+https://github.com/)"


@dataclass(frozen=True)
class BlenderRelease:
    version: str
    url: str
    sha256: str


def http_get(url: str, *, timeout: int = 45) -> bytes:
    """Fetch a Blender-hosted resource with small transient-error retries."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"},
    )
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2**attempt)
    raise RuntimeError(f"Unable to fetch {url}: {last_error}") from last_error


def version_key(version: str) -> tuple[int, int, int]:
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"Not a stable Blender version: {version!r}")
    return tuple(int(part) for part in version.split("."))  # type: ignore[return-value]


def entries_from_payload(payload: Any) -> list[dict[str, Any]]:
    """Accept the documented list response and common object wrappers."""
    if isinstance(payload, list):
        entries = payload
    elif isinstance(payload, dict):
        entries = next(
            (payload[key] for key in ("releases", "results", "data") if isinstance(payload.get(key), list)),
            None,
        )
        if entries is None:
            raise RuntimeError("Blender release API returned an unknown JSON object shape")
    else:
        raise RuntimeError("Blender release API did not return a JSON list")

    return [entry for entry in entries if isinstance(entry, dict)]


def find_latest_linux_release(entries: list[dict[str, Any]]) -> tuple[str, str]:
    """Choose the numerically newest stable release with a Linux x64 archive."""
    candidates: list[tuple[tuple[int, int, int], str, str]] = []
    for entry in entries:
        download_url = entry.get("download_url") or entry.get("download-url") or entry.get("url")
        if not isinstance(download_url, str):
            continue

        parsed = urllib.parse.urlparse(download_url)
        if parsed.scheme != "https" or not (parsed.hostname or "").endswith("blender.org"):
            continue

        match = LINUX_ARCHIVE_RE.search(parsed.path)
        if not match:
            continue

        filename_version = match.group("version")
        api_version = entry.get("blender_version") or entry.get("version")
        if (
            isinstance(api_version, str)
            and VERSION_RE.fullmatch(api_version)
            and api_version != filename_version
        ):
            # Ignore inconsistent or stale semver records rather than guessing.
            continue

        candidates.append((version_key(filename_version), filename_version, download_url))

    if not candidates:
        raise RuntimeError(
            "No stable Linux x64 release archive was found in Blender's release API. "
            "The API response may have changed; refusing to modify flake.nix."
        )

    _, version, original_url = max(candidates, key=lambda item: item[0])
    # Construct the canonical file URL on Blender's official download host.
    major_minor = ".".join(version.split(".")[:2])
    canonical_url = f"{DOWNLOAD_ROOT}/Blender{major_minor}/blender-{version}-linux-x64.tar.xz"
    return version, canonical_url


def parse_sidecar_sha256(sidecar: str, archive_filename: str) -> str:
    """Extract the SHA-256 for the exact Linux archive from Blender's .sha256 file."""
    for line in sidecar.splitlines():
        if archive_filename not in line:
            continue
        match = SHA256_RE.search(line)
        if match:
            return match.group(1).lower()
    raise RuntimeError(
        f"Blender's SHA-256 sidecar did not contain a hash for {archive_filename}"
    )


def api_sha256(entries: list[dict[str, Any]], version: str) -> str | None:
    """Read a SHA256 value from the release API when the sidecar is unavailable."""
    for entry in entries:
        download_url = entry.get("download_url") or entry.get("download-url") or entry.get("url") or ""
        url_match = LINUX_ARCHIVE_RE.search(urllib.parse.urlparse(str(download_url)).path)
        entry_version = entry.get("blender_version") or entry.get("version")
        if url_match is None or url_match.group("version") != version:
            continue
        if isinstance(entry_version, str) and VERSION_RE.fullmatch(entry_version) and entry_version != version:
            continue
        raw = (
            entry.get("checksum_hash")
            or entry.get("checksum-hash")
            or entry.get("sha256")
            or entry.get("checksum")
        )
        if isinstance(raw, str):
            match = SHA256_RE.search(raw)
            if match:
                return match.group(1).lower()
    return None


def find_latest_from_release_indexes() -> tuple[str, str]:
    """Fallback to Blender's official stable-release directory listings."""
    root_html = http_get(f"{DOWNLOAD_ROOT}/").decode("utf-8", "replace")
    directories = set(re.findall(r"href=[\"'](Blender(\d+\.\d+)/)[\"']", root_html, re.IGNORECASE))
    candidates: list[tuple[tuple[int, int, int], str]] = []

    for directory, _major_minor in sorted(directories):
        page_url = f"{DOWNLOAD_ROOT}/{directory}"
        page_html = http_get(page_url).decode("utf-8", "replace")
        for match in re.finditer(
            r"blender-(\d+\.\d+\.\d+)-linux-x64\.tar\.xz",
            page_html,
            re.IGNORECASE,
        ):
            version = match.group(1)
            candidates.append((version_key(version), version))

    if not candidates:
        raise RuntimeError("No stable Linux x64 release archive found in official Blender indexes")

    _, version = max(candidates, key=lambda item: item[0])
    major_minor = ".".join(version.split(".")[:2])
    url = f"{DOWNLOAD_ROOT}/Blender{major_minor}/blender-{version}-linux-x64.tar.xz"
    return version, url


def get_latest_release() -> BlenderRelease:
    try:
        payload = json.loads(http_get(API_URL).decode("utf-8"))
        entries = entries_from_payload(payload)
        version, archive_url = find_latest_linux_release(entries)
    except (RuntimeError, UnicodeDecodeError, json.JSONDecodeError) as api_error:
        print(
            f"WARNING: Blender release API was unavailable or had an unexpected shape ({api_error}); "
            "falling back to official release directory indexes.",
            file=sys.stderr,
        )
        version, archive_url = find_latest_from_release_indexes()
        entries = []

    filename = f"blender-{version}-linux-x64.tar.xz"
    major_minor = ".".join(version.split(".")[:2])
    sidecar_url = f"{DOWNLOAD_ROOT}/Blender{major_minor}/blender-{version}.sha256"

    try:
        digest = parse_sidecar_sha256(http_get(sidecar_url).decode("utf-8"), filename)
    except (RuntimeError, UnicodeDecodeError):
        # The release API has an official checksum field. Use it only as a
        # fallback if Blender's published checksum sidecar cannot be read.
        digest = api_sha256(entries, version) or ""
        if not digest:
            raise RuntimeError(
                f"Could not obtain the official SHA-256 for Blender {version}"
            )

    return BlenderRelease(version=version, url=archive_url, sha256=digest)


def sri_hash(hex_digest: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{64}", hex_digest):
        raise ValueError("Expected a 64-character SHA-256 hex digest")
    return "sha256-" + base64.b64encode(bytes.fromhex(hex_digest)).decode("ascii")


def make_nix_block(release: BlenderRelease) -> str:
    return "\n".join(
        [
            f"        {START_MARKER}",
            "        blender_latest = mkBlender {",
            '          pname = "blender-bin";',
            f'          version = "{release.version}";',
            "          src = pkgs.fetchurl {",
            f'            url = "{release.url}";',
            f'            hash = "{sri_hash(release.sha256)}";',
            "          };",
            "        };",
            f"        {END_MARKER}",
        ]
    )


def update_flake(flake_path: Path, release: BlenderRelease) -> bool:
    original = flake_path.read_text(encoding="utf-8")
    pattern = re.compile(
        r"(?m)^[ \t]*" + re.escape(START_MARKER)
        + r".*?^[ \t]*" + re.escape(END_MARKER),
        re.DOTALL,
    )
    if len(pattern.findall(original)) != 1:
        raise RuntimeError(
            f"Expected exactly one generated Blender block in {flake_path}; "
            "refusing to modify an unexpected flake."
        )

    updated = pattern.sub(make_nix_block(release), original)
    if updated == original:
        return False

    flake_path.write_text(updated, encoding="utf-8")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flake", type=Path, default=Path("flake.nix"))
    parser.add_argument(
        "--github-output",
        type=Path,
        help="Append the selected Blender version to a GitHub Actions output file.",
    )
    args = parser.parse_args()

    if not args.flake.is_file():
        parser.error(f"Flake file not found: {args.flake}")

    release = get_latest_release()
    changed = update_flake(args.flake, release)
    print(
        f"{'Updated' if changed else 'Already current'} blender_latest: "
        f"Blender {release.version}"
    )

    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as output:
            output.write(f"version={release.version}\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:  # A clear failure keeps bad pins out of pull requests.
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
