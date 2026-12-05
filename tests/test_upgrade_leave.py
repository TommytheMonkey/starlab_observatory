"""upgrade-from-head.sh --leave: deploying a branch that doesn't contain the installed commit, only when what is left
behind is new, unimported modules without database changes (2026-12-04: the LoRa hub's 2cb054e in production)."""
from __future__ import annotations

import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "deploy" / "upgrade-from-head.sh").read_text()


def block(tmp_path):
    a = SCRIPT.index('if ! git -C "$DEV" merge-base --is-ancestor')
    b = SCRIPT.index("\nfi\n", a) + 4
    f = tmp_path / "leave.sh"
    f.write_text('set -euo pipefail\nsay() { echo "$*"; }\ndie() { echo "STOPPED: $*"; exit 1; }\n'
                 'DEV=$1 installed=$2 head=$3 LEAVE=${4:-}\n' + SCRIPT[a:b] + "echo PROCEED\n")
    return f


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.com")
    git(r, "config", "user.name", "t")
    (r / "src" / "aobs").mkdir(parents=True)
    (r / "src" / "aobs" / "core.py").write_text("x = 1\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    base = git(r, "rev-parse", "--short", "HEAD")
    git(r, "checkout", "-qb", "hub")
    (r / "src" / "aobs" / "lorahub.py").write_text("def run(): pass\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "hub")
    hub = git(r, "rev-parse", "--short", "HEAD")
    git(r, "checkout", "-qb", "uses", base)
    (r / "src" / "aobs" / "core.py").write_text("x = 2\n")
    git(r, "commit", "-qam", "changes core")
    uses = git(r, "rev-parse", "--short", "HEAD")
    git(r, "checkout", "-qb", "db", base)
    (r / "src" / "aobs" / "schema.py").write_text("SQL = 'CREATE TABLE t (a)'\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "db")
    db = git(r, "rev-parse", "--short", "HEAD")
    git(r, "checkout", "-qb", "imp", hub)
    (r / "src" / "aobs" / "core.py").write_text("from .lorahub import run\n")
    git(r, "commit", "-qam", "imports it")
    imp = git(r, "rev-parse", "--short", "HEAD")
    git(r, "checkout", "-qb", "other", base)
    (r / "README").write_text("x\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "other line")
    other = git(r, "rev-parse", "--short", "HEAD")
    return r, dict(base=base, hub=hub, uses=uses, db=db, imp=imp, other=other)


def run(f, r, *args):
    p = subprocess.run(["bash", str(f), str(r), *args], capture_output=True, text=True)
    return p.stdout + p.stderr


def test_leave_only_with_the_exact_installed_commit_and_only_new_unused_modules(tmp_path):
    f = block(tmp_path)
    r, c = repo(tmp_path)
    assert "see --leave" in run(f, r, c["hub"], c["other"])                              # never by default
    assert "not the installed commit" in run(f, r, c["hub"], c["other"], c["base"])
    out = run(f, r, c["hub"], c["other"], c["hub"])
    assert "src/aobs/lorahub.py" in out and out.rstrip().endswith("PROCEED")
    assert "change existing code" in run(f, r, c["uses"], c["other"], c["uses"])
    assert "touches the database" in run(f, r, c["db"], c["other"], c["db"])
    assert "change existing code" in run(f, r, c["imp"], c["other"], c["imp"])           # core.py changed to import it
    assert run(f, r, c["base"], c["other"]).rstrip().endswith("PROCEED")                 # a normal upgrade is unchanged
