"""Tennis Gap paper logger (TEK CASINO). Paper only: places no orders anywhere.

Each run:
  1. Pinnacle guest API (sport 33): pre-match singles match-winner moneylines -> no-vig fair
     (proportional / multiplicative method: p_i = (1/d_i) / sum_j (1/d_j), d = decimal odds).
     The guest API key is read at run time from Pinnacle's own public site config
     (www.pinnacle.com/config/app.json); it is never stored.
  2. Kalshi public Trade API v2 (no key): open tennis singles match markets, executable buy prices
     from the live orderbook (YES on the player, or NO on the opponent, whichever is cheaper).
  3. Polymarket US public gateway (no key): open tennis_match_winner markets, executable buy prices
     from /v1/markets/{slug}/book (long player = best offer; short player = 1 - best bid).
  4. Players matched across sources by normalized names (both players, one-to-one, start within
     36 h). Anything ambiguous is skipped and listed in live.json.
  5. Fees (taker, we cross the book): Kalshi ceil(0.07 * C * P * (1-P)) to the cent per order;
     Polymarket US 0.11 * P * (1-P) per contract, no rounding (tekpro/fees.py, the TEK engine).
     effective_cost = P + fee/C, with C = min(size at best ask, PAPER_CONTRACTS).
  6. gap = pinnacle_fair - effective_cost. Flag when gap >= 0.02, once per match/player/source.
  7. Each open flag keeps the last pre-start snapshot (market ask + Pinnacle fair); after the
     scheduled start (Pinnacle startTime) that snapshot becomes the close. No snapshot -> close null,
     CLV null. Results come from Kalshi / Polymarket US settlement only. Nothing is invented.
"""
from __future__ import annotations
import argparse, datetime as dt, json, math, os, re, sys, time, unicodedata
import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
try:
    from tekpro import fees as F  # TEK engine fee formulas (single source of truth)
except Exception:  # pragma: no cover
    F = None

PIN_CFG = "https://www.pinnacle.com/config/app.json"
PIN = "https://guest.api.arcadia.pinnacle.com/0.1"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
POLY = "https://gateway.polymarket.us"
KALSHI_SERIES = ["KXATPMATCH", "KXWTAMATCH", "KXATPCHALLENGERMATCH", "KXWTACHALLENGERMATCH", "KXCHALLENGERMATCH",
                 "KXITFMATCH", "KXITFWMATCH", "KXUNITEDCUPMATCH", "KXATPGAME", "KXWTAGAME",
                 "KXEXHIBITIONMEN", "KXEXHIBITIONWOMEN", "KXTENNISEXHIBITION", "KXBATTLEOFSEXES"]
POLY_TAGS = ["atp", "wta", "itfme", "itfwo", "atpcq", "atpdb", "wtadb", "daviscup", "bjkcup", "itfm", "itfw", "utr"]
FLAG_GAP = 0.02
PAPER_CONTRACTS = 100
TARGET = 300
MATCH_WINDOW_H = 36

S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 (tek-tennis-gap)", "Accept": "application/json"})
SRC = {}  # source -> {"ok": bool, "calls": n, "errors": [..]}


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def pt(s):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    except Exception:
        return None


def get(src, url, params=None, headers=None, tries=4, pause=0.0):
    st = SRC.setdefault(src, {"ok": False, "calls": 0, "errors": []})
    for i in range(tries):
        if pause:
            time.sleep(pause)
        st["calls"] += 1
        try:
            r = S.get(url, params=params, headers=headers, timeout=20)
            if r.status_code == 200:
                st["ok"] = True
                return r.json()
            if r.status_code == 429:
                time.sleep(2 + 3 * i)
                continue
            if len(st["errors"]) < 5:
                st["errors"].append(f"{r.status_code} {url.split('?')[0][-60:]}")
            if r.status_code in (400, 401, 403, 404):
                return None
        except Exception as e:
            if len(st["errors"]) < 5:
                st["errors"].append(f"{type(e).__name__} {url[-60:]}")
        time.sleep(1 + i)
    return None


