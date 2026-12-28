#!/usr/bin/env python3
"""TEK CASINO library book "athena_huo Model", NFL part (team recency model + player model).

Method from the @athena_huo Instagram reel (Dec 2026, https://www.instagram.com/reel/DhgI49YRiYh/):
every game of the season is kept, newer games weigh more, older games less (never dropped), for scoring,
defense, passing and running. Outputs: win %, projected score; the player reel (https://www.instagram.com/reel/DhdlPb9RXUR/) adds player
opportunity -> per-opportunity -> 20,000-run sim projections.
The reel gives no decay rate and no other features, so the only parameter (half-life) is UNTUNED (see HALF_LIFE_GAMES).

Data (free, public; nflverse, CC-BY 4.0):
  - schedules + final scores:  https://github.com/nflverse/nfldata/raw/master/data/games.csv
  - team box stats per game:   nflverse-data release stats_team / stats_team_week_<season>.csv
  - player box stats per game: nflverse-data release stats_player / stats_player_week_<season>.csv
Writes ONLY <out>/nfl.json. No odds are invented: games.csv moneylines are used only as the backtest benchmark.
"""
import argparse, csv, io, json, math, os, sys, datetime as dt
import requests
import numpy as np

_t = dt.date.today()
SEASON_DEFAULT = _t.year if _t.month >= 3 else _t.year - 1  # NFL season label = the year it starts (Sep); Jan-Feb belong to the previous one
HALF_LIFE_GAMES = 4  # UNTUNED (not given by source): a game 4 team-games back counts half as much as the latest one
MIN_SIGMA_N = 32     # walk-forward win-% spread needs at least this many earlier residuals (labeled constant)
N_SIMS = 20000       # from the player reel: "simulates the game 20,000 times"; projection = the average
SIM_SEED = 20261228  # fixed seed so a rerun on the same data gives the same numbers
TOP_REC, TOP_RB = 3, 2  # labeled, untuned: players shown per team = 3 WR/TE by projected targets + 2 RB by projected carries
GAMES_URL = "https://github.com/nflverse/nfldata/raw/master/data/games.csv"
GAMES_API = "https://api.github.com/repos/nflverse/nfldata/commits?path=data/games.csv&per_page=1"
REL_API = "https://api.github.com/repos/nflverse/nflverse-data/releases/tags/{tag}"
DL = "https://github.com/nflverse/nflverse-data/releases/download/{tag}/{name}"
UA = {"User-Agent": "tek-casino-recency/1.0"}


def get(url, **kw):
    h = dict(UA)
    tok = os.environ.get("GITHUB_TOKEN")
    if tok and "api.github.com" in url:
        h["Authorization"] = "Bearer " + tok
    r = requests.get(url, headers=h, timeout=60, **kw)
    r.raise_for_status()
    return r


def asset_time(tag, name):
    try:
        for a in get(REL_API.format(tag=tag)).json().get("assets", []):
            if a.get("name") == name:
                return a.get("updated_at")
    except Exception as e:
        print("asset time failed", tag, name, e, file=sys.stderr)
    return None


def games_time():
    try:
        j = get(GAMES_API).json()
        return j[0]["commit"]["committer"]["date"] if j else None
    except Exception as e:
        print("games.csv commit time failed", e, file=sys.stderr)
        return None


def rows(url):
    return list(csv.DictReader(io.StringIO(get(url).text)))


def num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def amprob(a):
    a = num(a)
    if a is None or abs(a) < 100:
        return None
    return 100 / (a + 100) if a > 0 else -a / (-a + 100)


def r(x, n=3):
    return None if x is None else round(x, n)


