"""The operations console: `GET /console` and the static files beside this module.

The page is static; its script reads the day from the API with the token the person types,
so the service needs no session and nothing is loaded from another host.
"""
from __future__ import annotations

import pathlib
import re

from ..errors import not_found

HERE = pathlib.Path(__file__).resolve().parent
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
NAME = re.compile(r"[a-z0-9][a-z0-9_-]*\.(html|js|css|svg)")


class Page:  # pylint: disable=too-few-public-methods
    """A static file to send as it is, with its content type."""

    def __init__(self, data: bytes, content_type: str):
        self.data, self.content_type = data, content_type


def serve(rest: list) -> tuple[int, Page]:
    """`/console` is index.html; `/console/<name>` is one of the files beside it."""
    if not rest:
        name = "index.html"
    elif len(rest) == 1 and NAME.fullmatch(rest[0]):
        name = rest[0]
    else:
        raise not_found("no such console file")
    path = HERE / name
    if not path.is_file():
        raise not_found("no such console file")
    return 200, Page(path.read_bytes(), TYPES[path.suffix])
