"""Shared helpers: HTTP with retries, robust time parsing, rounding."""
from __future__ import annotations
import datetime as dt, re, time
import requests

try:
    from zoneinfo import ZoneInfo
    ET, HST = ZoneInfo("America/New_York"), ZoneInfo("Pacific/Honolulu")
except Exception:  # pragma: no cover
    ET, HST = dt.timezone(dt.timedelta(hours=-5)), dt.timezone(dt.timedelta(hours=-10))

UTC = dt.timezone.utc
_s = requests.Session()
_s.headers.update({"User-Agent": "tek-casino-sim/1.0"})
_s.mount("https://", requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32))

ERRORS: list = []        # (url, error) of requests that finally failed; reported in gaps


def get_json(url, params=None, tries=3, timeout=30):
    last = None
    for i in range(tries):
        try:
            r = _s.get(url, params=params, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}"
            if r.status_code in (400, 401, 403, 404):
                break
        except Exception as e:
            last = repr(e)[:200]
        time.sleep(1.0 + i)
    ERRORS.append((url, last))
    return None


def get_bytes(url, timeout=120, tries=3):
    last = None
    for i in range(tries):
        try:
            r = _s.get(url, timeout=timeout)
            if r.status_code == 200:
                return r.content
            last = f"HTTP {r.status_code}"
        except Exception as e:
            last = repr(e)[:200]
        time.sleep(2 + i)
    ERRORS.append((url, last))
    return None


_HUMAN = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{1,2}):(\d{2})\s*(AM|PM)?.*?\(UTC([+-]\d{2}):(\d{2})\)")


def parse_time(s):
    """ISO 8601 ('2026-12-28T03:30Z', '...+00:00') -> aware UTC datetime. Also accepts the
    'Mon 2026-12-28 5:30 PM HST (UTC-10:00)' rendering. None if unparseable."""
    if not s:
        return None
    s = str(s).strip()
    m = _HUMAN.search(s)
    if m:
        d, hh, mm, ap, oh, om = m.groups()
        h = int(hh) % 12 + (12 if ap == "PM" else 0) if ap else int(hh)
        sign = -1 if oh.startswith("-") else 1
        tz = dt.timezone(sign * dt.timedelta(hours=abs(int(oh)), minutes=int(om)))
        return dt.datetime.fromisoformat(f"{d}T{h:02d}:{mm}:00").replace(tzinfo=tz).astimezone(UTC)
    try:
        t = s.replace("Z", "+00:00")
        if re.match(r".*T\d{2}:\d{2}\+", t) or re.match(r".*T\d{2}:\d{2}$", t):
            t = t.replace("+", ":00+", 1) if re.match(r".*T\d{2}:\d{2}\+", t) else t + ":00"
        x = dt.datetime.fromisoformat(t)
        return (x if x.tzinfo else x.replace(tzinfo=UTC)).astimezone(UTC)
    except Exception:
        return None


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def hst_str(t):
    """'Mon Dec 28, 5:30 PM HST'"""
    if not t:
        return None
    h = t.astimezone(HST)
    return h.strftime("%a %b %-d, %-I:%M %p HST")


def now_utc():
    return dt.datetime.now(UTC)


def r(x, n=3):
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    if x != x:  # NaN
        return None
    return round(x, n)


def div(a, b, n=3):
    try:
        if a is None or b is None or float(b) == 0:
            return None
        return r(float(a) / float(b), n)
    except (TypeError, ValueError):
        return None


def norm(s):
    s = (s or "").lower().replace("&", "and")
    s = re.sub(r"\bst\.?$", "state", s.strip())
    return re.sub(r"[^a-z0-9]", "", s)
