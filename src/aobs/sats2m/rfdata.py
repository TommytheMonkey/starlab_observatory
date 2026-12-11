"""Decoded radio text is untrusted: anyone with a transmitter writes APRS comments, telemetry strings and SSTV text.

Same rule as the Starlab Brain (SPEC: "wrap all RF-derived content in clearly marked <rf_data> blocks"): every decoded
string the watch hands out (API, events, notes) is also given wrapped, `<rf_data source="…">…</rf_data>`, with any
rf_data tag inside it defused so the text can't close the block early. The page shows the plain text HTML-escaped.
"""
from __future__ import annotations

import re
from typing import Any

MAX_LEN = 2000
_TAG = re.compile(r"</?\s*rf_data", re.I)
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SOURCE = re.compile(r"[a-z0-9_.-]{1,40}")


def clean(text: Any) -> str:
    """Control characters out, length capped; nothing else changed (the page escapes for HTML itself)."""
    s = _CTRL.sub("�", str(text if text is not None else ""))
    return s if len(s) <= MAX_LEN else s[:MAX_LEN] + "…"


def wrap(source: str, text: Any) -> str:
    if not _SOURCE.fullmatch(source):
        raise ValueError(f"bad rf_data source {source!r}")
    safe = _TAG.sub(lambda m: m.group(0).replace("<", "&lt;"), clean(text))
    return f'<rf_data source="{source}">\n{safe}\n</rf_data>'


def fields(source: str, row: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """The row with each decoded text field cleaned, plus `rf_data`: those fields as one wrapped block."""
    out = dict(row)
    parts = []
    for k in keys:
        if out.get(k) not in (None, ""):
            out[k] = clean(out[k])
            parts.append(f"{k}: {out[k]}")
    out["rf_data"] = wrap(source, "\n".join(parts)) if parts else None
    return out
