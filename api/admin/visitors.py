from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

ROOT_DIR = str(Path(__file__).resolve().parent.parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from api._core import send_json_response
from api._visitors import handle_admin_visitors_delete, handle_admin_visitors_get


class handler(BaseHTTPRequestHandler):
    """Vercel serverless admin-only handler for GET/DELETE /api/admin/visitors."""

    def do_GET(self):
        parsed = urlparse(self.path)
        status, payload = handle_admin_visitors_get(self.headers, parsed.query)
        extra = {"X-Robots-Tag": "noindex, nofollow"}
        if status == 401:
            extra["WWW-Authenticate"] = "Bearer"
        send_json_response(self, status, payload, extra_headers=extra)

    def do_DELETE(self):
        status, payload = handle_admin_visitors_delete(self.headers)
        extra = {"X-Robots-Tag": "noindex, nofollow"}
        if status == 401:
            extra["WWW-Authenticate"] = "Bearer"
        send_json_response(self, status, payload, extra_headers=extra)
