from __future__ import annotations

import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from api._core import handle_contact_request, handle_ctftime_query, send_json_response
from api._visitors import handle_admin_visitors_delete, handle_admin_visitors_get, record_visit

PUBLIC_PATHS = frozenset({"/", "/index.html", "/styles.css", "/app.js", "/cipher-cartel-logo.png", "/inferago-logo.png", "/favicon.png", "/favicon.ico", "/.well-known/security.txt"})


class Handler(SimpleHTTPRequestHandler):
    """Local preview server exposing public site assets and shared API handlers."""

    def end_headers(self):
        if not urlparse(self.path).path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com 'unsafe-inline'; font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        super().end_headers()

    def list_directory(self, path):
        self.send_error(403, "Directory listing disabled")
        return None

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/ctftime":
            status, payload = handle_ctftime_query(parsed.query)
            return send_json_response(self, status, payload)
        if parsed.path == "/api/admin/visitors":
            status, payload = handle_admin_visitors_get(self.headers, parsed.query)
            extra = {"X-Robots-Tag": "noindex, nofollow"}
            if status == 401:
                extra["WWW-Authenticate"] = "Bearer"
            return send_json_response(self, status, payload, extra_headers=extra)
        if parsed.path not in PUBLIC_PATHS:
            self.send_error(404, "File not found")
            return
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/visit":
            status, payload = record_visit(self.headers, self.rfile, self.client_address[0])
            return send_json_response(self, status, payload)
        if path != "/api/contact":
            return send_json_response(self, 404, {"error": "Not found."})
        status, payload = handle_contact_request(
            self.headers,
            self.rfile,
            self.client_address[0],
            self.log_error,
        )
        send_json_response(self, status, payload)

    def do_DELETE(self):
        if urlparse(self.path).path != "/api/admin/visitors":
            return send_json_response(self, 404, {"error": "Not found."})
        status, payload = handle_admin_visitors_delete(self.headers)
        extra = {"X-Robots-Tag": "noindex, nofollow"}
        if status == 401:
            extra["WWW-Authenticate"] = "Bearer"
        send_json_response(self, status, payload, extra_headers=extra)

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/"):
            super().log_message(fmt, *args)


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    server = ThreadingHTTPServer(("127.0.0.1", 8000), Handler)
    print("Cipher Cartel local site: http://127.0.0.1:8000/")
    print("CTFtime results refresh on load and every 5 minutes; server cache is 5 minutes.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
