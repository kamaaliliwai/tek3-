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

ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
BOOK_LABEL = {"polymarket_us": "Polymarket US", "kalshi": "Kalshi", "prophetx": "ProphetX"}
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


def espn_day(yyyymmdd):
    d = X._get(ESPN, {"dates": yyyymmdd, "limit": 50})
    return (d or {}).get("events", []) if d else None


def espn_games(dates):
    """event id -> {home, away team dicts, tip, status...} from ESPN scoreboards (ET dates)."""
    out, failed = {}, []
    for d in sorted(set(dates)):
        evs = espn_day(d)
        if evs is None:
            failed.append(d)
            continue
        for e in evs:
            c = e["competitions"][0]
            teams = {x["homeAway"]: x for x in c["competitors"]}
            st = c["status"]["type"]

            def team(x):
                t = x["team"]
                return {"id": t.get("id"), "abbreviation": t.get("abbreviation"), "displayName": t.get("displayName"),
                        "name": t.get("name") or t.get("shortDisplayName"), "location": t.get("location"),
                        "color": ("#" + t["color"]) if t.get("color") else None,
                        "alt_color": ("#" + t["alternateColor"]) if t.get("alternateColor") else None,
                        "logo": t.get("logo")}
            def score(x):
                try:
                    return int(x.get("score"))
                except (TypeError, ValueError):
                    return None
            out[str(e["id"])] = {
                "home": team(teams["home"]), "away": team(teams["away"]),
                "tip": parse_t(c.get("date") or e.get("date")),
                "status_name": st.get("name"), "state": st.get("state"), "completed": bool(st.get("completed")),
                "detail": st.get("shortDetail") or st.get("detail"),
                "home_score": score(teams["home"]), "away_score": score(teams["away"]),
            }
    return out, failed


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="feed.json")
    ap.add_argument("--out", required=True, help="existing casino/ dir (previous files are read and updated)")
    ap.add_argument("--keep-days", type=int, default=120)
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
    # games worth looking at: not final in our finals file, tip within the last 3 days or later
    keep = {}
    for gid, g in pm.items():
        tip = parse_t(g["tip"])
        if tip is None:
            notes.append(f"{gid}: no tip time in state")
            continue
        fin = finals["games"].get(gid)
        if fin and fin.get("final_status") in ("final", "postponed", "canceled") and tip < t0 - dt.timedelta(hours=36):
            continue
        if tip < t0 - dt.timedelta(days=3):
            continue
        keep[gid] = dict(g, tip_dt=tip)
    et = dt.timezone(dt.timedelta(hours=-5))
    dates = {g["tip_dt"].astimezone(et).strftime("%Y%m%d") for g in keep.values()}
    eg, failed = espn_games(dates) if dates else ({}, [])
    for d in failed:
        notes.append(f"ESPN scoreboard {d} failed this run")

    km = None
    board_games, n_quotes = [], 0
    for gid, g in sorted(keep.items(), key=lambda kv: kv[1]["tip_dt"]):
        e = eg.get(gid)
        tip = (e or {}).get("tip") or g["tip_dt"]
        pre = tip > t0 and (e is None or e["state"] == "pre")
        # ---- finals (official ESPN status)
        if e:
            sn = (e["status_name"] or "").upper()
            fs = None
            if e["completed"] and sn in ("STATUS_FINAL", "STATUS_FULL_TIME", "STATUS_FINAL_OT") or (e["completed"] and "FINAL" in sn):
                fs = "final"
            elif "POSTPONED" in sn:
                fs = "postponed"
            elif "CANCEL" in sn or "FORFEIT" in sn:
                fs = "canceled"
            if fs:
                prev = finals["games"].get(gid) or {}
                finals["games"][gid] = {"final_status": fs, "espn_status": e["status_name"], "detail": e["detail"],
                                        "home": e["home"]["abbreviation"], "away": e["away"]["abbreviation"],
                                        "home_score": e["home_score"] if fs == "final" else None,
                                        "away_score": e["away_score"] if fs == "final" else None,
                                        "tip_utc": iso(tip), "recorded_utc": prev.get("recorded_utc") or iso(t0), "checked_utc": iso(t0)}
        # ---- live prices before tip
        quotes = {}
        if pre and e:
            books = {b for (_, b, _, _) in g["legs"] if b}
            if "kalshi" in books:
                if km is None:
                    km = X.kalshi_markets() or []
                quotes["kalshi"] = X.kalshi_quote(km, e["home"], e["away"], iso(tip)) if km else None
            if "polymarket_us" in books:
                quotes["polymarket_us"] = X.poly_quote(e["home"], e["away"], iso(tip))
        markets, seen = [], set()
        for side, book, why, fair in g["legs"]:
            if not book:
                continue
            mid = f"{gid}-{side}-{book}"
            if mid in seen:
                for m in markets:
                    if m["id"] == mid:
                        m["why"].append(why)
                        if m["fair_cents"] is None and fair is not None:
                            m["fair_cents"] = fair
                continue
            seen.add(mid)
            q = quotes.get(book)
            ask = q.get(f"{side}_ask") if q else None
            bid = q.get(f"{side}_bid") if q else None
            ts = q.get("ts") if q else None
            src = q.get("source") if q else None
            if ask is not None:
                n_quotes += 1
            tf = None
            edge = None
            if ask is not None and 0 < ask < 100:
                tf = round(F.taker_fee(book, ask / 100.0) * 100, 3)
                if fair is not None:
                    edge = round(fair - ask - tf, 2)
            m = {"id": mid, "model": "tek-nba", "game_id": gid, "type": "moneyline", "side": side, "book": book,
                 "book_label": BOOK_LABEL.get(book, book), "ask_cents": ask, "bid_cents": bid, "price_utc": ts,
                 "source": src, "taker_fee_cents_per_share": tf, "fair_cents": fair, "edge_cents": edge, "why": [why]}
            markets.append(m)
            # closing: last snapshot strictly before tip
            if ask is not None and ts:
                st = parse_t(ts)
                if st and st < tip:
                    closing["markets"][mid] = {"ask_cents": ask, "bid_cents": bid, "snap_utc": ts, "tip_utc": iso(tip),
                                               "min_before_tip": round((tip - st).total_seconds() / 60, 1), "source": src}
                # model auto-track: first price seen before tip = the model's fixed-unit entry
                if st and st < tip and mid not in plog["markets"]:
                    plog["markets"][mid] = {"model": "tek-nba", "game_id": gid, "side": side, "book": book,
                                            "entry_cents": ask, "entry_utc": ts, "tip_utc": iso(tip), "source": src,
                                            "taker_fee_cents_per_share": tf, "fair_cents": fair, "edge_cents": edge,
                                            "home": e["home"]["abbreviation"] if e else None,
                                            "away": e["away"]["abbreviation"] if e else None}
        board_games.append({
            "game_id": gid, "league": "nba", "tip_utc": iso(tip), "matchup": g["matchup"],
            "state": (e or {}).get("state"), "status_detail": (e or {}).get("detail"),
            "home": (e or {}).get("home"), "away": (e or {}).get("away"),
            "picks": g["picks"], "markets": markets,
            "priced_this_run": bool(quotes),
        })

    # prune
    cut = t0 - dt.timedelta(days=a.keep_days)
    for d in (closing["markets"], finals["games"], plog["markets"]):
        for k in [k for k, v in d.items() if (parse_t(v.get("tip_utc")) or t0) < cut]:
            del d[k]
    dur = round((now() - t0).total_seconds(), 1)
    runs["runs"] = ([{"utc": iso(t0), "sec": dur, "games": len(board_games), "quotes": n_quotes,
                      "event": os.environ.get("GITHUB_EVENT_NAME"), "schedule": os.environ.get("CASINO_SCHEDULE")}]
                    + runs.get("runs", []))[:300]
    meta = {"schema_version": 1, "generated_utc": iso(t0), "build_seconds": dur,
            "cadence": "GitHub Actions (kamaaliliwai/tek3-) cron every 10 min, 6:00 AM-5:59 PM HST, plus finals sweeps 11:15 PM and 3:15 AM HST. "
                       "GitHub can delay or skip scheduled runs; see runs.json for real run times.",
            "fees": {b: F.RATES[b] for b in ("polymarket_us", "kalshi")},
            "notes": notes}
    jsave(out / "board.json", dict(meta, games=board_games))
    jsave(out / "closing.json", {"schema_version": 1, "updated_utc": iso(t0), "rule": "last snapshot strictly before tip; never after", "markets": closing["markets"]})
    jsave(out / "finals.json", {"schema_version": 1, "updated_utc": iso(t0), "source": "ESPN NBA scoreboard (site.api.espn.com)", "games": finals["games"]})
    jsave(out / "picks-log.json", {"schema_version": 1, "updated_utc": iso(t0), "rule": "first pre-tip snapshot price of each TEK pick market; fixed unit tracked by the app", "markets": plog["markets"]})
    jsave(out / "runs.json", runs)
    print(json.dumps({"games": len(board_games), "quotes": n_quotes, "closes": len(closing["markets"]),
                      "finals": len(finals["games"]), "picks_logged": len(plog["markets"]), "sec": dur, "notes": notes}))


if __name__ == "__main__":
    main()
