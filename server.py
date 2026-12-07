from __future__ import annotations

import json
import os
import re
import smtplib
import time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from visitor_backend import (
    _resolve_client_ip,
    handle_admin_visitors_delete,
    handle_admin_visitors_get,
    record_visit,
)

TEAM_ID = 445511
CACHE_SECONDS = 300
CONTACT_TO = "ciphercartelofficial@gmail.com"
PUBLIC_PATHS = frozenset({"/", "/index.html", "/styles.css", "/app.js", "/cipher-cartel-logo.png", "/favicon.png", "/favicon.ico"})
_CONTROL_CHARS_RE = re.compile(r"[\r\n\x00-\x1f\x7f]")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_contact_lock = Lock()
_contact_submissions: dict[str, list[float]] = {}
_cache: dict[int, tuple[float, dict]] = {}
_cache_lock = Lock()


def fetch_json(url: str):
    request = Request(url, headers={"User-Agent": "CipherCartelLocalSite/1.0 (team 445511)"})
    with urlopen(request, timeout=6) as response:
        return json.loads(response.read().decode("utf-8"))


def get_team_results(year: int) -> dict:
    now = time.time()
    with _cache_lock:
        cached = _cache.get(year)
        if cached and now - cached[0] < CACHE_SECONDS:
            return cached[1]

    team = fetch_json(f"https://ctftime.org/api/v1/teams/{TEAM_ID}/")
    season = fetch_json(f"https://ctftime.org/api/v1/results/{year}/")
    rows = []
    for event_id, event in season.items():
        scores = event.get("scores", [])
        for score in scores:
            if int(score.get("team_id", -1)) != TEAM_ID:
                continue
            rows.append({
                "event_id": str(event_id),
                "title": str(event.get("title") or f"CTF event {event_id}"),
                "year": year,
                "place": int(score.get("place") or 0),
                "points": float(score.get("points") or 0),
                "time": event.get("time"),
                "participants": len(scores),
            })

    def event_details(event_id: str) -> dict:
        try:
            return fetch_json(f"https://ctftime.org/api/v1/events/{event_id}/")
        except Exception:
            return {}

    with ThreadPoolExecutor(max_workers=6) as pool:
        details = list(pool.map(event_details, dict.fromkeys(row["event_id"] for row in rows)))
    event_info = {str(info.get("id")): info for info in details if info.get("id") is not None}
    for row in rows:
        info = event_info.get(row["event_id"], {})
        row["participants"] = int(info.get("participants") or row["participants"] or 0)
        row["onsite"] = info.get("onsite")
    rows.sort(key=lambda row: (row["place"] or 10**9, row["title"].casefold()))
    payload = {
        "team_id": TEAM_ID,
        "profile": team,
        "results": rows,
        "refreshed_at": datetime.now(timezone.utc).isoformat(),
        "refresh_interval_seconds": CACHE_SECONDS,
        "source": "https://ctftime.org/team/445511",
    }
    with _cache_lock:
        _cache[year] = (now, payload)
    return payload


def send_json_response(
    request_handler: BaseHTTPRequestHandler,
    status: int,
    payload: dict,
    cache_control: str = "no-store",
    extra_headers: dict[str, str] | None = None,
) -> None:
    """Serialize payload as UTF-8 JSON (or empty 204) and write an HTTP response."""
    request_handler.send_response(status)
    request_handler.send_header("Cache-Control", cache_control)
    request_handler.send_header("X-Content-Type-Options", "nosniff")
    if extra_headers:
        for key, value in extra_headers.items():
            request_handler.send_header(key, value)
    if status == 204:
        request_handler.send_header("Content-Length", "0")
        request_handler.end_headers()
        return
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request_handler.send_header("Content-Type", "application/json; charset=utf-8")
    request_handler.send_header("Content-Length", str(len(body)))
    request_handler.end_headers()
    request_handler.wfile.write(body)


def handle_ctftime_query(query_string: str) -> tuple[int, dict]:
    """Validate the requested year and return CTFtime status + JSON payload."""
    try:
        query = parse_qs(query_string)
        year = int(query.get("year", [datetime.now().year])[0])
        if year < 2010 or year > datetime.now().year + 1:
            return 400, {"error": "Unsupported year."}
    except ValueError:
        return 400, {"error": "Invalid year parameter."}
    try:
        return 200, get_team_results(year)
    except (URLError, TimeoutError, json.JSONDecodeError, ValueError):
        return 502, {"error": "Could not reach CTFtime right now."}


