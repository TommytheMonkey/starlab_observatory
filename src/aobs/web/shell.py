"""The page shell: /ui/shell.js, the grouped sidebar (with live badges) and the per-tool tab bar every Starlab page
loads. Layout only. The addresses it links to (/observe/..., /hardware/..., /system/..., /watches/...) are served by
the pages' own routes.
"""

from __future__ import annotations

import pathlib

from fastapi import FastAPI
from fastapi.responses import Response

SCRIPT = pathlib.Path(__file__).resolve().parent / "shell.js"


def register(app: FastAPI) -> None:
    @app.get("/ui/shell.js")
    def shell_script() -> Response:                  # read per request, like the pages, so UI edits need no restart
        return Response(SCRIPT.read_text(), media_type="text/javascript", headers={"Cache-Control": "no-store"})
