from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from api._core import handle_contact_request, send_json_response


class handler(BaseHTTPRequestHandler):
    """Vercel serverless handler for POST /api/contact."""

    def do_POST(self):
        client_ip = self.client_address[0] if getattr(self, "client_address", None) else ""
        status, payload = handle_contact_request(
            self.headers,
            self.rfile,
            client_ip,
            self.log_error,
        )
        send_json_response(self, status, payload)
