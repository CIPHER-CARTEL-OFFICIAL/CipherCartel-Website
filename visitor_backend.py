from __future__ import annotations

import hmac
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from urllib.error import URLError
from urllib.parse import parse_qs
from urllib.request import Request, urlopen

MAX_RECORDS = 1000
VISIT_WINDOW_SECONDS = 300
MAX_VISITS_PER_WINDOW = 30
DEDUP_SECONDS = 30
_CONTROL_RE = re.compile(r"[\r\n\x00-\x1f\x7f]")
_DEFAULT_LOCAL_LOG = Path(__file__).resolve().parent / "data" / "visitors.jsonl"
_TMP_LOG = Path("/tmp/cipher_cartel_visitors.jsonl")

_visit_lock = Lock()
_visit_rate: dict[str, list[float]] = {}
_last_seen: dict[tuple[str, str], float] = {}


def _clean_text(value: str, limit: int) -> str:
    return _CONTROL_RE.sub(" ", str(value or "")).strip()[:limit]


def _resolve_client_ip(headers, fallback_ip: str) -> str:
    vercel_ip = (headers.get("X-Vercel-Forwarded-For") or headers.get("X-Real-IP") or "").split(",")[0].strip()
    return _clean_text(vercel_ip or fallback_ip or "unknown", 64)


def _upstash_config() -> tuple[str, str] | None:
    url = (os.environ.get("UPSTASH_REDIS_REST_URL") or os.environ.get("KV_REST_API_URL") or "").strip().rstrip("/")
    token = (os.environ.get("UPSTASH_REDIS_REST_TOKEN") or os.environ.get("KV_REST_API_TOKEN") or "").strip()
    if url and token:
        return url, token
    return None


def _upstash_pipeline(commands: list[list[str | int]]) -> list[dict]:
    cfg = _upstash_config()
    if not cfg:
        raise RuntimeError("Upstash Redis is not configured")
    url, token = cfg
    body = json.dumps(commands).encode("utf-8")
    req = Request(
        f"{url}/pipeline",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(req, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def _local_log_path() -> Path:
    custom = os.environ.get("CC_VISITOR_LOG", "").strip()
    if custom:
        return Path(custom)
    try:
        _DEFAULT_LOCAL_LOG.parent.mkdir(parents=True, exist_ok=True)
        return _DEFAULT_LOCAL_LOG
    except OSError:
        return _TMP_LOG


def _append_local_record(record: dict) -> str:
    path = _local_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line)
    return "tmp-file" if path == _TMP_LOG else "local-file"


def _read_local_records(limit: int) -> tuple[list[dict], str]:
    path = _local_log_path()
    storage = "tmp-file" if path == _TMP_LOG else "local-file"
    if not path.exists():
        return [], storage
    records: list[dict] = []
    with path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                item = json.loads(raw_line)
                if isinstance(item, dict):
                    records.append(item)
            except json.JSONDecodeError:
                continue
    records.reverse()
    return records[:limit], storage


def _clear_local_records() -> str:
    path = _local_log_path()
    storage = "tmp-file" if path == _TMP_LOG else "local-file"
    if path.exists():
        path.unlink()
    return storage


def record_visit(headers, rfile, client_ip: str) -> tuple[int, dict]:
    """Silently record a visitor IP, route, and user-agent without returning PII."""
    route = "/"
    try:
        length = int(headers.get("Content-Length", "0"))
    except ValueError:
        length = 0
    if 0 < length <= 2048 and headers.get("Content-Type", "").lower().startswith("application/json"):
        try:
            body = json.loads(rfile.read(length).decode("utf-8"))
            if isinstance(body, dict) and body.get("route"):
                route = _clean_text(str(body.get("route")), 64) or "/"
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass

    ip = _resolve_client_ip(headers, client_ip)
    ua = _clean_text(headers.get("User-Agent", ""), 200)
    now_mono = time.monotonic()

    with _visit_lock:
        # Prune stale rate/dedup entries to keep memory bounded.
        for key in [k for k, stamps in _visit_rate.items() if not any(now_mono - s < VISIT_WINDOW_SECONDS for s in stamps)]:
            del _visit_rate[key]
        for pair in [p for p, ts in _last_seen.items() if now_mono - ts >= DEDUP_SECONDS]:
            del _last_seen[pair]

        recent = [s for s in _visit_rate.get(ip, []) if now_mono - s < VISIT_WINDOW_SECONDS]
        if len(recent) >= MAX_VISITS_PER_WINDOW:
            return 204, {}
        if now_mono - _last_seen.get((ip, route), -1e9) < DEDUP_SECONDS:
            return 204, {}
        recent.append(now_mono)
        _visit_rate[ip] = recent
        _last_seen[(ip, route)] = now_mono

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ip": ip,
        "route": route,
        "user_agent": ua,
    }

    if _upstash_config():
        try:
            serialized = json.dumps(record, separators=(",", ":"))
            _upstash_pipeline([
                ["LPUSH", "cc:visitors", serialized],
                ["LTRIM", "cc:visitors", 0, MAX_RECORDS - 1],
            ])
            return 204, {}
        except (URLError, TimeoutError, json.JSONDecodeError, OSError):
            pass

    with _visit_lock:
        _append_local_record(record)
    return 204, {}