# ---------------------------------------------------------------- fees
def fee_total(source, p, c):
    """Taker fee in dollars for one order of c contracts at price p (0..1)."""
    if F is not None:
        return F.order_fee("kalshi" if source == "kalshi" else "polymarket_us", "taker", p, c)
    if source == "kalshi":
        return math.ceil(0.07 * c * p * (1 - p) * 100 - 1e-9) / 100.0
    return round(0.11 * c * p * (1 - p), 6)


def effective(source, p, size):
    c = min(float(size), PAPER_CONTRACTS) if size else 0.0
    if c <= 0:
        return None, 0.0, None
    fee = fee_total(source, p, c)
    return p + fee / c, c, fee


# ---------------------------------------------------------------- names
def norm_tokens(name):
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z ]", " ", s.replace("-", " ").replace("'", ""))
    return [t for t in s.split() if t]


def same_player(a, b):
    ta, tb = norm_tokens(a), norm_tokens(b)
    if not ta or not tb:
        return False
    if ta == tb or "".join(ta) == "".join(tb):
        return True
    sa, sb = set(ta), set(tb)
    # same surname (last token) and same first initial
    # (first names must be prefix-compatible: Alex/Alexander, Stan/Stanislas, J/Jannik; never Karolina/Kristyna)
    if ta[-1] == tb[-1] and len(ta[-1]) >= 3 and (ta[0].startswith(tb[0]) or tb[0].startswith(ta[0])):
        return True
    # one name fully contained in the other, at least two tokens shared (compound surnames)
    small, big = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    if len(small) >= 2 and small <= big:
        return True
    return False


def is_doubles(name):
    return "/" in (name or "") or " & " in (name or "")


# ---------------------------------------------------------------- Pinnacle
def american_to_dec(a):
    a = float(a)
    return 1 + a / 100.0 if a > 0 else 1 + 100.0 / abs(a)


def pinnacle():
    cfg = get("pinnacle", PIN_CFG)
    key = (((cfg or {}).get("api") or {}).get("haywire") or {}).get("apiKey")
    if not key:
        SRC.setdefault("pinnacle", {"ok": False, "calls": 0, "errors": []})["ok"] = False
        return {}
    h = {"X-Api-Key": key}
    mu = get("pinnacle", f"{PIN}/sports/33/matchups", {"withSpecials": "false"}, h) or []
    mk = get("pinnacle", f"{PIN}/sports/33/markets/straight", {"primaryOnly": "false"}, h) or []
    out = {}
    for m in mu:
        if m.get("type") != "matchup" or m.get("parentId") or m.get("special"):
            continue
        lg = ((m.get("league") or {}).get("name") or "").lower()
        if "tie winner" in lg or "doubles" in lg or "team" in lg:
            continue
        ps = m.get("participants") or []
        if len(ps) != 2:
            continue
        hp = next((p for p in ps if p.get("alignment") == "home"), None)
        ap = next((p for p in ps if p.get("alignment") == "away"), None)
        if not hp or not ap or is_doubles(hp.get("name")) or is_doubles(ap.get("name")):
            continue
        if len(norm_tokens(hp.get("name"))) < 2 or len(norm_tokens(ap.get("name"))) < 2:
            continue  # countries / teams, not singles players
        st = pt(m.get("startTime"))
        if not st:
            continue
        out[str(m["id"])] = {"pin_id": str(m["id"]), "league": (m.get("league") or {}).get("name"),
                             "home": hp["name"].strip(), "away": ap["name"].strip(), "start": st,
                             "is_live": bool(m.get("isLive")), "ml": None}
    for x in mk:
        g = out.get(str(x.get("matchupId")))
        if not g or x.get("type") != "moneyline" or int(x.get("period", -1)) != 0 or x.get("isAlternate"):
            continue
        if x.get("status") not in (None, "open"):
            continue
        pr = {p.get("designation"): p.get("price") for p in x.get("prices") or []}
        if pr.get("home") is None or pr.get("away") is None:
            continue
        dh, da = american_to_dec(pr["home"]), american_to_dec(pr["away"])
        ih, ia = 1 / dh, 1 / da
        g["ml"] = {"home_american": pr["home"], "away_american": pr["away"], "overround": round(ih + ia - 1, 5),
                   "fair_home": ih / (ih + ia), "fair_away": ia / (ih + ia)}
    return {k: v for k, v in out.items() if v["ml"]}


