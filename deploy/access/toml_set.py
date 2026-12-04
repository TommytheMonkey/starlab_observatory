#!/usr/bin/python3 -I
"""Set keys in a TOML file, keeping everything else (comments, order, other sections) as it is.

    toml_set.py FILE broker.host='"127.0.0.1"' web.allowed_logins='["tommy@example.com"]' ...

Values are JSON (a string or a list of strings: valid TOML as written). The result goes to stdout; the file itself is
never written here. It is parsed back and refused unless every key reads as given and nothing else changed.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from typing import Any

HEADER = re.compile(r"^\s*\[([^\[\]]+)\]\s*(#.*)?$")


def _value_end(lines: list[str], i: int) -> int:
    """Index after the line(s) holding the value that starts on line i (a multi-line array runs to its ']')."""
    rest = lines[i].split("=", 1)[1].split("#", 1)[0]
    depth = rest.count("[") - rest.count("]")
    j = i + 1
    while depth > 0 and j < len(lines):
        depth += lines[j].split("#", 1)[0].count("[") - lines[j].split("#", 1)[0].count("]")
        j += 1
    return j


def set_key(text: str, section: str, key: str, value: Any) -> str:
    lines = text.splitlines()
    literal = f"{key} = {json.dumps(value)}"
    start = next((i for i, ln in enumerate(lines)
                  if (m := HEADER.match(ln)) and m.group(1).strip() == section), None)
    if start is None:
        tail = "" if not lines or not lines[-1].strip() else "\n"
        return text.rstrip("\n") + f"\n{tail}[{section}]\n{literal}\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for i in range(start + 1, end):
        if key_re.match(lines[i]):
            lines[i:_value_end(lines, i)] = [literal]
            return "\n".join(lines) + "\n"
    last = max((i for i in range(start, end) if lines[i].strip()), default=start)
    lines.insert(last + 1, literal)
    return "\n".join(lines) + "\n"


def apply(text: str, changes: dict[str, Any]) -> str:
    before = tomllib.loads(text)
    out = text
    for dotted, value in changes.items():
        section, _, key = dotted.rpartition(".")
        if not section or not key:
            raise ValueError(f"{dotted}: give section.key")
        out = set_key(out, section, key, value)
    after = tomllib.loads(out)
    expect = json.loads(json.dumps(before))
    for dotted, value in changes.items():
        section, _, key = dotted.rpartition(".")
        expect.setdefault(section, {})[key] = value
        if after.get(section, {}).get(key) != value:
            raise ValueError(f"{dotted} does not read back as {value!r}")
    if json.loads(json.dumps(after)) != expect:
        raise ValueError("other settings changed too; refusing")
    return out


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    changes = {}
    for arg in argv[1:]:
        k, sep, v = arg.partition("=")
        if not sep:
            print(f"{arg}: expected section.key=JSON", file=sys.stderr)
            return 2
        changes[k] = json.loads(v)
    with open(argv[0], "rb") as f:
        text = f.read().decode()
    try:
        sys.stdout.write(apply(text, changes))
    except (ValueError, tomllib.TOMLDecodeError) as exc:
        print(f"{argv[0]}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
