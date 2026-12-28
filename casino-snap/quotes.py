"""Public Kalshi / Polymarket US order-book readers for the TEK CASINO snapshot job.
Same read logic as the TEK engine's tekpro/exchanges.py (Kalshi Trade API v2 and the Polymarket US gateway,
both public, no keys). Prices in cents; anything unreachable -> None (never faked)."""
from __future__ import annotations
import datetime as dt
import os, re, time
import requests

DEPTH_BAND_CENTS = 5.0
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
POLY = "https://gateway.polymarket.us"
_s = requests.Session()
_s.headers.update({"User-Agent": "tekpro-engine/1.0"})


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def iso(t=None):
    t = t or now_utc()
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _get(url, params=None, headers=None, timeout=15):
    for i in range(3):
        try:
            r = _s.get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 401, 403, 404):
                return None
        except Exception:
            pass
        time.sleep(1 + i)
    return None


def _norm(s):
    return re.sub(r"[^a-z]", "", (s or "").lower())


# ------------------------------------------------------------------ Kalshi
def kalshi_markets():
    out, cursor = [], None
    for _ in range(10):
        p = {"series_ticker": "KXNBAGAME", "limit": 200}
        if cursor:
            p["cursor"] = cursor
        d = _get(f"{KALSHI}/markets", p)
        if not d:
            break
        out += d.get("markets", [])
        cursor = d.get("cursor")
        if not cursor:
            break
    return out


KALSHI_ABBR = {"GS": "GSW", "NY": "NYK", "SA": "SAS", "NO": "NOP", "UTAH": "UTA", "WSH": "WAS"}


def _kalshi_team_match(m, team):
    ab = KALSHI_ABBR.get(team["abbreviation"], team["abbreviation"])
    if m.get("ticker", "").rsplit("-", 1)[-1] == ab:
        return True
    sub = _norm(m.get("yes_sub_title") or m.get("title"))
    return sub and (sub in (_norm(team["location"]), _norm(team["displayName"]), _norm(team["name"]))
                    or _norm(team["location"]).startswith(sub) or sub.startswith(_norm(team["location"])))


def kalshi_find(markets, home, away, tip_utc):
    """Return (home_market, away_market) for the game, matched by date code + team names."""
    d = dt.datetime.fromisoformat(tip_utc.replace("Z", "+00:00")).astimezone(dt.timezone(dt.timedelta(hours=-5)))
    code = d.strftime("%y%b%d").upper()
    cand = [m for m in markets if code in m.get("event_ticker", "")]
    events = {}
    for m in cand:
        events.setdefault(m["event_ticker"], []).append(m)
    for ev, ms in events.items():
        hm = [m for m in ms if _kalshi_team_match(m, home)]
        am = [m for m in ms if _kalshi_team_match(m, away)]
        # Los Angeles teams: disambiguate by ticker suffix
        if len(hm) > 1 or len(am) > 1:
            ha = KALSHI_ABBR.get(home["abbreviation"], home["abbreviation"]); aa = KALSHI_ABBR.get(away["abbreviation"], away["abbreviation"])
            hm = [m for m in hm if m["ticker"].endswith("-" + ha)] or hm
            am = [m for m in am if m["ticker"].endswith("-" + aa)] or am
        if len(hm) == 1 and len(am) == 1 and hm[0] is not am[0]:
            return hm[0], am[0]
    return None, None


def _kalshi_book(ticker):
    d = _get(f"{KALSHI}/markets/{ticker}/orderbook")
    if not d:
        return None
    ob = d.get("orderbook_fp") or d.get("orderbook") or {}
    def lv(key_d, key_c):
        if ob.get(key_d):
            return [(float(p) * 100, float(q)) for p, q in ob[key_d]]
        if ob.get(key_c):
            return [(float(p), float(q)) for p, q in ob[key_c]]
        return []
    return {"yes": lv("yes_dollars", "yes"), "no": lv("no_dollars", "no")}


def _kalshi_side(ticker):
    """best bid/ask (cents) and ask depth for buying YES on this market."""
    b = _kalshi_book(ticker)
    if b is None:
        return None
    yes, no = b["yes"], b["no"]
    bid = max((p for p, q in yes if q > 0), default=None)
    best_no = max((p for p, q in no if q > 0), default=None)
    ask = 100 - best_no if best_no is not None else None
    depth = None
    if best_no is not None:
        depth = sum(q for p, q in no if p >= best_no - DEPTH_BAND_CENTS)
    return bid, ask, depth