# ---------------------------------------------------------------- Kalshi
def kalshi_events():
    evs = {}
    for s in KALSHI_SERIES:
        cursor = None
        for _ in range(5):
            p = {"series_ticker": s, "status": "open", "limit": 200}
            if cursor:
                p["cursor"] = cursor
            d = get("kalshi", f"{KALSHI}/markets", p, pause=0.25)
            if not d:
                break
            for m in d.get("markets", []):
                evs.setdefault(m["event_ticker"], []).append(m)
            cursor = d.get("cursor")
            if not cursor:
                break
    out = []
    for et, ms in evs.items():
        if len(ms) != 2:
            continue
        names = [m.get("yes_sub_title") or "" for m in ms]
        if any(is_doubles(n) for n in names) or not all(names):
            continue
        out.append({"event": et, "markets": ms, "names": names, "start": pt(ms[0].get("occurrence_datetime"))})
    return out


def kalshi_book(ticker):
    d = get("kalshi", f"{KALSHI}/markets/{ticker}/orderbook", pause=0.15)
    if not d:
        return None
    ob = d.get("orderbook_fp") or d.get("orderbook") or {}
    def lv(kd, kc):
        if ob.get(kd):
            return [(float(p), float(q)) for p, q in ob[kd] if float(q) > 0]
        if ob.get(kc):
            return [(float(p) / 100.0, float(q)) for p, q in ob[kc] if float(q) > 0]
        return []
    return {"yes": lv("yes_dollars", "yes"), "no": lv("no_dollars", "no")}


def kalshi_buy(own_ticker, own_book, opp_ticker, opp_book):
    """Cheapest executable way to back a player: YES on own market (ask = 1 - best NO bid) or
    NO on opponent market (ask = 1 - best YES bid on opponent)."""
    opts = []
    if own_book and own_book["no"]:
        p, q = max(own_book["no"])
        opts.append({"price": round(1 - p, 4), "size": q, "contract": f"{own_ticker} YES", "ticker": own_ticker, "side": "yes"})
    if opp_book and opp_book["yes"]:
        p, q = max(opp_book["yes"])
        opts.append({"price": round(1 - p, 4), "size": q, "contract": f"{opp_ticker} NO", "ticker": opp_ticker, "side": "no"})
    best = None
    for o in opts:
        eff, c, fee = effective("kalshi", o["price"], o["size"])
        if eff is None:
            continue
        o.update(effective_cost=round(eff, 5), paper_contracts=c, fee_total=fee)
        if best is None or eff < best["effective_cost"]:
            best = o
    return best


# ---------------------------------------------------------------- Polymarket US
def poly_markets():
    out, seen = [], set()
    for tag in POLY_TAGS:
        off = 0
        for _ in range(8):
            d = get("polymarket_us", f"{POLY}/v1/events", {"tagSlug": tag, "closed": "false", "limit": 200, "offset": off})
            evs = (d or {}).get("events", [])
            for e in evs:
                for m in e.get("markets") or []:
                    if m.get("sportsMarketType") != "tennis_match_winner" or m.get("closed") or m["slug"] in seen:
                        continue
                    sides = m.get("marketSides") or []
                    if len(sides) != 2:
                        continue
                    names = [((s.get("team") or {}).get("name") or s.get("description") or "") for s in sides]
                    if any(is_doubles(n) for n in names) or not all(names):
                        continue
                    seen.add(m["slug"])
                    out.append({"slug": m["slug"], "event": e.get("slug"), "names": names,
                                "long": [bool(s.get("long")) for s in sides],
                                "start": pt(m.get("gameStartTime") or e.get("startTime"))})
            if len(evs) < 200:
                break
            off += 200
    return out


