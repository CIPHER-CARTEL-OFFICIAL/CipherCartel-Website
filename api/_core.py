from __future__ import annotations

import hashlib
import json
import os
import re
import smtplib
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs
from urllib.request import Request, urlopen

from api._visitors import _resolve_client_ip, _upstash_config, _upstash_pipeline

TEAM_ID = 445511
CACHE_SECONDS = 300
CONTACT_TO = "ciphercartelcollab@gmail.com"
RESEND_CUSTOM_FROM = "Cipher Cartel <contact@mail.ciphercartel-team.in>"
RESEND_FALLBACK_FROM = "Cipher Cartel <onboarding@resend.dev>"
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
    if not isinstance(team, dict) or not isinstance(season, dict):
        raise ValueError("Unexpected CTFtime payload")
    rows = []
    for event_id, event in season.items():
        if not isinstance(event, dict):
            continue
        scores = event.get("scores") or []
        if not isinstance(scores, list):
            continue
        for score in scores:
            if not isinstance(score, dict):
                continue
            try:
                score_team_id = int(score.get("team_id", -1))
            except (TypeError, ValueError):
                continue
            if score_team_id != TEAM_ID:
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
            data = fetch_json(f"https://ctftime.org/api/v1/events/{event_id}/")
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    with ThreadPoolExecutor(max_workers=6) as pool:
        details = list(pool.map(event_details, dict.fromkeys(row["event_id"] for row in rows)))
    event_info = {str(info.get("id")): info for info in details if info.get("id") is not None}
    for row in rows:
        info = event_info.get(row["event_id"], {})
        reported_participants = int(info.get("participants") or 0)
        row["participants"] = max(reported_participants, row["participants"], row["place"])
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


def _clean_smtp_secret(raw: str) -> str:
    val = str(raw or "").strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1].strip()
    return val


def _smtp_connect_and_run(host: str, port: int, user: str, password: str, action) -> None:
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=8, context=ctx) as smtp:
            smtp.login(user, password)
            action(smtp)
    else:
        with smtplib.SMTP(host, port, timeout=8) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ctx)
            smtp.ehlo()
            smtp.login(user, password)
            action(smtp)


def _run_smtp_with_fallback(action) -> None:
    smtp_host = (os.environ.get("CC_SMTP_HOST") or "smtp.gmail.com").strip()
    smtp_user = (os.environ.get("CC_SMTP_USER") or CONTACT_TO).strip()
    smtp_password = _clean_smtp_secret(os.environ.get("CC_SMTP_PASSWORD", ""))
    smtp_port = int((os.environ.get("CC_SMTP_PORT") or "465").strip())

    ports = [smtp_port] + ([587] if smtp_port == 465 else ([465] if smtp_port == 587 else []))
    pw_candidates = [smtp_password]
    if smtp_host.lower() == "smtp.gmail.com" and " " in smtp_password:
        pw_candidates.append(smtp_password.replace(" ", ""))

    last_exc: Exception | None = None
    for idx, port in enumerate(ports):
        for pw in pw_candidates:
            try:
                _smtp_connect_and_run(smtp_host, port, smtp_user, pw, action)
                return
            except smtplib.SMTPAuthenticationError as exc:
                last_exc = exc
                continue
            except (OSError, smtplib.SMTPException, ValueError) as exc:
                last_exc = exc
                break
        if isinstance(last_exc, smtplib.SMTPAuthenticationError) or idx == len(ports) - 1:
            break
    if last_exc is not None:
        raise last_exc


def _send_via_resend(
    api_key: str,
    from_addr: str,
    to_addr: str,
    reply_email: str,
    subject: str,
    text_body: str,
    idempotency_key: str = "",
) -> dict:
    payload = json.dumps({
        "from": from_addr,
        "to": [to_addr],
        "reply_to": reply_email,
        "subject": subject,
        "text": text_body,
    }).encode("utf-8")
    req_headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "CipherCartelContact/1.0",
    }
    if idempotency_key:
        req_headers["Idempotency-Key"] = idempotency_key
    req = Request(
        "https://api.resend.com/emails",
        data=payload,
        headers=req_headers,
        method="POST",
    )
    with urlopen(req, timeout=10) as resp:
        if resp.status < 200 or resp.status >= 300:
            raise URLError(f"Resend returned HTTP {resp.status}")
        try:
            body = json.loads(resp.read().decode("utf-8"))
            return body if isinstance(body, dict) else {}
        except json.JSONDecodeError:
            return {}


