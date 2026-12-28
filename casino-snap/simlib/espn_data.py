"""Vendored from the TEK sim feed (kamaaliliwai/TEK sim/espn_data.py) for TEK CASINO casino/sim files; NHL added.
ESPN public endpoints (no key): slate, team info, rosters, per-team player stats + team totals, NFL depth
charts, injuries. Every value is copied from ESPN; derived numbers are labelled with their formula."""
from __future__ import annotations
import datetime as dt, re
from concurrent.futures import ThreadPoolExecutor
from .util import get_json, parse_time, iso, hst_str, r, div, ET, now_utc

SITE = "https://site.api.espn.com/apis/site/v2/sports"

LEAGUES = {
    "nfl": {"path": "football/nfl", "kind": "football", "days": 7, "groups": [None], "college": False},
    "cfb": {"path": "football/college-football", "kind": "football", "days": 7, "groups": ["80", "81"], "college": True},
    "nba": {"path": "basketball/nba", "kind": "basketball", "days": 2, "groups": [None], "college": False},
    "cbb": {"path": "basketball/mens-college-basketball", "kind": "basketball", "days": 2, "groups": ["50"], "college": True},
    "nhl": {"path": "hockey/nhl", "kind": "hockey", "days": 2, "groups": [None], "college": False},
}


def src(league, what, tid=None):
    p = LEAGUES[league]["path"]
    return {
        "scoreboard": f"{SITE}/{p}/scoreboard",
        "team": f"{SITE}/{p}/teams/{tid}",
        "roster": f"{SITE}/{p}/teams/{tid}/roster",
        "stats": f"{SITE}/{p}/teams/{tid}/athletes/statistics?seasontype=2",
        "depth": f"{SITE}/{p}/teams/{tid}/depthcharts",
        "injuries": f"{SITE}/{p}/injuries",
        "schedule": f"{SITE}/{p}/teams/{tid}/schedule",
    }[what]


# ------------------------------------------------------------------ slate
def _odds(c):
    o = (c.get("odds") or [None])[0]
    if not o:
        return None
    ml = o.get("moneyline") or {}
    def cur(side, key="moneyline"):
        d = (ml.get(side) or {})
        return (d.get("close") or d.get("current") or d.get("open") or {}).get("odds")
    return {"provider": (o.get("provider") or {}).get("name"), "details": o.get("details"),
            "spread": o.get("spread"), "over_under": o.get("overUnder"),
            "home_moneyline": (o.get("homeTeamOdds") or {}).get("moneyLine") or cur("home"),
            "away_moneyline": (o.get("awayTeamOdds") or {}).get("moneyLine") or cur("away")}


def slate(league, start_utc, end_utc):
    """Upcoming (status pre) games tipping in [start_utc, end_utc]."""
    cfg = LEAGUES[league]
    d0 = start_utc.astimezone(ET).date() - dt.timedelta(days=1)
    d1 = end_utc.astimezone(ET).date()
    out, seen = [], set()
    d = d0
    while d <= d1:
        for grp in cfg["groups"]:
            p = {"dates": d.strftime("%Y%m%d"), "limit": 500}
            if grp:
                p["groups"] = grp
            sb = get_json(src(league, "scoreboard"), p) or {}
            for e in sb.get("events", []):
                if e["id"] in seen:
                    continue
                c = e["competitions"][0]
                st = c["status"]["type"]
                t = parse_time(c.get("date") or e.get("date"))
                if st.get("state") != "pre" or t is None or not (start_utc <= t <= end_utc):
                    continue
                if (c.get("status") or {}).get("type", {}).get("name") in ("STATUS_POSTPONED", "STATUS_CANCELED"):
                    continue
                cs = {x["homeAway"]: x for x in c["competitors"]}
                if "home" not in cs or "away" not in cs:
                    continue
                seen.add(e["id"])
                v = c.get("venue") or {}
                notes = [n.get("headline") for n in c.get("notes", []) if n.get("headline")]
                out.append({
                    "espn_id": e["id"], "league": league, "start_dt": t,
                    "home": cs["home"]["team"], "away": cs["away"]["team"],
                    "home_rank": ((cs["home"].get("curatedRank") or {}).get("current")),
                    "away_rank": ((cs["away"].get("curatedRank") or {}).get("current")),
                    "venue": {"name": v.get("fullName"), "city": (v.get("address") or {}).get("city"),
                              "state": (v.get("address") or {}).get("state"), "indoor": v.get("indoor")},
                    "neutral": bool(c.get("neutralSite")), "conference_game": c.get("conferenceCompetition"),
                    "name": e.get("name"), "short_name": e.get("shortName"), "notes": notes or None,
                    "season_type": (e.get("season") or {}).get("type"), "week": (e.get("week") or {}).get("number"),
                    "broadcast": ", ".join(n for b in c.get("broadcasts", []) for n in b.get("names", [])) or None,
                    "espn_line": _odds(c),
                })
        d += dt.timedelta(days=1)
    out.sort(key=lambda g: (g["start_dt"], g["espn_id"]))
    return out


