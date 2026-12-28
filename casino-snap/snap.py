"""TEK CASINO snapshot job (paper sportsbook data). Runs in the public repo kamaaliliwai/tek3-; read-only on feed.json.

Every run (GitHub cron ~every 10 min in the game window; GitHub can delay or skip scheduled runs):
  1. Reads the TEK model's picks from feed.json (TEK PRO pairs + Regular TEK, published by the engine) for games not yet final.
  2. For games that have NOT tipped: reads the live Polymarket US / Kalshi order books (same public endpoints and
     code the engine uses, tekpro/exchanges.py) and writes the current price of every pick market.
  3. Freezes closing prices: closing[market] = the LAST snapshot taken before tip (with its own UTC time and
     minutes before tip). A snapshot is only written while snap time < tip, so after tip it never changes.
     If no snapshot ever ran before tip, the market has no close (the app shows CLV as "-").
  4. Records ESPN final scores / status for every pick game (official ESPN scoreboard), incl. postponed/canceled.
  5. Logs the first price of every pick market (the model's fixed-unit auto-tracked entry).

Outputs (directory given by --out, published to kamaaliliwai/tek3- under casino/):
  board.json, closing.json, finals.json, picks-log.json, runs.json
Prices in cents. Times UTC ISO. Nothing is invented: unknown = null.
"""
from __future__ import annotations
import argparse, datetime as dt, json, os, re, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quotes as X  # noqa: E402
import fees as F  # noqa: E402

ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/"
LEAGUES = {"nba": "basketball/nba", "cbb": "basketball/mens-college-basketball", "nfl": "football/nfl", "cfb": "football/college-football", "nhl": "hockey/nhl"}
GROUPS = {"cbb": "50", "cfb": "80"}  # Division I men's basketball, FBS football (ESPN group ids)
BOOK_LABEL = {"polymarket_us": "Polymarket US", "kalshi": "Kalshi", "prophetx": "ProphetX", "draftkings": "DraftKings"}
HST = dt.timezone(dt.timedelta(hours=-10))


def now():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_t(s):
    """ISO UTC or the engine's 'Sun 2026-12-27 4:00 PM HST (UTC-10:00)' strings."""
    if not s:
        return None
    s = str(s)
    m = re.search(r"(\d{4}-\d{2}-\d{2}) (\d{1,2}):(\d{2}) ([AP]M) HST", s)
    if m:
        h = int(m.group(2)) % 12 + (12 if m.group(4) == "PM" else 0)
        d = dt.datetime.fromisoformat(m.group(1)).replace(hour=h, minute=int(m.group(3)), tzinfo=HST)
        return d.astimezone(dt.timezone.utc)
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    except ValueError:
        return None


def jload(p, default):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def jsave(p, obj):
    Path(p).write_text(json.dumps(obj, indent=1, sort_keys=False))



ET = dt.timezone(dt.timedelta(hours=-5))


def espn_day(lg, yyyymmdd):
    p = {"dates": yyyymmdd, "limit": 400}
    if lg in GROUPS:
        p["groups"] = GROUPS[lg]
    d = X._get(ESPN_BASE + LEAGUES[lg] + "/scoreboard", p)
    return (d or {}).get("events", []) if d else None


def amer(v):
    if v is None:
        return None
    s = str(v).strip()
    if s.upper() == "EVEN":
        return 100
    try:
        n = int(float(s.replace("+", "")))
    except ValueError:
        return None
    return n if abs(n) >= 100 else None