def _authorize_admin(headers) -> tuple[bool, int, dict]:
    expected = os.environ.get("CC_ADMIN_TOKEN", "").strip()
    if not expected:
        return False, 503, {"error": "Admin visitor endpoint is not configured."}
    auth = headers.get("Authorization", "").strip()
    if not auth.startswith("Bearer "):
        return False, 401, {"error": "Unauthorized."}
    provided = auth[7:].strip()
    if not provided or not hmac.compare_digest(provided, expected):
        return False, 401, {"error": "Unauthorized."}
    return True, 200, {}


def handle_admin_visitors_get(headers, query_string: str) -> tuple[int, dict]:
    """Return recorded visitor IPs only to requests presenting a valid CC_ADMIN_TOKEN."""
    ok, status, err = _authorize_admin(headers)
    if not ok:
        return status, err

    try:
        query = parse_qs(query_string)
        limit = int(query.get("limit", ["100"])[0])
        limit = max(1, min(MAX_RECORDS, limit))
    except ValueError:
        return 400, {"error": "Invalid limit parameter."}

    if _upstash_config():
        try:
            res = _upstash_pipeline([["LRANGE", "cc:visitors", 0, limit - 1]])
            raw_items = res[0].get("result") or []
            visitors = []
            for raw in raw_items:
                try:
                    visitors.append(json.loads(raw))
                except (TypeError, json.JSONDecodeError):
                    continue
            unique_ips = len({v.get("ip") for v in visitors if v.get("ip")})
            return 200, {
                "storage": "upstash-redis",
                "count": len(visitors),
                "unique_ips": unique_ips,
                "visitors": visitors,
            }
        except (URLError, TimeoutError, json.JSONDecodeError, OSError, IndexError, KeyError):
            return 502, {"error": "Could not read visitor store."}

    with _visit_lock:
        visitors, storage = _read_local_records(limit)
    unique_ips = len({v.get("ip") for v in visitors if v.get("ip")})
    return 200, {
        "storage": storage,
        "count": len(visitors),
        "unique_ips": unique_ips,
        "visitors": visitors,
    }


def handle_admin_visitors_delete(headers) -> tuple[int, dict]:
    """Clear stored visitor IP logs for an authenticated admin."""
    ok, status, err = _authorize_admin(headers)
    if not ok:
        return status, err

    if _upstash_config():
        try:
            _upstash_pipeline([["DEL", "cc:visitors"]])
            return 200, {"ok": True, "storage": "upstash-redis"}
        except (URLError, TimeoutError, json.JSONDecodeError, OSError):
            return 502, {"error": "Could not clear visitor store."}

    with _visit_lock:
        storage = _clear_local_records()
    return 200, {"ok": True, "storage": storage}