def _sanitize_header_field(value: str) -> str:
    """Reject control characters and CR/LF to prevent email header injection."""
    if _CONTROL_CHARS_RE.search(value):
        raise ValueError("Invalid characters in header field")
    return value


def handle_contact_request(headers, rfile, client_ip: str, log_fn=None) -> tuple[int, dict]:
    """Validate and deliver a contact form submission via configured SMTP."""
    try:
        length = int(headers.get("Content-Length", "0"))
    except ValueError:
        return 400, {"error": "Invalid content length."}
    if length < 1 or length > 12000:
        return 413, {"error": "Please keep your message under 8,000 characters."}
    if not headers.get("Content-Type", "").lower().startswith("application/json"):
        return 415, {"error": "Unsupported form format."}
    try:
        data = json.loads(rfile.read(length).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 400, {"error": "The form data was not valid. Please review it and try again."}
    if not isinstance(data, dict):
        return 400, {"error": "Invalid form submission."}
    # Quietly accept the hidden honeypot field without sending spam.
    if str(data.get("website", "")).strip():
        return 200, {"ok": True}

    try:
        name = _sanitize_header_field(str(data.get("name", "")).strip())
        reply_email = _sanitize_header_field(str(data.get("email", "")).strip())
        topic = _sanitize_header_field(str(data.get("topic", "Joining the team")).strip())
    except ValueError:
        return 400, {"error": "Invalid characters in form fields."}
    message = str(data.get("message", "")).replace("\x00", "").strip()

    if not name or len(name) > 100:
        return 400, {"error": "Enter a name up to 100 characters."}
    if len(reply_email) > 254 or not _EMAIL_RE.fullmatch(reply_email):
        return 400, {"error": "Enter a valid reply email address."}
    if not topic or len(topic) > 80:
        return 400, {"error": "Choose a valid message topic."}
    if not message or len(message) > 8000:
        return 400, {"error": "Write a message up to 8,000 characters."}

    smtp_host = os.environ.get("CC_SMTP_HOST", "smtp.gmail.com").strip()
    smtp_user = os.environ.get("CC_SMTP_USER", CONTACT_TO).strip()
    smtp_password = os.environ.get("CC_SMTP_PASSWORD", "")
    try:
        smtp_port = int(os.environ.get("CC_SMTP_PORT", "465"))
    except ValueError:
        if log_fn:
            log_fn("Invalid CC_SMTP_PORT configuration.")
        return 503, {"error": "Email delivery is temporarily unavailable. Please email us directly at ciphercartelofficial@gmail.com."}
    if not smtp_password:
        return 503, {"error": "Email delivery is not configured on this server yet. Please email us directly at ciphercartelofficial@gmail.com."}

    ip = _resolve_client_ip(headers, client_ip)
    now = time.monotonic()
    with _contact_lock:
        # Prune expired timestamps across all IPs to prevent unbounded memory growth.
        stale_ips = []
        for known_ip, stamps in _contact_submissions.items():
            active = [stamp for stamp in stamps if now - stamp < 600]
            if active:
                _contact_submissions[known_ip] = active
            else:
                stale_ips.append(known_ip)
        for stale_ip in stale_ips:
            del _contact_submissions[stale_ip]

        recent = _contact_submissions.get(ip, [])
        if len(recent) >= 5:
            return 429, {"error": "Please wait a few minutes before sending another message."}
        recent.append(now)
        _contact_submissions[ip] = recent

    try:
        mail = EmailMessage()
        mail["From"] = smtp_user
        mail["To"] = CONTACT_TO
        mail["Reply-To"] = reply_email
        mail["Subject"] = f"Cipher Cartel contact — {topic}"
        mail.set_content(f"Name: {name}\nReply email: {reply_email}\nTopic: {topic}\n\n{message}")
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as smtp:
                smtp.login(smtp_user, smtp_password)
                smtp.send_message(mail)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.ehlo()
                smtp.login(smtp_user, smtp_password)
                smtp.send_message(mail)
        return 200, {"ok": True}
    except (OSError, smtplib.SMTPException, ValueError):
        if log_fn:
            log_fn("Contact email delivery failed.")
        return 502, {"error": "We could not deliver your message just now. Please try again or email us directly."}


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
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
