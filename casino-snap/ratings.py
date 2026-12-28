"""TEK CASINO video-game player ratings, joined to ESPN athlete ids (public repo kamaaliliwai/tek3-, workflow ratings.yml).

Real published numbers only; nothing is estimated:
  NFL  Madden NFL (current)          https://www.ea.com/games/madden-nfl/ratings              (EA, public, no login)
  CFB  EA SPORTS College Football     https://www.ea.com/games/ea-sports-college-football/ratings
  NHL  EA SPORTS NHL                  https://www.ea.com/games/nhl/ratings  (EA publishes its top players only)
  NBA  NBA 2K27 (2kratings.com team pages: OVR, 3PT, DNK). The site answers scripts with a captcha, so this file is
       a one-time pull (ratings/nba-2k27-source.jsonl, read in a browser) that the weekly job re-joins but cannot refresh.
  CBB  no current college basketball video game -> no ratings (file says so).
Output: ratings/<sport>.json = {game, source, pulled_utc, players: {espn_athlete_id: {n, team, pos, ovr, a: {attr: value}}},
        match: {espn_roster_players, matched, rate_pct, source_players, source_matched, ...}}
A player with no match keeps no entry (the sim falls back to his real stats).
"""
from __future__ import annotations
import argparse, datetime as dt, json, re, sys, time, unicodedata
from pathlib import Path
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from simlib import util as U  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-US,en;q=0.9"}
SITE = "https://site.api.espn.com/apis/site/v2/sports"
EA = {
    "nfl": ("madden-nfl", "football/nfl", None),
    "cfb": ("ea-sports-college-football", "football/college-football", "80"),
    "nhl": ("nhl", "hockey/nhl", None),
}
KEEP = {
    "fb": ["speed", "acceleration", "agility", "changeOfDirection", "jukeMove", "spinMove", "stiffArm", "trucking", "breakTackle", "bCVision", "carrying",
           "catching", "catchInTraffic", "spectacularCatch", "shortRouteRunning", "mediumRouteRunning", "deepRouteRunning", "release",
           "throwPower", "throwAccuracyShort", "throwAccuracyMid", "throwAccuracyDeep", "throwUnderPressure", "throwOnTheRun", "playAction",
           "kickPower", "kickAccuracy", "kickReturn", "tackle", "pursuit", "hitPower", "playRecognition", "manCoverage", "zoneCoverage", "press",
           "powerMoves", "finesseMoves", "blockShedding", "awareness"],
    "hk": ["speed", "acceleration", "agility", "puckControl", "deking", "passing", "vision", "offensiveAwareness", "defensiveAwareness",
           "wristshotAccuracy", "wristshotPower", "slapshotAccuracy", "slapshotPower", "faceoffs", "discipline", "shotBlocking", "stickChecking", "bodyChecking",
           "glovesideHigh", "glovesideLow", "sticksideHigh", "sticksideLow", "fiveHole", "reboundControl", "angles", "breakaway", "shotRecover", "poise", "pokeCheck"],
}


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b\.?", " ", s)
    return re.sub(r"[^a-z]", "", s)


def tnorm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower().replace("&", "and")
    s = re.sub(r"\bst\.?\b", "state", s)
    return re.sub(r"[^a-z0-9]", "", s)


def next_data(html):
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else None


def ea_pull(slug, keep):
    url = f"https://www.ea.com/games/{slug}/ratings"
    out, page, total, game, it_label = [], 1, None, None, None
    s = requests.Session(); s.headers.update(UA)
    while page < 400:
        r = None
        for k in range(3):
            try:
                r = s.get(url, params={"page": page} if page > 1 else None, timeout=40)
                if r.status_code == 200:
                    break
            except Exception:
                r = None
            time.sleep(2 + k)
        if r is None or r.status_code != 200:
            raise RuntimeError(f"{url} page {page}: HTTP {getattr(r, 'status_code', 'error')}")
        d = next_data(r.text) or {}
        pp = (d.get("props") or {}).get("pageProps") or {}
        rd = pp.get("ratingDetails") or {}
        if game is None:
            gd = pp.get("gameDetails") or {}
            m = re.search(r"(EA SPORTS[^.]*?\d{2}|Madden NFL \d{2}|NHL\S* \d{2}|College Football \d{2})", gd.get("shortDescription") or "")
            game = m.group(1).replace("\u2122", "").replace("\u00ae", "") if m else slug
        items = rd.get("items") or []
        total = rd.get("totalItems") or total
        for it in items:
            st = it.get("stats") or {}
            a = {k: (st.get(k) or {}).get("value") for k in keep if isinstance(st.get(k), dict) and (st.get(k) or {}).get("value") is not None}
            out.append({"name": f"{it.get('firstName', '')} {it.get('lastName', '')}".strip(), "team": ((it.get("team") or {}).get("label")),
                        "pos": ((it.get("position") or {}).get("shortLabel")), "ovr": it.get("overallRating"), "a": a,
                        "iteration": ((it.get("iteration") or {}).get("label"))})
            it_label = it_label or ((it.get("iteration") or {}).get("label"))
        if not items or (total and len(out) >= total):
            break
        page += 1
        time.sleep(0.4)
    return {"game": game, "source": url, "iteration": it_label, "rows": out, "total_listed": total}