# ------------------------------------------------------------------ team info
def _logo(t, rel):
    for l in t.get("logos") or []:
        if rel in (l.get("rel") or []) and "scoreboard" not in (l.get("rel") or []):
            return l.get("href")
    return None


def _rec_stats(item):
    return {s["name"]: s.get("value") for s in item.get("stats", [])}


def team_info(league, tid):
    d = get_json(src(league, "team", tid))
    if not d or "team" not in d:
        return None
    t = d["team"]
    recs = {i.get("type"): i for i in (t.get("record") or {}).get("items", [])}
    tot = _rec_stats(recs.get("total", {})) if recs.get("total") else {}
    logo = _logo(t, "default") or (f"https://a.espncdn.com/i/teamlogos/{'ncaa' if LEAGUES[league]['college'] else league}/500/{tid if LEAGUES[league]['college'] else t.get('abbreviation','').lower()}.png")
    return {
        "id": f"{league}-{tid}", "espn_id": str(tid), "league": league,
        "name": t.get("displayName"), "short_name": t.get("shortDisplayName"), "location": t.get("location"),
        "nickname": t.get("name"), "abbreviation": t.get("abbreviation"),
        "logo": logo, "logo_dark": _logo(t, "dark"),
        "color": ("#" + t["color"]) if t.get("color") else None,
        "alt_color": ("#" + t["alternateColor"]) if t.get("alternateColor") else None,
        "record": (recs.get("total") or {}).get("summary"),
        "record_home": (recs.get("home") or {}).get("summary"),
        "record_away": (recs.get("road") or recs.get("away") or {}).get("summary"),
        "standing": t.get("standingSummary"),
        "_record_stats": tot,
    }


# ------------------------------------------------------------------ roster
def _athlete(a):
    inj = a.get("injuries") or []
    return {
        "id": str(a.get("id")), "name": a.get("displayName") or a.get("fullName"), "short": a.get("shortName"),
        "jersey": a.get("jersey"), "pos": (a.get("position") or {}).get("abbreviation"),
        "status": (a.get("status") or {}).get("name"),
        "injury_status": inj[0].get("status") if inj else None,
        "exp": (a.get("experience") or {}).get("years"),
    }


def roster(league, tid):
    d = get_json(src(league, "roster", tid))
    if not d:
        return None
    out = []
    for a in d.get("athletes", []):
        if isinstance(a, dict) and "items" in a:          # football: grouped by unit
            for x in a["items"]:
                y = _athlete(x); y["unit"] = a.get("position"); out.append(y)
        else:
            out.append(_athlete(a))
    return out


# ------------------------------------------------------------------ per-team player stats + team totals
def _cats_to_dict(cats):
    out = {}
    for c in cats or []:
        for s in c.get("stats", []):
            out.setdefault(c.get("name"), {})[s["name"]] = s.get("value")
    return out


def team_player_stats(league, tid):
    """{'team': {category: {stat: value}}, 'players': {athlete_id: {'name','pos', category: {stat: value}}}}"""
    d = get_json(src(league, "stats", tid))
    if not d:
        return None
    players = {}
    for c in d.get("results") or []:
        for L in c.get("leaders", []):
            a = L.get("athlete") or {}
            pid = str(a.get("id"))
            p = players.setdefault(pid, {"name": a.get("displayName"), "pos": (a.get("position") or {}).get("abbreviation")})
            for cat, stats in _cats_to_dict(L.get("statistics")).items():
                p.setdefault(cat, {}).update(stats)
    season = d.get("requestedSeason") or d.get("season") or {}
    return {"team": _cats_to_dict(d.get("teamTotals")), "players": players,
            "season": {"year": season.get("year"), "type": season.get("type"), "name": season.get("displayName")}}


