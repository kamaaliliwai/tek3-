"""Team tendencies and per-player usage derived from ESPN team totals / per-team player stats.
Every output carries the exact source; derived values name their formula in TENDENCY_DEFS (written to the feed)."""
from __future__ import annotations
from .util import r, div

FOOTBALL_ESPN_DEFS = {
    "games": "ESPN teamTotals passing.teamGamesPlayed",
    "plays_per_game": "rushing.totalOffensivePlays / games",
    "rush_attempts_per_game": "rushing.rushingAttempts / games",
    "pass_attempts_per_game": "passing.passingAttempts / games",
    "run_rate": "rushingAttempts / (rushingAttempts + passingAttempts + sacks)  (college: NCAA counts sacks as rushes, so sacks are already inside rushingAttempts and are not added)",
    "pass_rate": "1 - run_rate",
    "yards_per_rush": "rushing.yardsPerRushAttempt",
    "yards_per_pass_attempt": "passing.yardsPerPassAttempt",
    "completion_pct": "passing.completionPct / 100",
    "sack_rate": "passing.sacks / (passingAttempts + sacks)",
    "interceptions_per_game": "passing.interceptions / games",
    "fumbles_lost_per_game": "miscellaneous.fumblesLost / games",
    "turnovers_per_game": "miscellaneous.totalGiveaways / games",
    "takeaways_per_game": "miscellaneous.totalTakeaways / games",
    "penalties_per_game": "miscellaneous.totalPenalties / games",
    "penalty_yards_per_game": "miscellaneous.totalPenaltyYards / games",
    "third_down_conv_pct": "miscellaneous.thirdDownConvPct / 100",
    "fourth_down_attempts_per_game": "miscellaneous.fourthDownAttempts / games",
    "fourth_down_conv_pct": "miscellaneous.fourthDownConvPct / 100",
    "fourth_down_go_rate": "APPROX: fourthDownAttempts / (fourthDownAttempts + punts + fieldGoalAttempts)  (season totals; FG tries on non-4th downs are rare)",
    "two_point_conversions_made": "scoring.totalTwoPointConvs (made only; ESPN gives no attempts for college)",
    "punts_per_game": "punting.punts / games",
    "gross_punt_avg": "punting.grossAvgPuntYards",
    "fg_attempts_per_game": "kicking.fieldGoalAttempts / games",
    "fg_pct": "kicking.fieldGoalPct / 100",
    "fg_attempts_by_distance": "kicking.fieldGoalAttempts1_19 .. fieldGoalAttempts50 (season totals)",
    "fg_made_by_distance": "kicking.fieldGoalsMade1_19 .. fieldGoalsMade50 (season totals)",
    "xp_pct": "kicking.extraPointPct / 100",
    "time_of_possession_sec_per_game": "miscellaneous.possessionTimeSeconds / games",
    "points_per_game": "ESPN team record avgPointsFor",
    "points_allowed_per_game": "ESPN team record avgPointsAgainst",
}