def kalshi_quote(markets, home, away, tip_utc):
    hm, am = kalshi_find(markets, home, away, tip_utc)
    if not hm:
        return None
    h, a = _kalshi_side(hm["ticker"]), _kalshi_side(am["ticker"])
    if h is None or a is None:
        return None
    return {"home_bid": h[0], "home_ask": h[1], "away_bid": a[0], "away_ask": a[1], "depth_home": h[2], "depth_away": a[2],
            "source": f"kalshi:{hm['event_ticker']}", "ts": iso(), "_home_id": hm["ticker"], "_away_id": am["ticker"]}



def poly_find(home, away, tip_utc):
    day = tip_utc[:10]
    q = f"{away['name']} {home['name']}"
    d = _get(f"{POLY}/v1/search", {"query": q, "limit": 10})
    if not d:
        return None
    for e in d.get("events", []):
        slug = e.get("slug", "")
        if not slug.startswith("nba-") or e.get("closed"):
            continue
        ev = _get(f"{POLY}/v1/events/slug/{slug}")
        ms = ((ev or {}).get("event") or {}).get("markets", []) if ev else e.get("markets", [])
        for m in ms:
            if m.get("sportsMarketType") != "basketball_team_full_game_winner":
                continue
            gst = (m.get("gameStartTime") or "")[:10]
            if gst and gst != day:
                continue
            sides = m.get("marketSides", [])
            names = {(s.get("team") or {}).get("name", ""): s for s in sides}
            if _norm(home["displayName"]) in map(_norm, names) or any(_norm(home["name"]) in _norm(n) for n in names):
                long_side = next((s for s in sides if s.get("long")), None)
                if long_side is None:
                    continue
                long_is_home = _norm(home["name"]) in _norm((long_side.get("team") or {}).get("name", ""))
                return {"slug": m["slug"], "long_is_home": long_is_home}
    return None


def poly_book(slug):
    d = _get(f"{POLY}/v1/markets/{slug}/book")
    if not d:
        return None
    md = d.get("marketData", d)
    bids = [(float(x["px"]["value"]) * 100, float(x["qty"])) for x in md.get("bids", [])]
    offers = [(float(x["px"]["value"]) * 100, float(x["qty"])) for x in md.get("offers", [])]
    return bids, offers, md.get("stats", {}), md.get("state")


def poly_quote(home, away, tip_utc):
    f = poly_find(home, away, tip_utc)
    if not f:
        return None
    b = poly_book(f["slug"])
    if not b:
        return None
    bids, offers, _, state = b
    lb = max((p for p, q in bids if q > 0), default=None)
    lo = min((p for p, q in offers if q > 0), default=None)
    long_q = {"bid": lb, "ask": lo, "depth": sum(q for p, q in offers if lo is not None and p <= lo + DEPTH_BAND_CENTS) if lo is not None else None}
    # the short side (other team) is bought by hitting long bids: ask_short = 100 - best long bid
    short_q = {"bid": 100 - lo if lo is not None else None, "ask": 100 - lb if lb is not None else None,
               "depth": sum(q for p, q in bids if lb is not None and p >= lb - DEPTH_BAND_CENTS) if lb is not None else None}
    hq, aq = (long_q, short_q) if f["long_is_home"] else (short_q, long_q)
    return {"home_bid": hq["bid"], "home_ask": hq["ask"], "away_bid": aq["bid"], "away_ask": aq["ask"],
            "depth_home": hq["depth"], "depth_away": aq["depth"], "source": f"polymarket_us:{f['slug']}", "ts": iso(),
            "_slug": f["slug"], "_long_is_home": f["long_is_home"]}



def _r(v):
    return round(v, 2) if isinstance(v, float) else v


def public(q):
    """Strip private keys for the feed; round cents/depth to 2dp."""
    if q is None:
        return {"home_bid": None, "home_ask": None, "away_bid": None, "away_ask": None,
                "depth_home": None, "depth_away": None, "source": None, "ts": None}
    return {k: _r(v) for k, v in q.items() if not k.startswith("_")}
