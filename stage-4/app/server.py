"""HTTP front end: parses requests, hands them to the service, writes JSON responses (and
the console's static files)."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

from .console import Page
from .service import Request, Service

MAX_BODY = 64 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    """One HTTP/1.1 connection; every request goes to `server.service`."""
    protocol_version = "HTTP/1.1"
    server_version = "dispatch"
    sys_version = ""

    def log_message(self, format, *args):  # pylint: disable=redefined-builtin
        pass        # keep request logs out of the way; errors still reach stderr

    def _serve(self) -> None:
        split = urlsplit(self.path)
        parts = [unquote(p) for p in split.path.split("/") if p]
        pairs = parse_qsl(split.query, keep_blank_values=True)
        query = dict(pairs)
        length = (self.headers.get("Content-Length") or "0").strip()
        if not length.isdigit() or int(length) > MAX_BODY:
            self.close_connection = True     # the body cannot be read safely
            status, body = 422, {"error": {"code": "validation_failed",
                                           "message": "Content-Length is missing or invalid"}}
        else:
            raw = self.rfile.read(int(length)) if int(length) else b""
            headers = {k.lower(): v for k, v in self.headers.items()}
            status, body = self.server.service.handle(
                Request(self.command, parts, query, headers, raw, pairs))
        self.send_response(status)
        if body is None:
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if isinstance(body, Page):      # the console's own files, served as they are
            data, kind = body.data, body.content_type
            self.send_header("Cache-Control", "no-cache")
        else:
            data, kind = json.dumps(body, separators=(",", ":")).encode("utf-8"), \
                "application/json"
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _serve


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, address, service: Service):
        super().__init__(address, Handler)
        self.service = service