BASKETBALL_DEFS = {
    "games": "ESPN teamTotals general.gamesPlayed",
    "points_per_game": "offensive.avgPoints",
    "points_allowed_per_game": "ESPN team record avgPointsAgainst",
    "fga_per_game": "offensive.avgFieldGoalsAttempted",
    "fg3a_per_game": "offensive.avgThreePointFieldGoalsAttempted",
    "fta_per_game": "offensive.avgFreeThrowsAttempted",
    "fg_pct": "offensive.fieldGoalPct / 100",
    "fg3_pct": "offensive.threePointFieldGoalPct / 100",
    "fg2_pct": "offensive.twoPointFieldGoalPct / 100",
    "ft_pct": "offensive.freeThrowPct / 100",
    "oreb_per_game": "offensive.avgOffensiveRebounds",
    "dreb_per_game": "defensive.avgDefensiveRebounds",
    "ast_per_game": "offensive.avgAssists",
    "tov_per_game": "offensive.avgTurnovers",
    "stl_per_game": "defensive.avgSteals",
    "blk_per_game": "defensive.avgBlocks",
    "fouls_per_game": "general.avgFouls",
    "possessions_per_game": "DERIVED: FGA - OREB + TOV + 0.44*FTA (own, per game)",
    "pace": "DERIVED: possessions_per_game * REG_MIN / (team_minutes_per_game / 5)  (REG_MIN 48 NBA, 40 CBB; team minutes from team totals, or the sum of player minutes when ESPN reports 0)",
    "three_pa_rate": "DERIVED: 3PA / FGA",
    "ft_rate": "DERIVED: FTA / FGA",
    "tov_rate": "DERIVED: TOV / possessions",
    "off_rating": "DERIVED: 100 * points / possessions",
    "def_rating": "DERIVED: 100 * points_allowed / possessions  (assumes opponent possessions = own possessions)",
    "oreb_rate": "NBA: OREB / (OREB + opponent DREB) summed over this season's ESPN box scores (engine cache); CBB: null (no opponent box totals fetched)",
}


def _g(d, cat, k):
    return ((d or {}).get(cat) or {}).get(k)


def football_tendencies_espn(team, rec, college):
    if not team:
        return None
    g = _g(team, "passing", "teamGamesPlayed") or _g(team, "rushing", "teamGamesPlayed")
    ra, pa, sk = _g(team, "rushing", "rushingAttempts"), _g(team, "passing", "passingAttempts"), _g(team, "passing", "sacks")
    if None not in (ra, pa, sk):
        run_rate = div(ra, ra + pa) if college else div(ra, ra + pa + sk)
    else:
        run_rate = None
    punts, fga, fda = _g(team, "punting", "punts"), _g(team, "kicking", "fieldGoalAttempts"), _g(team, "miscellaneous", "fourthDownAttempts")
    dist = ["1_19", "20_29", "30_39", "40_49", "50"]
    pct = lambda v: r(v / 100.0, 4) if v is not None else None
    return {
        "games": g,
        "plays_per_game": div(_g(team, "rushing", "totalOffensivePlays"), g, 2),
        "rush_attempts_per_game": div(ra, g, 2), "pass_attempts_per_game": div(pa, g, 2),
        "run_rate": run_rate, "pass_rate": r(1 - run_rate, 3) if run_rate is not None else None,
        "yards_per_rush": r(_g(team, "rushing", "yardsPerRushAttempt"), 2),
        "yards_per_pass_attempt": r(_g(team, "passing", "yardsPerPassAttempt"), 2),
        "completion_pct": pct(_g(team, "passing", "completionPct")),
        "sack_rate": div(sk, (pa or 0) + (sk or 0), 4) if pa is not None and sk is not None else None,
        "interceptions_per_game": div(_g(team, "passing", "interceptions"), g, 2),
        "fumbles_lost_per_game": div(_g(team, "miscellaneous", "fumblesLost"), g, 2),
        "turnovers_per_game": div(_g(team, "miscellaneous", "totalGiveaways"), g, 2),
        "takeaways_per_game": div(_g(team, "miscellaneous", "totalTakeaways"), g, 2),
        "penalties_per_game": div(_g(team, "miscellaneous", "totalPenalties"), g, 2),
        "penalty_yards_per_game": div(_g(team, "miscellaneous", "totalPenaltyYards"), g, 1),
        "third_down_conv_pct": pct(_g(team, "miscellaneous", "thirdDownConvPct")),
        "fourth_down_attempts_per_game": div(fda, g, 2),
        "fourth_down_conv_pct": pct(_g(team, "miscellaneous", "fourthDownConvPct")),
        "fourth_down_go_rate": div(fda, (fda or 0) + (punts or 0) + (fga or 0), 3) if None not in (fda, punts, fga) else None,
        "two_point_conversions_made": _g(team, "scoring", "totalTwoPointConvs"),
        "punts_per_game": div(punts, g, 2), "gross_punt_avg": r(_g(team, "punting", "grossAvgPuntYards"), 1),
        "fg_attempts_per_game": div(fga, g, 2), "fg_pct": pct(_g(team, "kicking", "fieldGoalPct")),
        "fg_attempts_by_distance": {d: _g(team, "kicking", "fieldGoalAttempts" + d) for d in dist},
        "fg_made_by_distance": {d: _g(team, "kicking", "fieldGoalsMade" + d) for d in dist},
        "xp_pct": pct(_g(team, "kicking", "extraPointPct")),
        "time_of_possession_sec_per_game": div(_g(team, "miscellaneous", "possessionTimeSeconds"), g, 0),
        "points_per_game": r((rec or {}).get("avgPointsFor"), 2),
        "points_allowed_per_game": r((rec or {}).get("avgPointsAgainst"), 2),
    }