def espn_rosters(path, group):
    tl = U.get_json(f"{SITE}/{path}/teams", {"limit": 400, **({"groups": group} if group else {})}) or {}
    teams = [t["team"] for sp in tl.get("sports", []) for lg in sp.get("leagues", []) for t in lg.get("teams", [])]
    res = []
    for t in teams:
        d = U.get_json(f"{SITE}/{path}/teams/{t['id']}/roster") or {}
        ps = []
        for a in d.get("athletes", []):
            for x in (a.get("items") if isinstance(a, dict) and "items" in a else [a]):
                ps.append({"id": str(x.get("id")), "name": x.get("displayName") or x.get("fullName"), "pos": (x.get("position") or {}).get("abbreviation")})
        res.append({"id": str(t["id"]), "names": {tnorm(t.get(k)) for k in ("displayName", "location", "shortDisplayName", "name", "nickname") if t.get(k)},
                    "display": t.get("displayName"), "players": ps})
    return res


def join(src_rows, teams):
    """source rows -> ESPN ids: same team (name match) + same normalized name; else a league-wide unique name match."""
    by_team = {}
    for t in teams:
        for n in t["names"]:
            by_team.setdefault(n, []).append(t)
    league = {}
    for t in teams:
        for p in t["players"]:
            league.setdefault(norm(p["name"]), []).append(p)
    out, matched_src, unmatched = {}, 0, []
    for r in src_rows:
        cand = None
        ts = by_team.get(tnorm(r["team"])) or []
        if len(ts) == 1:
            for p in ts[0]["players"]:
                if norm(p["name"]) == norm(r["name"]):
                    cand = p; break
        if cand is None and len(ts) == 1:  # same team, same last name, same first initial (Matt/Matthew, Nic/Nicolas)
            parts = str(r["name"]).split()
            if len(parts) >= 2:
                last, ini = norm(" ".join(parts[1:])), norm(parts[0])[:1]
                c2 = [p for p in ts[0]["players"] if len(str(p["name"]).split()) >= 2 and norm(" ".join(str(p["name"]).split()[1:])) == last and norm(str(p["name"]).split()[0])[:1] == ini]
                if len(c2) == 1:
                    cand = c2[0]
        if cand is None:
            L = league.get(norm(r["name"])) or []
            if len(L) == 1:
                cand = L[0]
        if cand is None:
            unmatched.append(f"{r['name']} ({r['team']})"); continue
        if cand["id"] in out:
            continue
        matched_src += 1
        out[cand["id"]] = {"n": r["name"], "team": r["team"], "pos": r.get("pos"), "ovr": r.get("ovr"), "a": r.get("a") or {}}
    ids = set(out)
    cov = [t for t in teams if any(p["id"] in ids for p in t["players"])]  # ESPN teams the game actually covers (CFB: FBS)
    tot = sum(len(t["players"]) for t in cov)
    return out, {"espn_teams": len(teams), "espn_teams_covered": len(cov), "espn_roster_players": tot, "espn_roster_players_all_teams": sum(len(t["players"]) for t in teams),
                 "matched": len(out), "rate_pct": round(100.0 * len(out) / tot, 1) if tot else None,
                 "source_players": len(src_rows), "source_matched": matched_src,
                 "source_match_pct": round(100.0 * matched_src / len(src_rows), 1) if src_rows else None, "unmatched_source_sample": unmatched[:25]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="ratings")
    ap.add_argument("--sports", default="nfl,cfb,nhl,nba,cbb")
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    now = U.iso(dt.datetime.now(dt.timezone.utc))
    summary = {}
    for sp in a.sports.split(","):
        try:
            if sp == "cbb":
                body = {"sport": "cbb", "game": None, "note": "No current college basketball video game exists, so CBB players have no game rating (none is made up).",
                        "pulled_utc": now, "players": {}, "match": {"rate_pct": None}}
            elif sp == "nba":
                srcf = out / "nba-2k27-source.jsonl"
                rows = [json.loads(l) for l in srcf.read_text().splitlines() if l.strip()]
                src_rows = [{"name": r["name"], "team": r["team"], "pos": r.get("pos"), "ovr": r.get("ovr"),
                             "a": {k2: r[k] for k, k2 in (("three", "three_point_shot"), ("dunk", "driving_dunk")) if r.get(k) is not None}} for r in rows]
                teams = espn_rosters("basketball/nba", None)
                players, match = join(src_rows, teams)
                body = {"sport": "nba", "game": "NBA 2K27", "source": "https://www.2kratings.com/teams/<team> (current NBA 2K27 roster table: OVR, 3PT = Three-Point Shot, DNK = Driving Dunk)",
                        "source_pulled": "2026-12-27 (browser read; the site serves scripts a captcha, so the weekly job cannot refresh it)",
                        "auto_refresh": False, "pulled_utc": now, "attrs": ["three_point_shot", "driving_dunk"], "players": players, "match": match}
            else:
                slug, path, group = EA[sp]
                keep = KEEP["hk" if sp == "nhl" else "fb"]
                ea = ea_pull(slug, keep)
                teams = espn_rosters(path, group)
                players, match = join(ea["rows"], teams)
                body = {"sport": sp, "game": ea["game"], "source": ea["source"], "iteration": ea["iteration"], "auto_refresh": True,
                        "pulled_utc": now, "attrs": keep, "players": players, "match": match,
                        "note": "EA lists its top players only" if sp == "nhl" else None}
            (out / f"{sp}.json").write_text(json.dumps(body, separators=(",", ":")))
            summary[sp] = {k: body["match"].get(k) for k in ("espn_roster_players", "matched", "rate_pct", "source_players", "source_match_pct")}
            summary[sp]["game"] = body.get("game")
        except Exception as e:  # keep the last good file; report the failure
            summary[sp] = {"error": repr(e)[:300]}
    prev = {}
    try:
        prev = json.loads((out / "index.json").read_text())
    except Exception:
        pass
    idx = {"generated_utc": now, "sports": {**(prev.get("sports") or {}), **{k: v for k, v in summary.items() if "error" not in v}},
           "errors": {k: v["error"] for k, v in summary.items() if "error" in v}}
    (out / "index.json").write_text(json.dumps(idx, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
