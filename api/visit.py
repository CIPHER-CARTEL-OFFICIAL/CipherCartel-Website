from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from api._core import send_json_response
from api._visitors import record_visit


class handler(BaseHTTPRequestHandler):
    """Vercel serverless handler for POST /api/visit."""

    def do_POST(self):
        client_ip = self.client_address[0] if getattr(self, "client_address", None) else ""
        status, payload = record_visit(self.headers, self.rfile, client_ip)
        send_json_response(self, status, payload)
