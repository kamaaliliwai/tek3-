"""TEK CASINO sim files: makes every game on the casino board watchable in the TEK sim.

Runs in the public repo kamaaliliwai/tek3- (sim step inside workflow casino-snap.yml, at most hourly). Reads casino/board.json (the casino snapshot) and
sim/sim-feed.json (the nightly TEK sim feed). For every board game that has NOT started and is NOT already a game file
in the nightly sim feed (all NHL games; basketball/football games outside the nightly window), it writes one game file
in the sim feed's game-file format from ESPN's free public endpoints:
  casino/sim/<league>-<espn id>.json   + casino/sim/index.json
Team info, rosters, per-player season stats and team totals, injuries and schedules (rest days) come from ESPN.
NHL adds per-skater goals / assists / shots / TOI / PIM and per-goalie save % (ESPN team athletes statistics).
NFL tendencies here are ESPN team totals only (the nightly feed adds nflverse); this is stated in the file.
Nothing is invented: a value ESPN does not give is null. Lines in the file are the casino snapshot's DraftKings line.
"""
from __future__ import annotations
import argparse, datetime as dt, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from simlib import espn_data as E, derive as D, util as U  # noqa: E402

SCHEMA_VERSION = 1


def jload(p, default):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def amer(v):
    if v is None:
        return None
    try:
        n = int(round(float(v)))
    except (TypeError, ValueError):
        return None
    return f"+{n}" if n > 0 else str(n)


def espn_line(dk):
    """The casino snapshot DraftKings line in the sim feed's espn_line shape (spread = home spread, ESPN sign)."""
    if not dk:
        return None
    hs = dk.get("home_spread")
    return {"provider": "DraftKings", "details": dk.get("details"), "spread": hs, "over_under": dk.get("total"),
            "home_moneyline": amer(dk.get("home_ml")), "away_moneyline": amer(dk.get("away_ml")),
            "home_spread_odds": dk.get("home_spread_odds"), "away_spread_odds": dk.get("away_spread_odds"),
            "over_odds": dk.get("over_odds"), "under_odds": dk.get("under_odds")}


# ------------------------------------------------------------------ hockey
def _cat(d, cat, k):
    return ((d or {}).get(cat) or {}).get(k)


def hockey_tendencies(team, rec):
    """Team per-game numbers from ESPN team totals (regular season) + record."""
    if not team:
        return None
    g = _cat(team, "general", "games")
    st = (rec or {})
    return {
        "games": g,
        "goals_per_game": U.div(_cat(team, "offensive", "goals"), g, 3),
        "goals_against_per_game": U.r(_cat(team, "defensive", "avgGoalsAgainst"), 3),
        "shots_per_game": U.div(_cat(team, "offensive", "shotsTotal"), g, 2),
        "shots_against_per_game": U.div(_cat(team, "defensive", "shotsAgainst"), g, 2),
        "shooting_pct": U.r((_cat(team, "offensive", "shootingPct") or 0) / 100.0, 4) if _cat(team, "offensive", "shootingPct") is not None else None,
        "save_pct": U.r(_cat(team, "defensive", "savePct"), 4),
        "faceoff_pct": U.r((_cat(team, "offensive", "faceoffPercent") or 0) / 100.0, 4) if _cat(team, "offensive", "faceoffPercent") is not None else None,
        "pp_goals": st.get("powerPlayGoals"), "pp_opportunities": st.get("powerPlayOpportunities"),
        "pp_opportunities_per_game": U.div(st.get("powerPlayOpportunities"), st.get("gamesPlayed") or g, 3),
        "times_shorthanded_per_game": U.div(st.get("timesShortHanded"), st.get("gamesPlayed") or g, 3),
        "pp_goals_against": st.get("powerPlayGoalsAgainst"), "times_shorthanded": st.get("timesShortHanded"),
        "pim_per_game": U.div(_cat(team, "penalties", "penaltyMinutes"), g, 2),
        "shootout_attempts": _cat(team, "offensive", "shootoutAttempts"), "shootout_goals": _cat(team, "offensive", "shootoutGoals"),
        "shootout_save_pct": U.r(_cat(team, "defensive", "shootoutSavePct"), 3),
        "points_per_game": U.r(st.get("avgPointsFor"), 3), "points_allowed_per_game": U.r(st.get("avgPointsAgainst"), 3),
        "record_ot_losses": st.get("otLosses"),
    }