def num(v):
    if v is None:
        return None
    s = re.sub(r"^[ou]", "", str(v).strip(), flags=re.I)
    if s.upper() in ("PK", "EVEN"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return None


def _cur(o):
    return (o or {}).get("current") or (o or {}).get("close") or (o or {}).get("open") or {}


def espn_dk(c):
    """DraftKings spread/total/ML with American odds from an ESPN scoreboard competition (pre-game only)."""
    o = (c.get("odds") or [None])[0]
    if not o:
        return None
    prov = ((o.get("provider") or {}).get("displayName") or (o.get("provider") or {}).get("name") or "")
    if "draft" not in prov.lower():
        return {"provider": prov or None, "not_dk": True}
    ml, ps, tt = o.get("moneyline") or {}, o.get("pointSpread") or {}, o.get("total") or {}
    r = {"provider": "DraftKings",
         "home_ml": amer(_cur(ml.get("home")).get("odds")) or amer((o.get("homeTeamOdds") or {}).get("moneyLine")),
         "away_ml": amer(_cur(ml.get("away")).get("odds")) or amer((o.get("awayTeamOdds") or {}).get("moneyLine")),
         "home_spread": num(_cur(ps.get("home")).get("line")), "home_spread_odds": amer(_cur(ps.get("home")).get("odds")),
         "away_spread": num(_cur(ps.get("away")).get("line")), "away_spread_odds": amer(_cur(ps.get("away")).get("odds")),
         "total": num(o.get("overUnder")) if o.get("overUnder") is not None else num(_cur(tt.get("over")).get("line")),
         "over_odds": amer(_cur(tt.get("over")).get("odds")), "under_odds": amer(_cur(tt.get("under")).get("odds")),
         "details": o.get("details")}
    if r["home_spread"] is None and o.get("spread") is not None:
        sp = num(o.get("spread"))
        if sp is not None:
            r["home_spread"], r["away_spread"] = sp, -sp
    return r


def espn_games(lg, dates):
    """event id -> game dict from ESPN scoreboards (ET dates, one request per day: ESPN refuses date ranges)."""
    out, failed = {}, []
    for d in sorted(set(dates)):
        evs = espn_day(lg, d)
        if evs is None:
            failed.append(f"{lg} {d}")
            continue
        for e in evs:
            c = e["competitions"][0]
            teams = {x["homeAway"]: x for x in c["competitors"]}
            if "home" not in teams or "away" not in teams:
                continue
            st = c["status"]["type"]

            def team(x):
                t = x["team"]
                rec = (x.get("records") or [{}])[0].get("summary") if x.get("records") else None
                return {"id": t.get("id"), "abbreviation": t.get("abbreviation"), "displayName": t.get("displayName"),
                        "name": t.get("name") or t.get("shortDisplayName"), "shortDisplayName": t.get("shortDisplayName"),
                        "location": t.get("location"),
                        "color": ("#" + t["color"]) if t.get("color") else None,
                        "alt_color": ("#" + t["alternateColor"]) if t.get("alternateColor") else None,
                        "logo": t.get("logo"), "record": rec}
            def score(x):
                try:
                    return int(x.get("score"))
                except (TypeError, ValueError):
                    return None
            bc = None
            for b in c.get("broadcasts") or []:
                if b.get("names"):
                    bc = b["names"][0]
                    break
            out[str(e["id"])] = {
                "league": lg, "home": team(teams["home"]), "away": team(teams["away"]),
                "tip": parse_t(c.get("date") or e.get("date")), "matchup": e.get("shortName"),
                "status_name": st.get("name"), "state": st.get("state"), "completed": bool(st.get("completed")),
                "detail": st.get("shortDetail") or st.get("detail"),
                "home_score": score(teams["home"]), "away_score": score(teams["away"]),
                "dk": espn_dk(c) if st.get("state") == "pre" else None, "broadcast": bc,
            }
    return out, failed


def final_status(e):
    sn = (e["status_name"] or "").upper()
    if e["completed"] and "FINAL" in sn or (e["completed"] and sn == "STATUS_FULL_TIME"):
        return "final"
    if "POSTPONED" in sn:
        return "postponed"
    if "CANCEL" in sn or "FORFEIT" in sn:
        return "canceled"
    return None


def leg_books(t):
    if t.get("book_A") and t.get("book_B"):
        return t["book_A"], t["book_B"]
    return t.get("book"), t.get("book")


def as_list(x):
    return list(x.values()) if isinstance(x, dict) else list(x or [])


def pick_markets(state):
    """game_id -> list of pick markets. Only what the TEK model picked; nothing added."""
    out = {}
    for t in as_list(state.get("tek_pro")):
        if t.get("override"):
            continue
        gid = str(t["game_id"])
        bA, bB = leg_books(t)
        pre_h = t.get("pregame_home_cents")
        pre_a = t.get("pregame_away_cents")
        pick = {"kind": "tek_pro", "trade_id": t.get("trade_id"), "L_A": t.get("L_A"), "L_B": t.get("L_B"),
                "book_A": bA, "book_B": bB, "ev_roi": t.get("ev_roi"), "locked_profit": t.get("locked_profit"),
                "shares": t.get("shares"), "pred_p_both": t.get("pred_p_both"), "locked_at": t.get("locked_at"),
                "pregame_home_cents": pre_h, "pregame_away_cents": pre_a}
        g = out.setdefault(gid, {"tip": t.get("tip_utc"), "matchup": t.get("matchup"), "picks": [], "legs": []})
        g["picks"].append(pick)
        g["legs"].append(("home", bA, "TEK PRO leg A: limit %s\u00a2" % t.get("L_A"), pre_h))
        g["legs"].append(("away", bB, "TEK PRO leg B: limit %s\u00a2" % t.get("L_B"), pre_a))
    for t in as_list(state.get("regular_tek")):
        if t.get("override"):
            continue
        gid = str(t["game_id"])
        fav = t.get("fav_side")
        if fav not in ("home", "away"):
            continue
        dog = "away" if fav == "home" else "home"
        g = out.setdefault(gid, {"tip": t.get("tip_utc"), "matchup": t.get("matchup"), "picks": [], "legs": []})
        g["picks"].append({"kind": "regular_tek", "trade_id": t.get("trade_id"), "book": t.get("book"), "fav_side": fav,
                           "fav_entry_cents": t.get("fav_entry_cents"), "dog_limit_cents": t.get("dog_limit_cents"),
                           "locked_at": t.get("locked_at")})
        g["legs"].append((fav, t.get("book"), "Regular TEK favorite entry %s\u00a2" % t.get("fav_entry_cents"), None))
        g["legs"].append((dog, t.get("book"), "Regular TEK dog limit %s\u00a2" % t.get("dog_limit_cents"), None))
    return out



def _closing_entry(m, tip, t0):
    st = parse_t(m.get("price_utc"))
    if not st or st >= tip:
        return None
    c = {"snap_utc": m["price_utc"], "tip_utc": iso(tip), "min_before_tip": round((tip - st).total_seconds() / 60, 1),
         "source": m.get("source"), "type": m["type"], "side": m["side"], "book": m["book"]}
    for k in ("ask_cents", "bid_cents", "odds", "line"):
        if m.get(k) is not None:
            c[k] = m[k]
    return c


def dk_markets(gid, dk, ts, src):
    out = []
    if not dk or dk.get("not_dk"):
        return out
    def add(typ, side, line, odds):
        if odds is None or (typ != "moneyline" and line is None):
            return
        out.append({"id": f"{gid}-dk-{typ}-{side}", "model": "board", "game_id": gid, "type": typ, "side": side,
                    "book": "draftkings", "book_label": "DraftKings", "line": line, "odds": odds,
                    "price_utc": ts, "source": src, "fee": "none (DraftKings charges no fee; payout from American odds)"})
    add("moneyline", "home", None, dk.get("home_ml"))
    add("moneyline", "away", None, dk.get("away_ml"))
    add("spread", "home", dk.get("home_spread"), dk.get("home_spread_odds"))
    add("spread", "away", dk.get("away_spread"), dk.get("away_spread_odds"))
    add("total", "over", dk.get("total"), dk.get("over_odds"))
    add("total", "under", dk.get("total"), dk.get("under_odds"))
    return out


def main():
    from concurrent.futures import ThreadPoolExecutor
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="feed.json")
    ap.add_argument("--out", required=True, help="existing casino/ dir (previous files are read and updated)")
    ap.add_argument("--keep-days", type=int, default=120, help="picks-log retention")
    ap.add_argument("--finals-days", type=int, default=21)
    ap.add_argument("--closing-days", type=int, default=4)
    a = ap.parse_args()
    t0 = now()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    state = jload(a.state, {})
    closing = jload(out / "closing.json", {"markets": {}})
    finals = jload(out / "finals.json", {"games": {}})
    plog = jload(out / "picks-log.json", {"markets": {}})
    runs = jload(out / "runs.json", {"runs": []})
    notes = []
    pm = pick_markets(state)

    # ---- which ESPN days to read, per league (one request per ET day; ESPN refuses date ranges)
    today_et = t0.astimezone(ET).date()
    days = {}
    for lg in LEAGUES:
        span = range(-1, 8) if lg in ("nfl", "cfb") else range(-1, 2)
        days[lg] = {(today_et + dt.timedelta(days=k)).strftime("%Y%m%d") for k in span}
    # also any day that still has an unfinished game we priced or a TEK pick on (late finals)
    for mid, c in closing["markets"].items():
        gid = mid.split("-")[0]
        tip = parse_t(c.get("tip_utc"))
        lg = c.get("league")
        f = finals["games"].get(gid)
        if tip and lg in LEAGUES and not (f and f.get("final_status") in ("final", "postponed", "canceled")):
            days[lg].add(tip.astimezone(ET).strftime("%Y%m%d"))
    for gid, g in pm.items():
        tip = parse_t(g["tip"])
        if tip and tip > t0 - dt.timedelta(days=3):
            days["nba"].add(tip.astimezone(ET).strftime("%Y%m%d"))
    with ThreadPoolExecutor(5) as ex:
        res = dict(zip(LEAGUES, ex.map(lambda lg: espn_games(lg, days[lg]), LEAGUES)))
    eg = {}
    for lg, (g, failed) in res.items():
        eg.update(g)
        for d in failed:
            notes.append(f"ESPN scoreboard {d} failed this run")
    espn_ts = iso(now())

    # ---- finals for every game ESPN lists
    for gid, e in eg.items():
        fs = final_status(e)
        if fs:
            prev = finals["games"].get(gid) or {}
            finals["games"][gid] = {"league": e["league"], "final_status": fs, "espn_status": e["status_name"], "detail": e["detail"],
                                    "home": e["home"]["abbreviation"], "away": e["away"]["abbreviation"],
                                    "home_score": e["home_score"] if fs == "final" else None,
                                    "away_score": e["away_score"] if fs == "final" else None,
                                    "tip_utc": iso(e["tip"]) if e["tip"] else None,
                                    "recorded_utc": prev.get("recorded_utc") or iso(t0), "checked_utc": iso(t0)}

    # ---- board: today (HST) and upcoming games on the app's boards
    today_hst = t0.astimezone(HST).date()
    horizon = {lg: (8 if lg in ("nfl", "cfb") else 2) for lg in LEAGUES}
    show = {gid: e for gid, e in eg.items() if e["tip"] and today_hst <= e["tip"].astimezone(HST).date() < today_hst + dt.timedelta(days=horizon[e["league"]])}
    pre_ids = [gid for gid, e in show.items() if e["state"] == "pre" and e["tip"] > t0]
    # exchange quotes for every pre-tip game (where the market exists)
    km = {}
    with ThreadPoolExecutor(5) as ex:
        for lg, ms in zip(LEAGUES, ex.map(lambda lg: X.kalshi_series(X.KALSHI_SERIES[lg]), LEAGUES)):
            km[lg] = ms
    def both(gid):
        e = show[gid]
        tip = iso(e["tip"])
        k = X.kalshi_ml(km.get(e["league"]) or [], e["home"], e["away"], tip) if km.get(e["league"]) else None
        try:
            p = X.poly_ml(e["league"], e["home"], e["away"], tip)
        except Exception as ex_:  # one game's lookup never stops the run
            p = None
        return gid, {"kalshi": k, "polymarket_us": p}
    with ThreadPoolExecutor(16) as ex:
        quotes = dict(ex.map(both, pre_ids))

    board_games, n_quotes, n_dk = [], 0, 0
    for gid, e in sorted(show.items(), key=lambda kv: kv[1]["tip"]):
        tip = e["tip"]
        pre = e["state"] == "pre" and tip > t0
        markets = []
        if pre:
            markets += dk_markets(gid, e["dk"], espn_ts, f"espn:{e['league']} scoreboard odds (DraftKings) read {espn_ts}")
            n_dk += len(markets)
            for book, q in (quotes.get(gid) or {}).items():
                if not q:
                    continue
                for side in ("home", "away"):
                    ask = q.get(f"{side}_ask")
                    if ask is None or not (0 < ask < 100):
                        continue
                    tf = round(F.taker_fee(book, ask / 100.0) * 100, 3)
                    markets.append({"id": f"{gid}-{side}-{book}", "model": "board", "game_id": gid, "type": "moneyline", "side": side,
                                    "book": book, "book_label": BOOK_LABEL[book], "ask_cents": ask, "bid_cents": q.get(f"{side}_bid"),
                                    "price_utc": q["ts"], "source": q["source"], "taker_fee_cents_per_share": tf,
                                    "fair_cents": None, "edge_cents": None, "why": []})
                    n_quotes += 1
        # TEK model picks on this game: tag their markets (model + why + fair/edge); model fixed-unit entry
        g = pm.get(gid)
        picks = g["picks"] if g else []
        if g:
            for side, book, why, fair in g["legs"]:
                mid = f"{gid}-{side}-{book}"
                for m in markets:
                    if m["id"] == mid:
                        m["model"] = "tek-nba"
                        m["why"].append(why)
                        if m["fair_cents"] is None and fair is not None:
                            m["fair_cents"] = fair
                            m["edge_cents"] = round(fair - m["ask_cents"] - m["taker_fee_cents_per_share"], 2)
        for m in markets:
            c = _closing_entry(m, tip, t0)
            if c:
                c["league"] = e["league"]
                closing["markets"][m["id"]] = c
                if m.get("model") == "tek-nba" and m["id"] not in plog["markets"]:
                    plog["markets"][m["id"]] = {"model": "tek-nba", "game_id": gid, "side": m["side"], "book": m["book"],
                                                "entry_cents": m["ask_cents"], "entry_utc": m["price_utc"], "tip_utc": iso(tip),
                                                "source": m["source"], "taker_fee_cents_per_share": m["taker_fee_cents_per_share"],
                                                "fair_cents": m["fair_cents"], "edge_cents": m["edge_cents"],
                                                "home": e["home"]["abbreviation"], "away": e["away"]["abbreviation"]}
        board_games.append({"game_id": gid, "league": e["league"], "tip_utc": iso(tip), "matchup": e["matchup"],
                            "state": e["state"], "status_detail": e["detail"], "broadcast": e["broadcast"],
                            "home": dict(e["home"], score=e["home_score"]), "away": dict(e["away"], score=e["away_score"]),
                            "dk": e["dk"] if e["dk"] and not e["dk"].get("not_dk") else None, "dk_utc": espn_ts if pre else None,
                            "picks": picks, "markets": markets, "priced_this_run": pre})

    # prune
    def prune(d, days_):
        cut = t0 - dt.timedelta(days=days_)
        for k in [k for k, v in d.items() if (parse_t(v.get("tip_utc")) or t0) < cut]:
            del d[k]
    prune(closing["markets"], a.closing_days)
    prune(finals["games"], a.finals_days)
    prune(plog["markets"], a.keep_days)
    dur = round((now() - t0).total_seconds(), 1)
    per = {lg: sum(1 for g in board_games if g["league"] == lg) for lg in LEAGUES}
    runs["runs"] = ([{"utc": iso(t0), "sec": dur, "games": len(board_games), "by_league": per, "quotes": n_quotes, "dk_lines": n_dk,
                      "event": os.environ.get("GITHUB_EVENT_NAME"), "schedule": os.environ.get("CASINO_SCHEDULE")}]
                    + runs.get("runs", []))[:300]
    meta = {"schema_version": 2, "generated_utc": iso(t0), "build_seconds": dur,
            "cadence": "GitHub Actions (kamaaliliwai/tek3-) cron every 10 min, 6:00 AM-8:59 PM HST, plus finals sweeps 11:15 PM and 3:15 AM HST. "
                       "GitHub can delay or skip scheduled runs; see runs.json for real run times.",
            "fees": {b: F.RATES[b] for b in ("polymarket_us", "kalshi")}, "dk_fee": "none",
            "leagues": per, "notes": notes}
    def jsave_c(p, obj):
        Path(p).write_text(json.dumps(obj, separators=(",", ":")))
    jsave_c(out / "board.json", dict(meta, games=board_games))
    jsave_c(out / "closing.json", {"schema_version": 2, "updated_utc": iso(t0), "rule": "last snapshot strictly before tip; never after", "markets": closing["markets"]})
    jsave_c(out / "finals.json", {"schema_version": 2, "updated_utc": iso(t0), "source": "ESPN scoreboards (site.api.espn.com): NBA, CBB, NFL, CFB, NHL", "games": finals["games"]})
    jsave(out / "picks-log.json", {"schema_version": 1, "updated_utc": iso(t0), "rule": "first pre-tip snapshot price of each TEK pick market; fixed unit tracked by the app", "markets": plog["markets"]})
    jsave(out / "runs.json", runs)
    print(json.dumps({"games": len(board_games), "by_league": per, "exchange_quotes": n_quotes, "dk_lines": n_dk, "closes": len(closing["markets"]),
                      "finals": len(finals["games"]), "picks_logged": len(plog["markets"]), "sec": dur, "notes": notes}))


if __name__ == "__main__":
    main()
