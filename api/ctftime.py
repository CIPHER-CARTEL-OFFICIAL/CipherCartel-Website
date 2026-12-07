from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from server import handle_ctftime_query, send_json_response


class handler(BaseHTTPRequestHandler):
    """Vercel serverless handler for GET /api/ctftime."""

    def do_GET(self):
        parsed = urlparse(self.path)
        status, payload = handle_ctftime_query(parsed.query)
        cache_control = "public, max-age=0, s-maxage=300, stale-while-revalidate=60" if status == 200 else "no-store"
        send_json_response(self, status, payload, cache_control=cache_control)