def basketball_tendencies(team, rec, league, players=None):
    if not team:
        return None
    o, d, gen = team.get("offensive") or {}, team.get("defensive") or {}, team.get("general") or {}
    g = gen.get("gamesPlayed")
    fga, fg3a, fta = o.get("avgFieldGoalsAttempted"), o.get("avgThreePointFieldGoalsAttempted"), o.get("avgFreeThrowsAttempted")
    orb, tov, pts = o.get("avgOffensiveRebounds"), o.get("avgTurnovers"), o.get("avgPoints")
    poss = (fga - orb + tov + 0.44 * fta) if None not in (fga, orb, tov, fta) else None
    reg = 48.0 if league == "nba" else 40.0
    tmin_pg = div(gen.get("minutes"), g, 4)
    if not tmin_pg and players and g:   # ESPN NBA team totals report 0 minutes: use the sum of player minutes
        tot = sum(((p.get("general") or {}).get("minutes") or 0) for p in players.values())
        tmin_pg = div(tot, g, 4) if tot else None
    pace = r(poss * reg / (tmin_pg / 5.0), 2) if poss and tmin_pg else None
    pa = (rec or {}).get("avgPointsAgainst")
    pct = lambda v: r(v / 100.0, 4) if v is not None else None
    return {
        "games": g, "points_per_game": r(pts, 2), "points_allowed_per_game": r(pa, 2),
        "fga_per_game": r(fga, 2), "fg3a_per_game": r(fg3a, 2), "fta_per_game": r(fta, 2),
        "fg_pct": pct(o.get("fieldGoalPct")), "fg3_pct": pct(o.get("threePointFieldGoalPct")),
        "fg2_pct": pct(o.get("twoPointFieldGoalPct")), "ft_pct": pct(o.get("freeThrowPct")),
        "oreb_per_game": r(orb, 2), "dreb_per_game": r(d.get("avgDefensiveRebounds"), 2),
        "ast_per_game": r(o.get("avgAssists"), 2), "tov_per_game": r(tov, 2),
        "stl_per_game": r(d.get("avgSteals"), 2), "blk_per_game": r(d.get("avgBlocks"), 2),
        "fouls_per_game": r(gen.get("avgFouls"), 2),
        "possessions_per_game": r(poss, 2), "pace": pace,
        "three_pa_rate": div(fg3a, fga, 4), "ft_rate": div(fta, fga, 4), "tov_rate": div(tov, poss, 4),
        "off_rating": r(100 * pts / poss, 2) if poss and pts is not None else None,
        "def_rating": r(100 * pa / poss, 2) if poss and pa is not None else None,
        "oreb_rate": None,
        "_poss_parts": {"fga": fga, "fta": fta, "tov": tov, "team_min_pg": tmin_pg},
    }