def hockey_usage(players):
    out = {}
    for pid, p in (players or {}).items():
        gen, o, d, pen = p.get("general") or {}, p.get("offensive") or {}, p.get("defensive") or {}, p.get("penalties") or {}
        row = {"gp": gen.get("games"), "toi_pg_sec": U.r(gen.get("timeOnIcePerGame"), 1),
               "g": o.get("goals"), "a": o.get("assists"), "sog": o.get("shotsTotal"), "ppg": o.get("powerPlayGoals"),
               "fow": o.get("faceoffsWon"), "fol": o.get("faceoffsLost"), "pim": pen.get("penaltyMinutes"),
               "so_att": o.get("shootoutAttempts"), "so_goals": o.get("shootoutGoals")}
        if d.get("savePct") is not None or d.get("saves") is not None:
            row.update({"gs_wins": gen.get("wins"), "losses": gen.get("losses"), "sv_pct": U.r(d.get("savePct"), 4), "gaa": U.r(d.get("avgGoalsAgainst"), 3),
                        "saves": d.get("saves"), "shots_against": d.get("shotsAgainst"), "so_sv_pct": U.r(d.get("shootoutSavePct"), 3)})
        out[pid] = {k: v for k, v in row.items() if v is not None}
    return out


# ------------------------------------------------------------------ team detail (same shape as the nightly sim feed)
def team_detail(lg, tid, b, inj, gaps):
    cfg = E.LEAGUES[lg]
    info = b.get("info")
    if not info:
        gaps.append(f"{lg}: team {tid} info unavailable from ESPN")
        info = {"id": f"{lg}-{tid}", "espn_id": str(tid), "league": lg}
    rec = info.pop("_record_stats", {}) or {}
    st = b.get("stats") or {}
    tteam, tplayers = st.get("team"), st.get("players")
    det = {"team_id": info["id"], "stats_season": st.get("season")}
    if cfg["kind"] == "hockey":
        det["tendencies"] = hockey_tendencies(tteam, rec)
        det["tendencies_source"] = "ESPN team totals (regular season) + team record stats (power play, shorthanded)"
        usage = hockey_usage(tplayers)
        usage_src = "ESPN per-team player stats (season totals: G, A, SOG, TOI/G, PIM, faceoffs; goalies SV%, GAA)"
    elif cfg["kind"] == "football":
        tnd = D.football_tendencies_espn(tteam, rec, cfg["college"])
        det["tendencies"] = tnd
        det["tendencies_espn"] = tnd if lg == "nfl" else None
        det["tendencies_source"] = "ESPN team totals (regular season) + record" + (" (casino sim file: no nflverse play-by-play tendencies)" if lg == "nfl" else "")
        g_ = (tnd or {}).get("games")
        usage = D.football_usage_espn(tplayers, g_, cfg["college"])
        usage_src = "ESPN per-team player stats (season totals; *_pg = total / team games)"
    else:
        tnd = D.basketball_tendencies(tteam, rec, lg, tplayers)
        parts = (tnd or {}).pop("_poss_parts", None) if tnd else None
        det["tendencies"] = tnd
        det["tendencies_source"] = "ESPN team totals (regular season) + record"
        usage = D.basketball_usage(tplayers, parts, lg)
        usage_src = "ESPN per-team player stats (per-game averages); usage_pct derived (Basketball-Reference formula)"
    roster = b.get("roster") or []
    if not roster:
        gaps.append(f"{lg}: roster unavailable for {info.get('abbreviation') or tid}")
    for p in roster:
        p["usage"] = usage.get(p["id"])
    det["roster"] = roster
    det["usage_source"] = usage_src
    rid = {p["id"] for p in roster}
    off = [{"id": pid, "name": (tplayers or {}).get(pid, {}).get("name"), "usage": u} for pid, u in usage.items() if pid not in rid]
    det["stats_players_not_on_roster"] = off or None
    det["depth_chart"] = b.get("depth") if lg == "nfl" else None
    il = inj.get(str(tid))
    if il is None and cfg["college"]:
        il = [{"athlete_id": p["id"], "name": p["name"], "pos": p["pos"], "status": p["injury_status"], "injury": None, "detail": None,
               "side": None, "return_date": None, "comment": None, "date": None, "source": "ESPN roster injury status"} for p in roster if p.get("injury_status")]
    det["injuries"] = il or []
    det["injuries_source"] = "ESPN league injuries endpoint" if inj.get(str(tid)) is not None else ("ESPN roster injury status" if il else "none listed by ESPN")
    return info, det


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", default="casino/board.json")
    ap.add_argument("--simfeed", default="sim/sim-feed.json")
    ap.add_argument("--out", default="casino/sim")
    a = ap.parse_args()
    t0 = dt.datetime.now(dt.timezone.utc)
    board = jload(a.board, {}) or {}
    feed = jload(a.simfeed, {}) or {}
    in_feed = {str(g.get("espn_id")) for g in feed.get("games", []) if g.get("file")}
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    want = {}
    for g in board.get("games", []):
        lg = g.get("league")
        if lg not in E.LEAGUES or g.get("state") not in ("pre", "in"):
            continue
        if lg != "nhl" and str(g.get("game_id")) in in_feed:
            continue
        want.setdefault(lg, []).append(g)
    gaps, index = [], []
    keep = set()
    for lg, games in want.items():
        inj = E.injuries(lg)
        tids = {str(g["home"]["id"]) for g in games} | {str(g["away"]["id"]) for g in games}
        bundles = E.fetch_teams(lg, tids, threads=8)
        teams = {}
        for tid in tids:
            teams[tid] = team_detail(lg, tid, bundles.get(tid) or {}, inj, gaps)
        for g in games:
            gid = str(g["game_id"])
            start = U.parse_time(g.get("tip_utc"))
            hid, aid = str(g["home"]["id"]), str(g["away"]["id"])
            rest = {}
            for side, tid in (("home", hid), ("away", aid)):
                rest[side] = E.rest_days((bundles.get(tid) or {}).get("schedule"), start)
            rec = {
                "id": f"{lg}-{gid}", "espn_id": gid, "league": lg,
                "start_utc": U.iso(start), "start_hst": U.hst_str(start),
                "home_team_id": f"{lg}-{hid}", "away_team_id": f"{lg}-{aid}", "home_rank": None, "away_rank": None,
                "name": f"{g['away'].get('displayName')} at {g['home'].get('displayName')}", "short_name": g.get("matchup"),
                "notes": None, "venue": None, "neutral": None, "conference_game": None, "week": None, "season_type": 2,
                "broadcast": g.get("broadcast"), "espn_line": espn_line(g.get("dk")), "espn_line_utc": g.get("dk_utc"),
                "home_rest_days": rest["home"], "away_rest_days": rest["away"],
                "home_b2b": None if rest["home"] is None else rest["home"] == 1, "away_b2b": None if rest["away"] is None else rest["away"] == 1,
                "prices": {}, "simulatable": True, "model": None, "model_note": "No model (casino sim file)",
                "file": f"casino/sim/{lg}-{gid}.json", "source": "casino sim file (casino-snap/simsnap.py)",
            }
            hi, hd = teams[hid]
            ai, ad = teams[aid]
            body = {"schema_version": SCHEMA_VERSION, "generated_at": U.iso(t0), "game": rec, "home": hd, "away": ad,
                    "teams": {hi["id"]: hi, ai["id"]: ai}, "model": None}
            name = f"{lg}-{gid}.json"
            (out / name).write_text(json.dumps(body, separators=(",", ":")))
            keep.add(name)
            index.append({"id": rec["id"], "espn_id": gid, "league": lg, "start_utc": rec["start_utc"], "file": rec["file"],
                          "home_team_id": rec["home_team_id"], "away_team_id": rec["away_team_id"],
                          "home_players": len(hd.get("roster") or []), "away_players": len(ad.get("roster") or [])})
    for f in out.glob("*.json"):
        if f.name != "index.json" and f.name not in keep:
            f.unlink()
    errs = [f"{u}: {e}" for u, e in U.ERRORS][:40]
    (out / "index.json").write_text(json.dumps({
        "schema_version": SCHEMA_VERSION, "generated_utc": U.iso(t0), "generated_hst": U.hst_str(t0),
        "board_generated_utc": board.get("generated_utc"), "sim_feed_generated": feed.get("generated_at"),
        "games": index, "gaps": gaps, "fetch_errors": errs,
        "note": "Game files for board games that are not in the nightly sim feed (all NHL; basketball/football outside its window). "
                "Same format as sim/games/*.json; lines are the casino snapshot DraftKings line.",
    }, separators=(",", ":")))
    print(f"casino sim files: {len(index)} games ({', '.join(f'{k} {len(v)}' for k, v in want.items())}); gaps {len(gaps)}; fetch errors {len(U.ERRORS)}")


if __name__ == "__main__":
    main()
