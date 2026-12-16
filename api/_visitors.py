from __future__ import annotations

import hmac
import ipaddress
import json
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from urllib.error import URLError
from urllib.parse import parse_qs, unquote
from urllib.request import Request, urlopen

MAX_RECORDS = 1000
MAX_GEO_CACHE = 500
VISIT_WINDOW_SECONDS = 300
MAX_VISITS_PER_WINDOW = 30
DEDUP_SECONDS = 30
IST_TZ = timezone(timedelta(hours=5, minutes=30))
_CONTROL_RE = re.compile(r"[\r\n\x00-\x1f\x7f]")
_DEFAULT_LOCAL_LOG = Path(__file__).resolve().parent.parent / "data" / "visitors.jsonl"
_TMP_LOG = Path("/tmp/cipher_cartel_visitors.jsonl")

_visit_lock = Lock()
_visit_rate: dict[str, list[float]] = {}
_last_seen: dict[tuple[str, str, str], float] = {}
_geo_lock = Lock()
_geo_cache: dict[str, dict] = {}
_rev_geo_cache: dict[tuple[float, float], dict] = {}


def _clean_text(value: str, limit: int) -> str:
    return _CONTROL_RE.sub(" ", str(value or "")).strip()[:limit]


def _normalize_ip_candidate(raw: str) -> str:
    candidate = raw.strip().strip('"').strip("'")
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1:candidate.index("]")]
    elif candidate.count(":") == 1 and "." in candidate:
        candidate = candidate.split(":", 1)[0]
    try:
        addr = ipaddress.ip_address(candidate)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(addr)
    except ValueError:
        return ""


def _resolve_client_ip(headers, fallback_ip: str) -> str:
    candidates: list[str] = []
    for name in ("X-Vercel-Forwarded-For", "CF-Connecting-IP", "True-Client-IP", "X-Real-IP", "X-Forwarded-For"):
        raw = headers.get(name, "")
        if raw:
            candidates.extend(part for part in raw.split(",") if part.strip())
    if fallback_ip:
        candidates.append(fallback_ip)

    first_valid = ""
    for raw_part in candidates:
        normalized = _normalize_ip_candidate(raw_part)
        if not normalized:
            continue
        if not first_valid:
            first_valid = normalized
        if _is_public_ip(normalized):
            return _clean_text(normalized, 64)
    return _clean_text(first_valid or fallback_ip or "unknown", 64)


def _parse_device(ua: str) -> tuple[str, str, str]:
    """Extract readable device form factor, OS, and browser from User-Agent."""
    if not ua:
        return "Unknown", "Unknown", "Unknown"
    low = ua.lower()
    if any(b in low for b in ("bot", "crawler", "spider", "curl/", "python-urllib", "wget/")):
        form = "Bot/CLI"
    elif "ipad" in low or "tablet" in low:
        form = "Tablet"
    elif "mobile" in low or "iphone" in low or ("android" in low and "mobile" in low):
        form = "Mobile"
    else:
        form = "Desktop"

    if "iphone" in low:
        os_name = "iOS (iPhone)"
    elif "ipad" in low:
        os_name = "iPadOS"
    elif "android" in low:
        m = re.search(r"Android\s+([0-9.]+)", ua, re.I)
        os_name = f"Android {m.group(1)}" if m else "Android"
    elif "windows nt 10.0" in low:
        os_name = "Windows 10/11"
    elif "windows" in low:
        os_name = "Windows"
    elif "mac os x" in low or "macintosh" in low:
        os_name = "macOS"
    elif "linux" in low:
        os_name = "Linux"
    else:
        os_name = "Other OS"

    if m := re.search(r"Edg/(\d+)", ua):
        browser = f"Edge {m.group(1)}"
    elif m := re.search(r"OPR/(\d+)", ua):
        browser = f"Opera {m.group(1)}"
    elif m := re.search(r"Firefox/(\d+)", ua):
        browser = f"Firefox {m.group(1)}"
    elif m := re.search(r"Chrome/(\d+)", ua):
        browser = f"Chrome {m.group(1)}"
    elif "safari" in low and (m := re.search(r"Version/(\d+)", ua)):
        browser = f"Safari {m.group(1)}"
    elif "curl/" in low:
        browser = "curl"
    elif "python-urllib" in low:
        browser = "Python urllib"
    else:
        browser = "Other"

    return form, os_name, browser