def _save_last_contact_status(status_obj: dict) -> None:
    if not _upstash_config():
        return
    try:
        payload = json.dumps({
            **status_obj,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }, separators=(",", ":"))
        _upstash_pipeline([["SET", "cc:last_contact_status", payload, "EX", 86400]])
    except (URLError, TimeoutError, json.JSONDecodeError, OSError):
        pass


def _read_last_contact_status() -> dict | None:
    if not _upstash_config():
        return None
    try:
        res = _upstash_pipeline([["GET", "cc:last_contact_status"]])
        raw = res[0].get("result") if isinstance(res, list) and res and isinstance(res[0], dict) else None
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
    except (URLError, TimeoutError, json.JSONDecodeError, OSError, IndexError, KeyError, TypeError, AttributeError):
        pass
    return None


def check_smtp_connection() -> dict:
    """Admin-only health check verifying configured contact delivery channels without sending."""
    resend_key = _clean_smtp_secret(os.environ.get("RESEND_API_KEY") or os.environ.get("CC_RESEND_API_KEY") or "")
    last_delivery = _read_last_contact_status()
    if resend_key:
        info = {"ok": True, "provider": "resend-https", "port": 443, "to": CONTACT_TO}
        if last_delivery:
            info["last_delivery"] = last_delivery
        try:
            req = Request(
                "https://api.resend.com/domains",
                headers={"Authorization": f"Bearer {resend_key}", "User-Agent": "CipherCartelContact/1.0"},
            )
            with urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            domains = data.get("data") if isinstance(data, dict) else None
            if isinstance(domains, list):
                match = next((d for d in domains if isinstance(d, dict) and d.get("name") == "mail.ciphercartel-team.in"), None)
                info["domain"] = match.get("name") if match else None
                info["domain_status"] = match.get("status") if match else "not_added"
        except HTTPError as exc:
            info["key_scope"] = "sending-only" if exc.code == 401 else f"http_{exc.code}"
        except (URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
            pass
        return info
    smtp_host = (os.environ.get("CC_SMTP_HOST") or "smtp.gmail.com").strip()
    smtp_user = (os.environ.get("CC_SMTP_USER") or CONTACT_TO).strip()
    smtp_password = _clean_smtp_secret(os.environ.get("CC_SMTP_PASSWORD", ""))
    try:
        smtp_port = int((os.environ.get("CC_SMTP_PORT") or "465").strip())
    except ValueError:
        return {"ok": False, "host": smtp_host, "error_type": "ValueError", "detail": "Invalid CC_SMTP_PORT"}
    if not smtp_password:
        return {"ok": False, "host": smtp_host, "port": smtp_port, "error_type": "MissingPassword", "detail": "CC_SMTP_PASSWORD is empty"}
    try:
        _run_smtp_with_fallback(lambda smtp: smtp.noop())
        return {"ok": True, "provider": "smtp", "host": smtp_host, "port": smtp_port, "user": smtp_user}
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        return {
            "ok": False,
            "provider": "smtp",
            "host": smtp_host,
            "port": smtp_port,
            "user": smtp_user,
            "error_type": type(exc).__name__,
            "detail": _CONTROL_CHARS_RE.sub(" ", str(exc))[:240],
        }


def handle_contact_request(headers, rfile, client_ip: str, log_fn=None) -> tuple[int, dict]:
    """Validate and deliver a contact form submission via configured Resend HTTPS API or SMTP."""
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

    resend_key = _clean_smtp_secret(os.environ.get("RESEND_API_KEY") or os.environ.get("CC_RESEND_API_KEY") or "")
    smtp_host = (os.environ.get("CC_SMTP_HOST") or "smtp.gmail.com").strip()
    smtp_user = (os.environ.get("CC_SMTP_USER") or CONTACT_TO).strip()
    smtp_password = _clean_smtp_secret(os.environ.get("CC_SMTP_PASSWORD", ""))
    if not resend_key:
        try:
            int((os.environ.get("CC_SMTP_PORT") or "465").strip())
        except ValueError:
            if log_fn:
                log_fn("%s", "Invalid CC_SMTP_PORT configuration.")
            return 503, {"error": f"Email delivery is temporarily unavailable. Please email us directly at {CONTACT_TO}."}
        if not smtp_password:
            return 503, {"error": f"Email delivery is not configured on this server yet. Please email us directly at {CONTACT_TO}."}

    ip = _resolve_client_ip(headers, client_ip)
    now = time.monotonic()
    with _contact_lock:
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

    subject = f"Cipher Cartel contact — {topic}"
    text_body = f"Name: {name}\nReply email: {reply_email}\nTopic: {topic}\n\n{message}"

    if resend_key:
        configured_from = os.environ.get("CC_RESEND_FROM", "").strip()
        from_candidates = [configured_from] if configured_from else [RESEND_CUSTOM_FROM, RESEND_FALLBACK_FROM]
        minute_bucket = int(time.time() // 60)
        digest = hashlib.sha256(f"{name}|{reply_email}|{topic}|{message}|{minute_bucket}".encode("utf-8")).hexdigest()[:24]
        for idx, candidate_from in enumerate(from_candidates):
            idem_key = f"cc-contact-{digest}-{idx}"
            for rate_attempt in range(2):
                try:
                    resp_obj = _send_via_resend(resend_key, candidate_from, CONTACT_TO, reply_email, subject, text_body, idempotency_key=idem_key)
                    _save_last_contact_status({
                        "ok": True,
                        "provider": "resend-https",
                        "from": candidate_from,
                        "email_id": str(resp_obj.get("id") or ""),
                    })
                    return 200, {"ok": True}
                except HTTPError as exc:
                    err_body = ""
                    try:
                        err_body = _CONTROL_CHARS_RE.sub(" ", exc.read().decode("utf-8", errors="replace"))[:240]
                    except OSError:
                        pass
                    if exc.code == 429 and rate_attempt == 0:
                        retry_after = 0.7
                        raw_retry = exc.headers.get("Retry-After") if exc.headers else None
                        if raw_retry:
                            try:
                                retry_after = max(0.7, min(2.5, float(raw_retry)))
                            except ValueError:
                                pass
                        time.sleep(retry_after)
                        continue
                    if log_fn:
                        log_fn("%s", f"Resend HTTP {exc.code} for {candidate_from}: {err_body}")
                    _save_last_contact_status({
                        "ok": False,
                        "provider": "resend-https",
                        "from": candidate_from,
                        "http_code": exc.code,
                        "detail": err_body,
                    })
                    if idx == 0 and len(from_candidates) > 1 and exc.code in (403, 422):
                        time.sleep(0.6)
                        break
                    return 502, {"error": "We could not deliver your message just now. Please try again or email us directly."}
                except (URLError, TimeoutError, OSError, ValueError) as exc:
                    if log_fn:
                        log_fn("%s", f"Resend contact delivery failed ({type(exc).__name__}): {exc}")
                    _save_last_contact_status({
                        "ok": False,
                        "provider": "resend-https",
                        "from": candidate_from,
                        "error_type": type(exc).__name__,
                        "detail": _CONTROL_CHARS_RE.sub(" ", str(exc))[:240],
                    })
                    return 502, {"error": "We could not deliver your message just now. Please try again or email us directly."}
        return 502, {"error": "We could not deliver your message just now. Please try again or email us directly."}

    try:
        mail = EmailMessage()
        mail["From"] = smtp_user
        mail["To"] = CONTACT_TO
        mail["Reply-To"] = reply_email
        mail["Subject"] = subject
        mail.set_content(text_body)
        _run_smtp_with_fallback(lambda smtp: smtp.send_message(mail))
        return 200, {"ok": True}
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        if log_fn:
            log_fn("%s", f"Contact email delivery failed ({type(exc).__name__}): {exc}")
        return 502, {"error": "We could not deliver your message just now. Please try again or email us directly."}