def poly_book(slug):
    d = get("polymarket_us", f"{POLY}/v1/markets/{slug}/book")
    if not d:
        return None
    md = d.get("marketData", d)
    bids = [(float(x["px"]["value"]), float(x["qty"])) for x in md.get("bids", []) if float(x["qty"]) > 0]
    offers = [(float(x["px"]["value"]), float(x["qty"])) for x in md.get("offers", []) if float(x["qty"]) > 0]
    return {"bids": bids, "offers": offers, "state": md.get("state"), "stats": md.get("stats") or {}}


def poly_buy(book, is_long, slug):
    if not book:
        return None
    if is_long:
        if not book["offers"]:
            return None
        p, q = min(book["offers"])
        price = p
    else:
        if not book["bids"]:
            return None
        p, q = max(book["bids"])
        price = round(1 - p, 4)
    eff, c, fee = effective("polymarket_us", price, q)
    if eff is None:
        return None
    return {"price": price, "size": q, "contract": f"{slug} {'LONG' if is_long else 'SHORT'}", "slug": slug,
            "long": is_long, "effective_cost": round(eff, 5), "paper_contracts": c, "fee_total": fee}


# ---------------------------------------------------------------- matching
def match_pair(pa, pb, names):
    """Map Pinnacle players (pa, pb) onto the two names. Returns (idx_a, idx_b) or None if not one-to-one."""
    a = [i for i, n in enumerate(names) if same_player(pa, n)]
    b = [i for i, n in enumerate(names) if same_player(pb, n)]
    if len(a) == 1 and len(b) == 1 and a[0] != b[0]:
        return a[0], b[0]
    return None


def find(g, cands, label, skipped):
    hits = []
    for c in cands:
        if c["start"] and abs((c["start"] - g["start"]).total_seconds()) > MATCH_WINDOW_H * 3600:
            continue
        mp = match_pair(g["home"], g["away"], c["names"])
        if mp:
            hits.append((c, mp))
    if len(hits) > 1:
        skipped.append({"pin_id": g["pin_id"], "match": f"{g['home']} vs {g['away']}", "source": label,
                        "reason": f"{len(hits)} candidate markets"})
        return None
    return hits[0] if hits else None


# ---------------------------------------------------------------- settlement
def kalshi_result(ticker):
    d = get("kalshi", f"{KALSHI}/markets/{ticker}", pause=0.2)
    m = (d or {}).get("market") or {}
    r = (m.get("result") or "").lower()
    if r in ("yes", "no"):
        return r, m.get("status")
    return None, m.get("status")


def poly_result(slug):
    """'long' or 'short' winner, 'void', or None."""
    b = poly_book(slug)
    if not b:
        return None
    sp = ((b["stats"].get("settlementPx") or {}).get("value"))
    if sp is None or b["state"] not in ("MARKET_STATE_EXPIRED", "MARKET_STATE_SETTLED", "MARKET_STATE_RESOLVED", "MARKET_STATE_CLOSED"):
        return None
    v = float(sp)
    if v >= 0.999:
        return "long"
    if v <= 0.001:
        return "short"
    return f"split:{v}"


def settle(flag):
    """Returns 'win' | 'loss' | 'void' | None for the flagged player, using every market linked to the match."""
    links = flag.get("links") or {}
    k = links.get("kalshi")
    if k:
        own = k["tickers"][flag["player_idx_kalshi"]]
        r, status = kalshi_result(own)
        if r == "yes":
            return "win", f"kalshi {own} result=yes"
        if r == "no":
            return "loss", f"kalshi {own} result=no"
    p = links.get("polymarket_us")
    if p:
        r = poly_result(p["slug"])
        if r in ("long", "short"):
            won = (r == "long") == p["long"][flag["player_idx_poly"]]
            return ("win" if won else "loss"), f"polymarket_us {p['slug']} settlementPx {'1' if r == 'long' else '0'} (long side)"
        if r and r.startswith("split"):
            return "void", f"polymarket_us {p['slug']} {r}"
    return None, None