# ------------------------------------------------------------------ NFL depth chart
def depth_chart(league, tid, names):
    d = get_json(src(league, "depth", tid))
    if not d:
        return None
    out = []
    for f in d.get("depthchart") or []:
        pos = {}
        for key, p in (f.get("positions") or {}).items():
            ids = []
            for a in (p.get("athletes") or []):
                aid = str(a.get("id"))
                ids.append({"id": aid, "name": a.get("displayName") or names.get(aid)})
            pos[(p.get("position") or {}).get("abbreviation") or key.upper()] = ids
        out.append({"formation": f.get("name"), "positions": pos})
    return out


# ------------------------------------------------------------------ injuries
_ID = re.compile(r"/id/(\d+)")


def injuries(league):
    """{team_espn_id: [entries]} from the league injuries endpoint; {} if the endpoint has none."""
    d = get_json(src(league, "injuries")) or {}
    out = {}
    for t in d.get("injuries", []):
        lst = []
        for i in t.get("injuries", []):
            a = i.get("athlete") or {}
            aid = None
            for l in a.get("links", []):
                m = _ID.search(l.get("href", ""))
                if m:
                    aid = m.group(1); break
            det = i.get("details") or {}
            lst.append({
                "athlete_id": aid, "name": a.get("displayName"), "pos": (a.get("position") or {}).get("abbreviation"),
                "status": i.get("status"), "injury": det.get("type"), "detail": det.get("detail") if det.get("detail") != "Not Specified" else None,
                "side": det.get("side") if det.get("side") != "Not Specified" else None, "return_date": det.get("returnDate"),
                "comment": i.get("shortComment"), "date": iso(parse_time(i.get("date"))),
            })
        out[str(t.get("id"))] = lst
    return out


_SKIP_STATUS = {"STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_CANCELLED", "STATUS_SUSPENDED", "STATUS_FORFEIT"}


def team_schedule(league, tid):
    """Start times (aware UTC) of the team's games this season (current season type, plus the regular season when the
    current type is postseason). Postponed/canceled games dropped. None if ESPN returned nothing."""
    d = get_json(src(league, "schedule", tid))
    if not d:
        return None
    evs = list(d.get("events") or [])
    rs = d.get("requestedSeason") or {}
    st = rs.get("type") if isinstance(rs, dict) else None
    if st is not None and str(st) != "2":
        d2 = get_json(src(league, "schedule", tid), {"seasontype": 2})
        evs += list((d2 or {}).get("events") or [])
    out = set()
    for e in evs:
        comp = (e.get("competitions") or [{}])[0]
        stat = (((comp.get("status") or {}).get("type") or {}).get("name"))
        if stat in _SKIP_STATUS:
            continue
        t = parse_time(e.get("date") or comp.get("date"))
        if t:
            out.add(t)
    return sorted(out)


def rest_days(schedule, start_dt):
    """Calendar days (US Eastern) from the team's previous game to this game's start. None if no earlier game."""
    if not schedule or start_dt is None:
        return None
    prev = [t for t in schedule if t < start_dt - dt.timedelta(hours=3)]
    if not prev:
        return None
    return (start_dt.astimezone(ET).date() - prev[-1].astimezone(ET).date()).days


def fetch_team_bundle(league, tid, want_depth):
    info = team_info(league, tid)
    ros = roster(league, tid)
    stats = team_player_stats(league, tid)
    names = {p["id"]: p["name"] for p in (ros or [])}
    dc = depth_chart(league, tid, names) if want_depth else None
    sched = team_schedule(league, tid)
    return {"info": info, "roster": ros, "stats": stats, "depth": dc, "schedule": sched}


def fetch_teams(league, tids, threads=16):
    want_depth = league == "nfl"
    with ThreadPoolExecutor(threads) as ex:
        res = list(ex.map(lambda t: (t, fetch_team_bundle(league, t, want_depth)), sorted(tids)))
    return dict(res)