def build(season, out_dir):
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    tw_name, pw_name = f"stats_team_week_{season}.csv", f"stats_player_week_{season}.csv"
    games = [g for g in rows(GAMES_URL) if g.get("season") == str(season)]
    team_rows = rows(DL.format(tag="stats_team", name=tw_name))
    try:
        player_rows = rows(DL.format(tag="stats_player", name=pw_name))
    except Exception as e:
        print("player stats unavailable:", e, file=sys.stderr)
        player_rows = []
    sources = [
        {"name": "nflverse nfldata games.csv (schedules + final scores; moneylines used only as the backtest benchmark)", "url": GAMES_URL, "updated_utc": games_time()},
        {"name": "nflverse-data " + tw_name + " (team passing/rushing per game)", "url": DL.format(tag="stats_team", name=tw_name), "updated_utc": asset_time("stats_team", tw_name)},
        {"name": "nflverse-data " + pw_name + " (player rushing per game)", "url": DL.format(tag="stats_player", name=pw_name), "updated_utc": asset_time("stats_player", pw_name) if player_rows else None},
    ]

    # team box stats per game (offense); defense = the opponent's offense in the same game
    box = {}
    for t in team_rows:
        att, sk = num(t.get("attempts")), num(t.get("sacks_suffered"))
        py, sy, car, ry = num(t.get("passing_yards")), num(t.get("sack_yards_lost")), num(t.get("carries")), num(t.get("rushing_yards"))
        box[(t["game_id"], t["team"])] = {
            "dropbacks": None if att is None or sk is None else att + sk,
            "pass_net": None if py is None or sy is None else py + sy,  # sack_yards_lost is stored negative
            "carries": car, "rush": ry}
    # player rushing per game
    pstat = {}
    for p in player_rows:
        c, tg = num(p.get("carries")) or 0.0, num(p.get("targets")) or 0.0
        if not c and not tg:
            continue
        pstat.setdefault((p["game_id"], p["team"]), []).append({"id": p["player_id"], "name": p.get("player_display_name") or p.get("player_name"), "pos": p.get("position"),
            "car": c, "ryd": num(p.get("rushing_yards")) or 0.0, "tgt": tg, "rec": num(p.get("receptions")) or 0.0, "cyd": num(p.get("receiving_yards")) or 0.0})

    def kick(g):
        d, t = g.get("gameday") or "", g.get("gametime") or "00:00"
        return d + "T" + t

    games.sort(key=kick)
    done = [g for g in games if num(g.get("home_score")) is not None and num(g.get("away_score")) is not None]
    todo = [g for g in games if g not in done]

    # per-team game log in kickoff order
    logs = {}
    for g in done:
        hs, as_ = num(g["home_score"]), num(g["away_score"])
        for me, op, pf, pa in ((g["home_team"], g["away_team"], hs, as_), (g["away_team"], g["home_team"], as_, hs)):
            o, d = box.get((g["game_id"], me), {}), box.get((g["game_id"], op), {})
            logs.setdefault(me, []).append({"gid": g["game_id"], "k": kick(g), "pf": pf, "pa": pa,
                "o_pass": o.get("pass_net"), "o_db": o.get("dropbacks"), "o_rush": o.get("rush"), "o_car": o.get("carries"),
                "d_pass": d.get("pass_net"), "d_db": d.get("dropbacks"), "d_rush": d.get("rush"), "d_car": d.get("carries")})

    def fit(team, before):
        """Recency-weighted team profile from every game strictly before kickoff key `before` (all kept, none dropped)."""
        L = [x for x in logs.get(team, []) if x["k"] < before]
        if not L:
            return None
        L = L[::-1]  # newest first
        w = [0.5 ** (i / HALF_LIFE_GAMES) for i in range(len(L))]
        sw = sum(w)
        f = {"games": len(L), "last_game": L[0]["gid"],
             "pts_for": sum(wi * x["pf"] for wi, x in zip(w, L)) / sw,
             "pts_against": sum(wi * x["pa"] for wi, x in zip(w, L)) / sw}
        for key, y, n in (("off_pass_ypp", "o_pass", "o_db"), ("off_rush_ypp", "o_rush", "o_car"), ("def_pass_ypp", "d_pass", "d_db"), ("def_rush_ypp", "d_rush", "d_car")):
            num_ = sum(wi * x[y] for wi, x in zip(w, L) if x[y] is not None and x[n])
            den = sum(wi * x[n] for wi, x in zip(w, L) if x[y] is not None and x[n])
            f[key] = num_ / den if den else None
        return f

    def project(home, away, before):
        H, A = fit(home, before), fit(away, before)
        if not H or not A:
            return None
        hp, ap = 0.5 * (H["pts_for"] + A["pts_against"]), 0.5 * (A["pts_for"] + H["pts_against"])
        return {"home": H, "away": A, "home_pts": hp, "away_pts": ap, "margin": hp - ap}

    # walk-forward: each completed game projected only from games before it; win-% spread (sigma) only from earlier residuals
    resid, bt = [], []
    for g in done:
        p = project(g["home_team"], g["away_team"], kick(g))
        if not p:
            continue
        actual = num(g["home_score"]) - num(g["away_score"])
        sig_prior = math.sqrt(sum(e * e for e in resid) / len(resid)) if len(resid) >= MIN_SIGMA_N else None
        if sig_prior:
            ph = min(max(phi(p["margin"] / sig_prior), 1e-6), 1 - 1e-6)
            mh, ma = amprob(g.get("home_moneyline")), amprob(g.get("away_moneyline"))
            mk = mh / (mh + ma) if mh is not None and ma is not None else None
            y = 1.0 if actual > 0 else 0.0 if actual < 0 else 0.5
            bt.append({"gid": g["game_id"], "week": int(g["week"]), "p": ph, "mkt": mk, "y": y,
                       "pts_err": abs(p["home_pts"] - num(g["home_score"])) + abs(p["away_pts"] - num(g["away_score"]))})
        resid.append(actual - p["margin"])
    sigma = math.sqrt(sum(e * e for e in resid) / len(resid)) if resid else None

    def ll(p, y):
        return -(y * math.log(p) + (1 - y) * math.log(1 - p))

    def summary(sub, key):
        sub = [b for b in sub if b[key] is not None]
        if not sub:
            return None
        dec = [b for b in sub if b["y"] != 0.5]
        return {"games": len(sub), "log_loss": r(sum(ll(min(max(b[key], 1e-6), 1 - 1e-6), b["y"]) for b in sub) / len(sub), 4),
                "accuracy_pct": r(100 * sum(1 for b in dec if (b[key] > 0.5) == (b["y"] == 1)) / len(dec), 1) if dec else None,
                "brier": r(sum((b[key] - b["y"]) ** 2 for b in sub) / len(sub), 4)}

    both = [b for b in bt if b["mkt"] is not None]
    backtest = {
        "how": "Walk-forward, out-of-sample only: every 2026 game is projected from games played before it; the win-% spread (sigma) uses only earlier games' errors and starts once " + str(MIN_SIGMA_N) + " are available. Half-life was NOT tuned on these games (fixed before testing). Ties count as half a win in log loss and are left out of accuracy.",
        "first_week": min((b["week"] for b in bt), default=None), "last_week": max((b["week"] for b in bt), default=None),
        "model": summary(bt, "p"),
        "model_same_games_as_market": summary(both, "p"),
        "market_benchmark": summary(both, "mkt"),
        "market_benchmark_source": "nfldata games.csv home/away moneyline, de-vigged (multiplicative)",
        "score_mae_pts_per_team": r(sum(b["pts_err"] for b in bt) / (2 * len(bt)), 2) if bt else None,
    }

    def players(team, before):
        """Step 1 (count model) + step 2 (per-opportunity model) inputs for one team, recency-weighted over the games each
        player played. Candidates = players with an opportunity in the team's latest game (no injury news is used)."""
        L = [x for x in logs.get(team, []) if x["k"] < before][::-1]
        if not L or not pstat or (L[0]["gid"], team) not in pstat:
            return []
        out = []
        for pl in pstat[(L[0]["gid"], team)]:
            pos = pl["pos"] or ""
            kind = "rec" if pos in ("WR", "TE") and pl["tgt"] > 0 else "rush" if pos in ("RB", "FB") and pl["car"] > 0 else None
            if not kind:
                continue
            sw = so = sa = sb = 0.0; n = 0
            for i, x in enumerate(L):
                for q in pstat.get((x["gid"], team), []):
                    if q["id"] != pl["id"]:
                        continue
                    wi = 0.5 ** (i / HALF_LIFE_GAMES); n += 1; sw += wi
                    if kind == "rec":
                        so += wi * q["tgt"]; sa += wi * q["rec"]; sb += wi * q["cyd"]
                    else:
                        so += wi * q["car"]; sb += wi * q["ryd"]
            if not sw or not so:
                continue
            lam = so / sw
            if kind == "rec":
                cr = sa / so; ypc = sb / sa if sa else 0.0
                out.append({"player": pl["name"], "pos": pos, "kind": "rec", "games": n, "opp_mean": lam, "catch_rate": cr, "yds_per": ypc})
            else:
                out.append({"player": pl["name"], "pos": pos, "kind": "rush", "games": n, "opp_mean": lam, "catch_rate": None, "yds_per": so and sb / so})
        rec = sorted([x for x in out if x["kind"] == "rec"], key=lambda x: -x["opp_mean"])[:TOP_REC]
        rb = sorted([x for x in out if x["kind"] == "rush"], key=lambda x: -x["opp_mean"])[:TOP_RB]
        return rec + rb

    def hist(team, before, key):
        L = [x for x in logs.get(team, []) if x["k"] < before][::-1]
        w = np.array([0.5 ** (i / HALF_LIFE_GAMES) for i in range(len(L))]); return np.array([x[key] for x in L]), w / w.sum()

    def simulate(home, away, before, rng):
        """Step 3: the game 20,000 times. Each team's points per run = one real 2026 score drawn with recency weights, half the
        time from its own points scored and half the time from the opponent's points allowed (so the mean = the projected
        points). Opportunities ~ Poisson(recency mean) (count model); catches ~ Binomial(targets, catch rate); yards =
        catches x yards per catch, or carries x yards per carry. Projection = the average over the runs."""
        def pts(me, op):
            a, wa = hist(me, before, "pf"); b, wb = hist(op, before, "pa")
            pick = rng.random(N_SIMS) < 0.5
            return np.where(pick, rng.choice(a, N_SIMS, p=wa), rng.choice(b, N_SIMS, p=wb))
        hs, as_ = pts(home, away), pts(away, home)
        win = float(np.mean(hs > as_) + 0.5 * np.mean(hs == as_))
        pairs, cnt = np.unique(np.stack([as_, hs], 1), axis=0, return_counts=True)
        k = int(np.argmax(cnt)); mode = {"away": int(pairs[k][0]), "home": int(pairs[k][1]), "pct": round(100 * cnt[k] / N_SIMS, 2)}
        pls = {}
        for side, t in (("home", home), ("away", away)):
            pls[side] = []
            for pl in players(t, before):
                n = rng.poisson(pl["opp_mean"], N_SIMS)
                if pl["kind"] == "rec":
                    c = rng.binomial(n, min(1.0, max(0.0, pl["catch_rate"]))); y = c * pl["yds_per"]
                    pls[side].append({"player": pl["player"], "pos": pl["pos"], "games": pl["games"], "targets": r(float(n.mean()), 1), "catches": r(float(c.mean()), 1),
                                      "catch_rate": r(pl["catch_rate"], 3), "yds_per_catch": r(pl["yds_per"], 1), "rec_yds": r(float(y.mean()), 1)})
                else:
                    y = n * pl["yds_per"]
                    pls[side].append({"player": pl["player"], "pos": pl["pos"], "games": pl["games"], "carries": r(float(n.mean()), 1), "yds_per_carry": r(pl["yds_per"], 2), "rush_yds": r(float(y.mean()), 1)})
        return {"sims": N_SIMS, "home_win_prob": r(win, 4), "most_likely_score": mode, "mean_home": r(float(hs.mean()), 1), "mean_away": r(float(as_.mean()), 1), "players": pls}

    upcoming = []
    for g in todo:
        p = project(g["home_team"], g["away_team"], kick(g))
        if not p or not sigma:
            continue
        upcoming.append({
            "nflverse_game_id": g["game_id"], "espn_id": g.get("espn") or None, "week": int(g["week"]), "game_type": g.get("game_type"),
            "gameday": g.get("gameday"), "gametime_et": g.get("gametime") or None, "home": g["home_team"], "away": g["away_team"],
            "neutral": (g.get("location") == "Neutral"),
            "home_pts": r(p["home_pts"], 1), "away_pts": r(p["away_pts"], 1), "margin": r(p["margin"], 2),
            "home_win_prob": r(phi(p["margin"] / sigma), 4),
            "home_games_used": p["home"]["games"], "away_games_used": p["away"]["games"],
            "sim": simulate(g["home_team"], g["away_team"], kick(g), np.random.default_rng(SIM_SEED))})

    teams = {}
    far = "9999"
    for t in sorted(logs):
        f = fit(t, far)
        teams[t] = {k: (r(v, 2) if isinstance(v, float) else v) for k, v in f.items()}

    out = {
        "schema_version": 1, "sport": "nfl", "season": season,
        "model": "athena_huo Model (NFL)",
        "credit": "Method from @athena_huo reels, Dec 2026; parameters untuned",
        "reel_url": "https://www.instagram.com/reel/DhgI49YRiYh/", "reel_urls": ["https://www.instagram.com/reel/DhgI49YRiYh/", "https://www.instagram.com/reel/DhdlPb9RXUR/"],
        "status": "SIM (UNPROVEN)",
        "generated_utc": now.isoformat().replace("+00:00", "Z"),
        "sources": sources, "license": "nflverse data CC-BY 4.0 (credit nflverse)",
        "params": {
            "half_life_games": HALF_LIFE_GAMES,
            "half_life_label": "untuned (not given by source)",
            "weight_rule": "weight = 0.5 ^ (games_ago / half_life); games_ago = 0 for the team's latest game; every 2026 game kept (REG + POST)",
            "score_rule": "projected points = average of the team's recency-weighted points scored and the opponent's recency-weighted points allowed (no home-field term: not in the source)",
            "win_rule": "home win % = Normal CDF(projected margin / sigma); sigma = root-mean-square of the walk-forward margin errors on completed 2026 games (fitted from data, not a constant)",
            "sigma_pts": r(sigma, 2), "sigma_games": len(resid),
            "min_sigma_games": MIN_SIGMA_N,
            "ypp_definitions": "pass yds/play = (passing yards - sack yards) / (attempts + sacks); rush yds/play = rushing yards / carries (includes QB runs); defense = what opponents gained",
            "player_rule": "Player reel (https://www.instagram.com/reel/DhdlPb9RXUR/): step 1 count model = recency-weighted mean targets (WR/TE) or carries (RB) per game he played, drawn as Poisson; step 2 = recency-weighted catch rate and yards per catch / per carry; step 3 = 20,000 game runs, projection = the average. Players: those with a target/carry in the team's latest game, top 3 WR/TE + top 2 RB (untuned). No injury news used. Poisson and the 50/50 score draw are our choices: the reel names a count model and a 20,000-run sim but gives no distribution.",
            "sims": N_SIMS, "sim_seed": SIM_SEED,
        },
        "teams": teams, "upcoming": upcoming, "backtest": backtest,
        "completed_games": len(done),
    }
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "nfl.json"), "w") as fh:
        json.dump(out, fh, indent=1)
    print(f"recency nfl: {len(done)} completed, {len(upcoming)} upcoming, sigma {sigma}, backtest {backtest['model']}, market {backtest['market_benchmark']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", type=int, default=SEASON_DEFAULT)
    ap.add_argument("--out", default="recency")
    a = ap.parse_args()
    build(a.season, a.out)