def basketball_usage(players, tparts, league):
    """Per-player per-game usage from ESPN per-team player stats. usage_pct formula (Basketball-Reference):
    100 * (FGA + 0.44*FTA + TOV) * (TmMIN/5) / (MIN * (TmFGA + 0.44*TmFTA + TmTOV)), all per game."""
    out = {}
    tp = tparts or {}
    for pid, p in (players or {}).items():
        gen, o, d = p.get("general") or {}, p.get("offensive") or {}, p.get("defensive") or {}
        mpg, fga, fta, tov = gen.get("avgMinutes"), o.get("avgFieldGoalsAttempted"), o.get("avgFreeThrowsAttempted"), o.get("avgTurnovers")
        usg = None
        if None not in (mpg, fga, fta, tov, tp.get("fga"), tp.get("fta"), tp.get("tov"), tp.get("team_min_pg")) and mpg > 0:
            den = mpg * (tp["fga"] + 0.44 * tp["fta"] + tp["tov"])
            usg = r(100 * (fga + 0.44 * fta + tov) * (tp["team_min_pg"] / 5) / den, 1) if den else None
        out[pid] = {
            "gp": gen.get("gamesPlayed"), "gs": gen.get("gamesStarted"), "mpg": r(mpg, 1),
            "ppg": r(o.get("avgPoints"), 1), "fga": r(fga, 2), "fg3a": r(o.get("avgThreePointFieldGoalsAttempted"), 2),
            "fta": r(fta, 2), "fg_pct": r((o.get("fieldGoalPct") or 0) / 100, 3) if o.get("fieldGoalPct") is not None else None,
            "fg3_pct": r((o.get("threePointFieldGoalPct") or 0) / 100, 3) if o.get("threePointFieldGoalPct") is not None else None,
            "ft_pct": r((o.get("freeThrowPct") or 0) / 100, 3) if o.get("freeThrowPct") is not None else None,
            "rpg": r(gen.get("avgRebounds"), 1), "orpg": r(o.get("avgOffensiveRebounds"), 1), "drpg": r(d.get("avgDefensiveRebounds"), 1),
            "apg": r(o.get("avgAssists"), 1), "tov": r(tov, 2), "spg": r(d.get("avgSteals"), 1), "bpg": r(d.get("avgBlocks"), 1),
            "fouls": r(gen.get("avgFouls"), 2), "usage_pct": usg,
        }
    return out


def football_usage_espn(players, team_games, college):
    """Season totals from ESPN per-team player stats. Per-game = total / team games (team-games basis)."""
    out = {}
    for pid, p in (players or {}).items():
        pa, ru, re_ = p.get("passing") or {}, p.get("rushing") or {}, p.get("receiving") or {}
        ki, pu = p.get("kicking") or {}, p.get("punting") or {}
        tg = re_.get("receivingTargets")
        if college and (tg in (None, 0)) and (re_.get("receptions") or 0) > 0:
            tg = None   # ESPN reports 0 targets for college receivers (not tracked)
        row = {
            "gp": (p.get("general") or {}).get("gamesPlayed"),
            "pass_att": pa.get("passingAttempts"), "pass_cmp": pa.get("completions"), "pass_yds": pa.get("passingYards"),
            "pass_td": pa.get("passingTouchdowns"), "int": pa.get("interceptions"), "sacked": pa.get("sacks"),
            "carries": ru.get("rushingAttempts"), "rush_yds": ru.get("rushingYards"), "rush_td": ru.get("rushingTouchdowns"),
            "targets": tg, "receptions": re_.get("receptions"), "rec_yds": re_.get("receivingYards"), "rec_td": re_.get("receivingTouchdowns"),
            "fga": ki.get("fieldGoalAttempts"), "fgm": ki.get("fieldGoalsMade"), "punts": pu.get("punts"),
        }
        row = {k: v for k, v in row.items() if v is not None}
        if len(row) <= 1:
            continue
        for k in ("pass_att", "carries", "targets", "receptions"):
            if row.get(k) is not None and team_games:
                row[k + "_pg"] = r(row[k] / team_games, 2)
        out[pid] = row
    return out
