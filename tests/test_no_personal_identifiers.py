"""The repo carries no personal or network identifiers of the station it was developed on: no personal email domain,
no tailnet name, no home LAN addresses and no specific Tailscale addresses. Examples use operator@example.com,
example-tailnet.ts.net, 192.0.2.x and 100.100.100.x; a station's own values live in /etc and ~/.config."""

from __future__ import annotations

import pathlib
import re
import shutil
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Written so this file doesn't match itself
FORBIDDEN = re.compile(rb"takeoff-?[m]onkey|tail3eac[3]2|192\.168\.4\.(?=\d)|"
                       rb"\b(?:100\.116\.17\.105|100\.100\.105\.88|100\.64\.49\.37|100\.127\.141\.72|100\.101\.39\.18|"
                       rb"100\.114\.198\.87)\b", re.I)
# Build artifacts, caches and local-only directories (when the tree isn't a git checkout)
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv", "build", "dist",
             "node_modules", ".dev"}


def repo_files() -> list[pathlib.Path]:
    """Tracked files plus untracked ones git doesn't ignore; a plain walk without the skipped directories otherwise."""
    if shutil.which("git") and (ROOT / ".git").exists():
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, check=True).stdout
        return [ROOT / p for p in out.decode().split("\0") if p]
    return [p for p in ROOT.rglob("*")
            if not SKIP_DIRS.intersection(p.relative_to(ROOT).parts) and not p.name.endswith(".egg-info")]


def test_no_personal_or_network_identifiers_in_the_repo():
    hits = []
    for p in repo_files():
        if p.is_symlink() or not p.is_file():
            continue
        for n, line in enumerate(p.read_bytes().splitlines(), 1):
            if m := FORBIDDEN.search(line):
                hits.append(f"{p.relative_to(ROOT)}:{n}: {m.group().decode(errors='replace')}")
    assert not hits, "personal/network identifiers in the repo:\n" + "\n".join(hits)


def test_the_guard_catches_each_identifier():
    domain, tailnet = "takeoff" + "monkey", "tail3eac" + "32"     # split so this file passes the guard above
    bad = [f"tommy@{domain}.com", "x@takeoff-" + "monkey.com", f"observatory.{tailnet}.ts.net",
           "192.168." + "4.66"] + ["100." + a for a in ("116.17.105", "100.105.88", "64.49.37", "127.141.72", "101.39.18")]
    for s in bad:
        assert FORBIDDEN.search(s.encode()), s
    for s in ("operator@example.com", "example-tailnet.ts.net", "192.0.2.66", "192.168.1.1", "192.168.168.1",
              "192.168.2.1", "100.100.100.2", "100.64.0.0/10", "10.192.168.40", "192.168.40.1"):
        assert not FORBIDDEN.search(s.encode()), s