def _extract_vercel_geo(headers) -> dict:
    """Read Vercel edge GeoIP headers safely when running behind Vercel."""
    def h(name: str, limit: int = 80) -> str:
        raw = headers.get(name, "")
        return _clean_text(unquote(raw), limit) if raw else ""

    return {
        "country": h("X-Vercel-IP-Country", 16),
        "region": h("X-Vercel-IP-Country-Region", 64),
        "city": h("X-Vercel-IP-City", 80),
        "timezone": h("X-Vercel-IP-Timezone", 64),
        "lat": h("X-Vercel-IP-Latitude", 24),
        "lon": h("X-Vercel-IP-Longitude", 24),
    }


def _is_public_ip(ip_str: str) -> str | None:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return None
    if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved or addr.is_multicast:
        return None
    return str(addr)


def _fetch_json(url: str, timeout: float = 3.0) -> dict | None:
    req = Request(url, headers={"User-Agent": "CipherCartelAdmin/1.0"})
    with urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data if isinstance(data, dict) else None


def _lookup_ip_info(ip_str: str) -> dict:
    """Lookup ISP/carrier and GeoIP coordinates for a validated public IP with bounded caching."""
    normalized = _is_public_ip(ip_str)
    if not normalized:
        return {"carrier": "Local / Private network", "city": "Localhost", "country": ""}
    with _geo_lock:
        if normalized in _geo_cache:
            return _geo_cache[normalized]

    info: dict = {}
    try:
        data = _fetch_json(f"https://ipwho.is/{normalized}")
        if data and data.get("success") is True:
            conn = data.get("connection") or {}
            tz = data.get("timezone") or {}
            asn = conn.get("asn")
            info = {
                "country": _clean_text(data.get("country_code") or data.get("country") or "", 32),
                "region": _clean_text(data.get("region") or "", 64),
                "city": _clean_text(data.get("city") or "", 80),
                "postal": _clean_text(data.get("postal") or "", 24),
                "timezone": _clean_text(tz.get("id") or "", 64),
                "lat": _clean_text(str(data.get("latitude") or ""), 24),
                "lon": _clean_text(str(data.get("longitude") or ""), 24),
                "carrier": _clean_text(conn.get("isp") or conn.get("org") or "", 100),
                "org": _clean_text(conn.get("org") or "", 100),
                "asn": f"AS{asn}" if asn else "",
            }
    except (URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
        info = {}

    if not info.get("lat") or not info.get("lon"):
        try:
            fb = _fetch_json(f"https://ipapi.co/{normalized}/json/")
            if fb and not fb.get("error"):
                asn_val = str(fb.get("asn") or "").strip()
                info = {
                    "country": info.get("country") or _clean_text(fb.get("country_code") or fb.get("country") or "", 32),
                    "region": info.get("region") or _clean_text(fb.get("region") or "", 64),
                    "city": info.get("city") or _clean_text(fb.get("city") or "", 80),
                    "postal": info.get("postal") or _clean_text(fb.get("postal") or "", 24),
                    "timezone": info.get("timezone") or _clean_text(fb.get("timezone") or "", 64),
                    "lat": _clean_text(str(fb.get("latitude") or ""), 24),
                    "lon": _clean_text(str(fb.get("longitude") or ""), 24),
                    "carrier": info.get("carrier") or _clean_text(fb.get("org") or "", 100),
                    "org": info.get("org") or _clean_text(fb.get("org") or "", 100),
                    "asn": info.get("asn") or _clean_text(asn_val if asn_val.upper().startswith("AS") else (f"AS{asn_val}" if asn_val else ""), 32),
                }
        except (URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
            pass

    if info:
        with _geo_lock:
            if len(_geo_cache) >= MAX_GEO_CACHE:
                _geo_cache.clear()
            _geo_cache[normalized] = info
    return info


def _reverse_geocode_gps(coords: tuple[float, float]) -> dict:
    """Reverse-geocode browser GPS coordinates into street/locality/city/state/address."""
    lat, lon = coords
    key = (round(lat, 5), round(lon, 5))
    with _geo_lock:
        if key in _rev_geo_cache:
            return _rev_geo_cache[key]

    result: dict = {}
    try:
        req = Request(
            f"https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={lat:.6f}&lon={lon:.6f}&zoom=18&addressdetails=1",
            headers={"User-Agent": "CipherCartelAdmin/1.0 (ciphercartelcollab@gmail.com)"},
        )
        with urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict):
            addr = data.get("address") or {}
            house_no = addr.get("house_number") or ""
            place = (
                addr.get("building")
                or addr.get("amenity")
                or addr.get("shop")
                or addr.get("office")
                or addr.get("tourism")
                or addr.get("leisure")
                or ""
            )
            road = (
                addr.get("road")
                or addr.get("pedestrian")
                or addr.get("street")
                or addr.get("footway")
                or addr.get("residential")
                or addr.get("path")
                or ""
            )
            street_road = f"{house_no} {road}".strip() if house_no and road else road
            street_parts = [p for p in (place, street_road or house_no) if p]
            street = _clean_text(", ".join(dict.fromkeys(street_parts)), 140)
            locality = (
                addr.get("neighbourhood")
                or addr.get("suburb")
                or addr.get("village")
                or addr.get("town")
                or addr.get("city_district")
                or addr.get("city")
                or ""
            )
            city = addr.get("city") or addr.get("town") or addr.get("village") or addr.get("suburb") or ""
            district = addr.get("state_district") or addr.get("county") or ""
            state = addr.get("state") or ""
            postcode = addr.get("postcode") or ""
            cc = str(addr.get("country_code") or "").upper()
            parts = [p for p in (street, locality, city or district, state, postcode, cc) if p]
            result = {
                "location": ", ".join(dict.fromkeys(parts)),
                "street": street,
                "address": _clean_text(data.get("display_name") or ", ".join(dict.fromkeys(parts)), 280),
                "city": _clean_text(city or locality or district, 80),
                "region": _clean_text(state, 64),
                "country": _clean_text(cc, 16),
            }
    except (URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
        result = {}

    if result:
        with _geo_lock:
            if len(_rev_geo_cache) >= MAX_GEO_CACHE:
                _rev_geo_cache.clear()
            _rev_geo_cache[key] = result
    return result


def _format_time_ist(iso_ts: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IST_TZ).strftime("%Y-%m-%d %H:%M:%S IST")
    except ValueError:
        return iso_ts


def _enrich_record(record: dict, geo_by_ip: dict[str, dict], rev_by_gps: dict[tuple[float, float], dict]) -> dict:
    ip = str(record.get("ip") or "")
    geo = geo_by_ip.get(ip, {})
    ua = str(record.get("user_agent") or "")
    form, os_name, browser = _parse_device(ua)
    device_summary = record.get("device") or f"{form} · {os_name} · {browser}"
    carrier = record.get("carrier") or geo.get("carrier") or geo.get("org") or "Unknown"
    tz = record.get("timezone") or geo.get("timezone") or ""

    gps_lat = record.get("gps_lat")
    gps_lon = record.get("gps_lon")
    has_gps = isinstance(gps_lat, (int, float)) and isinstance(gps_lon, (int, float))

    if has_gps:
        rev = rev_by_gps.get((float(gps_lat), float(gps_lon)), {})
        country = rev.get("country") or record.get("country") or geo.get("country") or ""
        region = rev.get("region") or record.get("region") or geo.get("region") or ""
        city = rev.get("city") or record.get("city") or geo.get("city") or ""
        postal = geo.get("postal") or ""
        latitude = round(float(gps_lat), 6)
        longitude = round(float(gps_lon), 6)
        coords = f"{latitude:.6f}, {longitude:.6f}"
        map_url = f"https://www.google.com/maps?q={latitude:.6f},{longitude:.6f}"
        location = rev.get("location") or coords
        street = rev.get("street") or ""
        address = rev.get("address") or ""
        accuracy_m = record.get("gps_accuracy_m")
        location_source = "browser-gps"
    else:
        country = record.get("country") or geo.get("country") or ""
        region = record.get("region") or geo.get("region") or ""
        city = record.get("city") or geo.get("city") or ""
        postal = record.get("postal") or geo.get("postal") or ""
        lat = record.get("lat") or geo.get("lat") or ""
        lon = record.get("lon") or geo.get("lon") or ""
        loc_parts = [p for p in (city, region, country) if p]
        location = ", ".join(dict.fromkeys(loc_parts)) or "Unknown"
        street = ""
        address = ""
        accuracy_m = None
        location_source = "ip-geoip"
        latitude = None
        longitude = None
        coords = ""
        map_url = ""
        try:
            if lat and lon:
                lat_f = float(lat)
                lon_f = float(lon)
                if math.isfinite(lat_f) and math.isfinite(lon_f):
                    latitude = round(lat_f, 4)
                    longitude = round(lon_f, 4)
                    coords = f"{lat_f:.4f}, {lon_f:.4f}"
                    map_url = f"https://www.google.com/maps?q={lat_f:.4f},{lon_f:.4f}"
        except ValueError:
            latitude = None
            longitude = None
            coords = ""
            map_url = ""

    ts = str(record.get("timestamp") or "")
    return {
        "timestamp": ts,
        "time_ist": _format_time_ist(ts),
        "ip": ip,
        "route": record.get("route") or "/",
        "location_source": location_source,
        "location": location,
        "street": street,
        "address": address,
        "city": city,
        "region": region,
        "country": country,
        "postal": postal,
        "timezone": tz,
        "latitude": latitude,
        "longitude": longitude,
        "coords": coords,
        "accuracy_m": accuracy_m,
        "map_url": map_url,
        "carrier": carrier,
        "org": geo.get("org") or "",
        "asn": geo.get("asn") or "",
        "device": device_summary,
        "os": record.get("os") or os_name,
        "browser": record.get("browser") or browser,
        "user_agent": ua,
    }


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


def _parse_gps(raw_gps) -> dict:
    if not isinstance(raw_gps, dict):
        return {}
    try:
        lat = float(raw_gps.get("lat"))
        lon = float(raw_gps.get("lon"))
    except (TypeError, ValueError):
        return {}
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        return {}
    out = {"gps_lat": round(lat, 6), "gps_lon": round(lon, 6)}
    raw_acc = raw_gps.get("accuracy")
    if raw_acc is not None:
        try:
            acc = float(raw_acc)
            if math.isfinite(acc) and 0 <= acc <= 100000:
                out["gps_accuracy_m"] = round(acc, 1)
        except (TypeError, ValueError):
            pass
    return out


def record_visit(headers, rfile, client_ip: str) -> tuple[int, dict]:
    """Silently record visitor IP, time, GeoIP headers, and device details."""
    route = "/"
    try:
        length = int(headers.get("Content-Length", "0"))
    except ValueError:
        length = 0
    if 0 < length <= 2048 and headers.get("Content-Type", "").lower().startswith("application/json"):
        try:
            body = json.loads(rfile.read(length).decode("utf-8"))
            if isinstance(body, dict):
                if body.get("route"):
                    route = _clean_text(str(body.get("route")), 64) or "/"
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass

    ip = _resolve_client_ip(headers, client_ip)
    ua = _clean_text(headers.get("User-Agent", ""), 200)
    form, os_name, browser = _parse_device(ua)
    v_geo = _extract_vercel_geo(headers)
    now_mono = time.monotonic()

    with _visit_lock:
        for key in [k for k, stamps in _visit_rate.items() if not any(now_mono - s < VISIT_WINDOW_SECONDS for s in stamps)]:
            del _visit_rate[key]
        for pair in [p for p, ts in _last_seen.items() if now_mono - ts >= DEDUP_SECONDS]:
            del _last_seen[pair]

        recent = [s for s in _visit_rate.get(ip, []) if now_mono - s < VISIT_WINDOW_SECONDS]
        if len(recent) >= MAX_VISITS_PER_WINDOW:
            return 204, {}
        if now_mono - _last_seen.get((ip, route, "visit"), -1e9) < DEDUP_SECONDS:
            return 204, {}
        recent.append(now_mono)
        _visit_rate[ip] = recent
        _last_seen[(ip, route, "visit")] = now_mono

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ip": ip,
        "route": route,
        "device": f"{form} · {os_name} · {browser}",
        "os": os_name,
        "browser": browser,
        "user_agent": ua,
        **{k: v for k, v in v_geo.items() if v},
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
    """Return enriched visitor logs (time, location, device, carrier) for an authorized admin."""
    ok, status, err = _authorize_admin(headers)
    if not ok:
        return status, err

    try:
        query = parse_qs(query_string)
        limit = int(query.get("limit", ["100"])[0])
        limit = max(1, min(MAX_RECORDS, limit))
    except ValueError:
        return 400, {"error": "Invalid limit parameter."}

    raw_visitors: list[dict] = []
    if _upstash_config():
        try:
            res = _upstash_pipeline([["LRANGE", "cc:visitors", 0, limit - 1]])
            raw_items = res[0].get("result") if isinstance(res, list) and res and isinstance(res[0], dict) else []
            if not isinstance(raw_items, list):
                raw_items = []
            for raw in raw_items:
                try:
                    item = json.loads(raw)
                    if isinstance(item, dict):
                        raw_visitors.append(item)
                except (TypeError, json.JSONDecodeError):
                    continue
            storage = "upstash-redis"
        except (URLError, TimeoutError, json.JSONDecodeError, OSError, IndexError, KeyError, TypeError, AttributeError):
            return 502, {"error": "Could not read visitor store."}
    else:
        with _visit_lock:
            raw_visitors, storage = _read_local_records(limit)

    unique_ip_list = list(dict.fromkeys(str(v.get("ip") or "") for v in raw_visitors if v.get("ip")))
    gps_pairs = list(dict.fromkeys(
        (float(v["gps_lat"]), float(v["gps_lon"]))
        for v in raw_visitors
        if isinstance(v.get("gps_lat"), (int, float)) and isinstance(v.get("gps_lon"), (int, float))
    ))
    with ThreadPoolExecutor(max_workers=4) as pool:
        geo_results = list(pool.map(_lookup_ip_info, unique_ip_list))
        rev_results = list(pool.map(_reverse_geocode_gps, gps_pairs))
    geo_by_ip = dict(zip(unique_ip_list, geo_results))
    rev_by_gps = dict(zip(gps_pairs, rev_results))

    visitors = [_enrich_record(record, geo_by_ip, rev_by_gps) for record in raw_visitors]
    result = {
        "storage": storage,
        "count": len(visitors),
        "unique_ips": len(unique_ip_list),
        "visitors": visitors,
    }
    if query.get("check", [""])[0] == "smtp":
        from api._core import check_smtp_connection
        result["smtp_check"] = check_smtp_connection()
    return 200, result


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
