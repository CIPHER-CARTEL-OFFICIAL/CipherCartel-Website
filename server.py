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

TEAM_ID = 445511
CACHE_SECONDS = 300
CONTACT_TO = "ciphercartelofficial@gmail.com"
_contact_lock = Lock()
_contact_submissions: dict[str, list[float]] = {}
_cache: dict[int, tuple[float, dict]] = {}
_cache_lock = Lock()


def fetch_json(url: str):
    request = Request(url, headers={"User-Agent": "CipherCartelLocalSite/1.0 (team 445511)"})
    with urlopen(request, timeout=25) as response:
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

    with ThreadPoolExecutor(max_workers=4) as pool:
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
) -> None:
    """Serialize payload as UTF-8 JSON and write an HTTP response."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request_handler.send_response(status)
    request_handler.send_header("Content-Type", "application/json; charset=utf-8")
    request_handler.send_header("Content-Length", str(len(body)))
    request_handler.send_header("Cache-Control", cache_control)
    request_handler.end_headers()
    request_handler.wfile.write(body)


def handle_ctftime_query(query_string: str) -> tuple[int, dict]:
    """Validate the requested year and return CTFtime status + JSON payload."""
    try:
        query = parse_qs(query_string)
        year = int(query.get("year", [datetime.now().year])[0])
        if year < 2010 or year > datetime.now().year + 1:
            raise ValueError("Unsupported year")
        return 200, get_team_results(year)
    except (ValueError, URLError, TimeoutError, json.JSONDecodeError) as error:
        return 502, {"error": str(error)}


def handle_contact_request(headers, rfile, client_ip: str, log_fn=None) -> tuple[int, dict]:
    """Validate and deliver a contact form submission via configured SMTP."""
    try:
        length = int(headers.get("Content-Length", "0"))
        if length < 1 or length > 12000:
            return 413, {"error": "Please keep your message under 8,000 characters."}
        if not headers.get("Content-Type", "").lower().startswith("application/json"):
            return 415, {"error": "Unsupported form format."}
        data = json.loads(rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            return 400, {"error": "Invalid form submission."}
        # Quietly accept the hidden honeypot field without sending spam.
        if str(data.get("website", "")).strip():
            return 200, {"ok": True}

        name = str(data.get("name", "")).strip()
        reply_email = str(data.get("email", "")).strip()
        topic = str(data.get("topic", "Joining the team")).strip()
        message = str(data.get("message", "")).strip()
        if not name or len(name) > 100:
            return 400, {"error": "Enter a name up to 100 characters."}
        if len(reply_email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", reply_email):
            return 400, {"error": "Enter a valid reply email address."}
        if not topic or len(topic) > 80:
            return 400, {"error": "Choose a valid message topic."}
        if not message or len(message) > 8000:
            return 400, {"error": "Write a message up to 8,000 characters."}

        forwarded_for = headers.get("X-Forwarded-For", "").split(",")[0].strip()
        ip = forwarded_for or client_ip or "unknown"
        now = time.monotonic()
        with _contact_lock:
            recent = [stamp for stamp in _contact_submissions.get(ip, []) if now - stamp < 600]
            if len(recent) >= 5:
                return 429, {"error": "Please wait a few minutes before sending another message."}
            recent.append(now)
            _contact_submissions[ip] = recent

        smtp_host = os.environ.get("CC_SMTP_HOST", "smtp.gmail.com")
        smtp_port = int(os.environ.get("CC_SMTP_PORT", "465"))
        smtp_user = os.environ.get("CC_SMTP_USER", CONTACT_TO)
        smtp_password = os.environ.get("CC_SMTP_PASSWORD", "")
        if not smtp_password:
            return 503, {"error": "Email delivery is not configured on this server yet. Please email us directly at ciphercartelofficial@gmail.com."}

        mail = EmailMessage()
        mail["From"] = smtp_user
        mail["To"] = CONTACT_TO
        mail["Reply-To"] = reply_email
        mail["Subject"] = f"Cipher Cartel contact — {topic}"
        mail.set_content(f"Name: {name}\nReply email: {reply_email}\nTopic: {topic}\n\n{message}")
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20) as smtp:
                smtp.login(smtp_user, smtp_password)
                smtp.send_message(mail)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.ehlo()
                smtp.login(smtp_user, smtp_password)
                smtp.send_message(mail)
        return 200, {"ok": True}
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return 400, {"error": "The form data was not valid. Please review it and try again."}
    except (OSError, smtplib.SMTPException):
        if log_fn:
            log_fn("Contact email delivery failed.")
        return 502, {"error": "We could not deliver your message just now. Please try again or email us directly."}


class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path != "/api/ctftime":
            return super().do_GET()
        status, payload = handle_ctftime_query(parsed.query)
        send_json_response(self, status, payload)

    def do_POST(self):
        if urlparse(self.path).path != "/api/contact":
            return send_json_response(self, 404, {"error": "Not found."})
        status, payload = handle_contact_request(
            self.headers,
            self.rfile,
            self.client_address[0],
            self.log_error,
        )
        send_json_response(self, status, payload)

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