# ---------------------------------------------------------------- main
def jload(p, default):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return default


def jsave(p, obj):
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1, sort_keys=False)
    os.replace(tmp, p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    live_p, log_p = os.path.join(a.out, "live.json"), os.path.join(a.out, "gap-log.json")
    t0 = now_utc()
    log = jload(log_p, {"schema": "tennis-gap/gap-log v1", "flags": []})
    prev_live = jload(live_p, {})

    pin = pinnacle()
    kal = kalshi_events()
    pol = poly_markets()
    skipped, rows = [], []
    snap = {}  # (pin_id, source, player_name) -> snapshot used for flags + closes

    for g in sorted(pin.values(), key=lambda x: x["start"]):
        pre = (t0 < g["start"]) and not g["is_live"]
        k = find(g, kal, "kalshi", skipped)
        p = find(g, pol, "polymarket_us", skipped)
        if not k and not p:
            continue
        row = {"pin_id": g["pin_id"], "league": g["league"], "match": f"{g['home']} vs {g['away']}",
               "scheduled_start": iso(g["start"]), "pre_match": pre,
               "pinnacle": {"home": g["home"], "away": g["away"], **{x: g["ml"][x] for x in ("home_american", "away_american", "overround")},
                            "fair_home": round(g["ml"]["fair_home"], 5), "fair_away": round(g["ml"]["fair_away"], 5)},
               "links": {}, "quotes": []}
        if k:
            c, (ih, ia) = k
            row["links"]["kalshi"] = {"event": c["event"], "tickers": [m["ticker"] for m in c["markets"]], "names": c["names"]}
        if p:
            c, (ih2, ia2) = p
            row["links"]["polymarket_us"] = {"slug": c["slug"], "names": c["names"], "long": c["long"]}
        if pre:
            ts = iso(now_utc())
            if k:
                c, (ih, ia) = k
                books = [kalshi_book(m["ticker"]) for m in c["markets"]]
                ts = iso(now_utc())
                for player, fair, i, j in ((g["home"], g["ml"]["fair_home"], ih, ia), (g["away"], g["ml"]["fair_away"], ia, ih)):
                    q = kalshi_buy(c["markets"][i]["ticker"], books[i], c["markets"][j]["ticker"], books[j])
                    row["quotes"].append(_quote("kalshi", player, fair, q, ts, idx_k=i, amer=_am(g, player)))
            if p:
                c, (ih2, ia2) = p
                b = poly_book(c["slug"])
                ts = iso(now_utc())
                for player, fair, i in ((g["home"], g["ml"]["fair_home"], ih2), (g["away"], g["ml"]["fair_away"], ia2)):
                    q = poly_buy(b, c["long"][i], c["slug"])
                    row["quotes"].append(_quote("polymarket_us", player, fair, q, ts, idx_p=i, amer=_am(g, player)))
            for q in row["quotes"]:
                snap[(g["pin_id"], q["source"], q["player"])] = (q, row)
        rows.append(row)

    # ---- new flags (one per match/player/source)
    keys = {f["key"] for f in log["flags"]}
    new_flags = []
    for (pid, src, player), (q, row) in snap.items():
        if q.get("gap") is None or q["gap"] < FLAG_GAP:
            continue
        key = f"{pid}|{src}|{'_'.join(norm_tokens(player))}"
        if key in keys:
            continue
        lk = row["links"]
        f = {"key": key, "flag_id": len(log["flags"]) + 1, "pin_id": pid, "league": row["league"], "match": row["match"],
             "player": player, "source": src, "scheduled_start": row["scheduled_start"],
             "entry": {"time": q["time"], "contract": q["contract"], "price": q["price"], "size_at_best": q["size"],
                       "paper_contracts": q["paper_contracts"], "fee_total": q["fee_total"],
                       "effective_cost": q["effective_cost"], "pinnacle_fair": q["pinnacle_fair"], "gap": q["gap"],
                       "pinnacle_american": q["pinnacle_american"]},
             "last_pre_start": {"time": q["time"], "price": q["price"], "size_at_best": q["size"],
                                "effective_cost": q["effective_cost"], "pinnacle_fair": q["pinnacle_fair"]},
             "close": None, "clv": None, "result": None, "links": lk}
        if "idx_k" in q:
            f["player_idx_kalshi"] = q["idx_k"]
        if "idx_p" in q:
            f["player_idx_poly"] = q["idx_p"]
        if "polymarket_us" in lk and "player_idx_poly" not in f:
            mp = match_pair(*( [player, row["pinnacle"]["away" if player == row["pinnacle"]["home"] else "home"]] ), lk["polymarket_us"]["names"])
            if mp:
                f["player_idx_poly"] = mp[0]
        if "kalshi" in lk and "player_idx_kalshi" not in f:
            mp = match_pair(player, row["pinnacle"]["away" if player == row["pinnacle"]["home"] else "home"], lk["kalshi"]["names"])
            if mp:
                f["player_idx_kalshi"] = mp[0]
        log["flags"].append(f)
        keys.add(key)
        new_flags.append(key)

    # ---- update open flags: last pre-start snapshot, closes, results
    tnow = now_utc()
    pin_by_id = pin
    for f in log["flags"]:
        g = pin_by_id.get(f["pin_id"])
        if g and f["close"] is None and iso(g["start"]) != f["scheduled_start"] and tnow < g["start"]:
            f.setdefault("start_changes", []).append({"from": f["scheduled_start"], "to": iso(g["start"]), "seen": iso(tnow)})
            f["scheduled_start"] = iso(g["start"])
        st = pt(f["scheduled_start"])
        s = snap.get((f["pin_id"], f["source"], f["player"]))
        if f["close"] is None and s and pt(s[0]["time"]) < st and s[0].get("price") is not None and s[0].get("pinnacle_fair") is not None:
            q = s[0]
            f["last_pre_start"] = {"time": q["time"], "price": q["price"], "size_at_best": q["size"],
                                   "effective_cost": q["effective_cost"], "pinnacle_fair": q["pinnacle_fair"]}
        if f["close"] is None and tnow >= st:
            lp = f.get("last_pre_start")
            if lp and lp.get("pinnacle_fair") is not None:
                f["close"] = {"basis": "last snapshot before scheduled start", **lp, "closed_at": iso(tnow)}
                e = f["entry"]
                f["clv"] = {"close_fair_minus_entry_cost": round(lp["pinnacle_fair"] - e["effective_cost"], 5),
                            "close_fair_over_entry_cost_pct": round((lp["pinnacle_fair"] / e["effective_cost"] - 1) * 100, 3),
                            "market_close_minus_entry_price": (round(lp["price"] - e["price"], 4) if lp.get("price") is not None else None)}
            else:
                f["close"] = {"basis": "no snapshot before start", "pinnacle_fair": None, "price": None, "closed_at": iso(tnow)}
                f["clv"] = None
    checked = 0
    for f in log["flags"]:
        if f["result"] is not None or tnow < pt(f["scheduled_start"]) + dt.timedelta(hours=1) or checked >= 40:
            continue
        if tnow > pt(f["scheduled_start"]) + dt.timedelta(days=21):
            continue
        checked += 1
        r, how = settle(f)
        if r:
            pc = f["entry"]["effective_cost"]
            f["result"] = {"outcome": r, "source": how, "seen": iso(tnow),
                           "paper_pnl_per_contract": round((1.0 - pc) if r == "win" else (-pc if r == "loss" else 0.0), 5)}

    # ---- progress
    fl = log["flags"]
    clvs = [f["clv"]["close_fair_minus_entry_cost"] for f in fl if f.get("clv")]
    res = [f["result"] for f in fl if f.get("result")]
    prog = {"target": TARGET, "bets_logged": len(fl), "with_clv": len(clvs),
            "avg_clv_pts": round(sum(clvs) / len(clvs) * 100, 3) if clvs else None,
            "pct_positive_clv": round(100 * sum(1 for c in clvs if c > 0) / len(clvs), 1) if clvs else None,
            "settled": len(res), "wins": sum(1 for r in res if r["outcome"] == "win"),
            "losses": sum(1 for r in res if r["outcome"] == "loss"),
            "paper_pnl_units": round(sum(r["paper_pnl_per_contract"] for r in res), 4) if res else 0.0}
    log["progress"] = prog
    log["updated_at"] = iso(now_utc())
    jsave(log_p, log)

    runs = (prev_live.get("runs") or [])[-49:] + [{"start": iso(t0), "end": iso(now_utc()), "event": os.environ.get("GITHUB_EVENT_NAME", "local")}]
    gaps_now = sorted([q for r in rows for q in r["quotes"] if q.get("gap") is not None], key=lambda q: -q["gap"])
    live = {"schema": "tennis-gap/live v1", "generated_at": iso(now_utc()), "run_started_at": iso(t0), "paper_only": True,
            "method": {"fair": "Pinnacle no-vig, proportional (multiplicative): p_i = (1/d_i)/sum(1/d_j)",
                       "fees": {"kalshi": "taker ceil(0.07*C*P*(1-P)) to $0.01 per order",
                                "polymarket_us": "taker 0.11*P*(1-P) per contract (TEK engine tekpro/fees.py)"},
                       "effective_cost": f"P + fee/C, C = min(size at best ask, {PAPER_CONTRACTS})",
                       "gap": "pinnacle_fair - effective_cost", "flag_threshold": FLAG_GAP},
            "sources": {k: {"ok": v["ok"], "calls": v["calls"], "errors": v["errors"]} for k, v in SRC.items()},
            "counts": {"pinnacle_singles_with_ml": len(pin), "kalshi_open_match_events": len(kal),
                       "polymarket_us_open_match_markets": len(pol), "matched_matches": len(rows),
                       "matched_kalshi": sum(1 for r in rows if "kalshi" in r["links"]),
                       "matched_polymarket_us": sum(1 for r in rows if "polymarket_us" in r["links"]),
                       "matched_both": sum(1 for r in rows if len(r["links"]) == 2),
                       "pre_match_quoted": sum(1 for r in rows if r["quotes"])},
            "flags_this_run": new_flags, "flags_now": [q for q in gaps_now if q["gap"] >= FLAG_GAP],
            "top_gaps": gaps_now[:15], "matches": rows, "skipped_ambiguous": skipped, "progress": prog, "runs": runs}
    jsave(live_p, live)
    print(json.dumps({"counts": live["counts"], "sources": live["sources"], "new_flags": new_flags, "progress": prog}, indent=1))


def _am(g, player):
    return g["ml"]["home_american"] if player == g["home"] else g["ml"]["away_american"]


def _quote(source, player, fair, q, ts, idx_k=None, idx_p=None, amer=None):
    d = {"source": source, "player": player, "time": ts, "pinnacle_fair": round(fair, 5),
         "pinnacle_american": amer, "price": None, "size": None, "contract": None, "paper_contracts": None,
         "fee_total": None, "effective_cost": None, "gap": None}
    if q:
        d.update(price=q["price"], size=q["size"], contract=q["contract"], paper_contracts=q["paper_contracts"],
                 fee_total=q["fee_total"], effective_cost=q["effective_cost"], gap=round(fair - q["effective_cost"], 5))
    if idx_k is not None:
        d["idx_k"] = idx_k
    if idx_p is not None:
        d["idx_p"] = idx_p
    return d


if __name__ == "__main__":
    main()
