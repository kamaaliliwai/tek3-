#!/usr/bin/env python3
"""TEK CASINO library book "athena_huo Model", NBA part.

Method from the @athena_huo NBA reel (Dec 2026, https://www.instagram.com/reel/DhdyxcoRVST/), with the recency weighting
from her NFL reel (https://www.instagram.com/reel/DhgI49YRiYh/): every game gets two models that check each other:
  - classification: who wins, with a probability  -> logistic regression
  - regression: the score / margin               -> linear regression (margin) + recency points (total)
Both are fitted ONLY on games played before the game they predict (walk-forward). Features = recency-weighted team
points scored / allowed from every game of the season (none dropped). The reel gives no decay rate, no feature list and no
agreement thresholds: they are UNTUNED, labeled constants below.

Data (free, public): ESPN NBA scoreboard JSON, one request per ET date
  https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=YYYYMMDD
Writes ONLY <out>/nba.json. No odds are used or invented (ESPN's scoreboard keeps no odds for past games, so there is no
market benchmark in the backtest; the benchmark is a walk-forward home-win base rate).
"""
import argparse, json, math, os, sys, time, datetime as dt
import requests

HALF_LIFE_GAMES = 10       # UNTUNED (not given by source): a game 10 team-games back counts half as much as the latest
MIN_TRAIN = 100            # labeled: a game is predicted only once 100 earlier games (both teams fitted) exist to fit on
STRONG_P, STRONG_M = 0.65, 5.0   # labeled, untuned: STRONG PICK = same side, win % >= 65% (or <= 35%) and |margin| >= 5 pts
TOSS_P, TOSS_M = 0.05, 2.0       # labeled, untuned: TOSS-UP = win % within 5 pts of 50% and |margin| <= 2 pts
SB = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={d}"
UA = {"User-Agent": "Mozilla/5.0 (tek-casino-recency)"}


def fetch_day(d):
    for i in range(3):
        try:
            r = requests.get(SB.format(d=d.strftime("%Y%m%d")), headers=UA, timeout=30)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            err = e
            time.sleep(2 * (i + 1))
    print("scoreboard failed", d, err, file=sys.stderr)
    return None


def sigmoid(z):
    return 1 / (1 + math.exp(-max(-30, min(30, z))))


def logit_fit(X, y, iters=50):
    """Logistic regression by Newton steps (tiny ridge 1e-6 for stability)."""
    k = len(X[0]); b = [0.0] * k
    for _ in range(iters):
        g = [0.0] * k; H = [[1e-6 if i == j else 0.0 for j in range(k)] for i in range(k)]
        for xi, yi in zip(X, y):
            p = sigmoid(sum(a * c for a, c in zip(b, xi))); w = p * (1 - p)
            for i in range(k):
                g[i] += (yi - p) * xi[i]
                for j in range(k):
                    H[i][j] += w * xi[i] * xi[j]
        step = solve(H, g); b = [a + s for a, s in zip(b, step)]
        if max(abs(s) for s in step) < 1e-8:
            break
    return b


def ols_fit(X, y):
    k = len(X[0])
    A = [[sum(x[i] * x[j] for x in X) + (1e-6 if i == j else 0) for j in range(k)] for i in range(k)]
    v = [sum(x[i] * t for x, t in zip(X, y)) for i in range(k)]
    return solve(A, v)


def solve(A, v):
    n = len(v); M = [row[:] + [v[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c])); M[c], M[p] = M[p], M[c]
        if abs(M[c][c]) < 1e-12:
            return [0.0] * n
        for r in range(n):
            if r != c:
                f = M[r][c] / M[c][c]
                M[r] = [a - f * b for a, b in zip(M[r], M[c])]
    return [M[i][n] / M[i][i] for i in range(n)]


def r(x, n=3):
    return None if x is None else round(x, n)


def build(out_dir, days_ahead=7):
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    et_today = (now - dt.timedelta(hours=5)).date()
    first = fetch_day(et_today)
    season = ((first or {}).get("leagues") or [{}])[0].get("season") or {}
    start = dt.date.fromisoformat(season["startDate"][:10]) if season.get("startDate") else dt.date(et_today.year if et_today.month >= 8 else et_today.year - 1, 10, 1)
    games, ndays, nfail = {}, 0, 0
    d = start
    while d <= et_today + dt.timedelta(days=days_ahead):
        j = first if d == et_today and first else fetch_day(d)
        ndays += 1
        if j is None:
            nfail += 1
        for e in (j or {}).get("events", []):
            st = (e.get("season") or {}).get("type")
            if st == 1:
                continue  # preseason left out
            c = e["competitions"][0]; tm = {t["homeAway"]: t for t in c["competitors"]}
            games[e["id"]] = {"id": e["id"], "date_utc": e.get("date"), "state": c["status"]["type"].get("state"), "completed": c["status"]["type"].get("completed"),
                              "home": tm["home"]["team"]["abbreviation"], "away": tm["away"]["team"]["abbreviation"],
                              "hs": float(tm["home"].get("score") or 0), "as": float(tm["away"].get("score") or 0), "neutral": bool(c.get("neutralSite"))}
        d += dt.timedelta(days=1)
    G = sorted(games.values(), key=lambda g: g["date_utc"] or "")
    done = [g for g in G if g["completed"] and g["state"] == "post" and (g["hs"] or g["as"])]
    todo = [g for g in G if g["state"] == "pre"]
    logs = {}
    for g in done:
        logs.setdefault(g["home"], []).append((g["date_utc"], g["hs"], g["as"]))
        logs.setdefault(g["away"], []).append((g["date_utc"], g["as"], g["hs"]))

    def fit(team, before):
        L = [x for x in logs.get(team, []) if x[0] < before][::-1]
        if not L:
            return None
        w = [0.5 ** (i / HALF_LIFE_GAMES) for i in range(len(L))]; sw = sum(w)
        return {"games": len(L), "pts_for": sum(a * x[1] for a, x in zip(w, L)) / sw, "pts_against": sum(a * x[2] for a, x in zip(w, L)) / sw}

    def feats(g):
        H, A = fit(g["home"], g["date_utc"]), fit(g["away"], g["date_utc"])
        if not H or not A:
            return None
        net = (H["pts_for"] - H["pts_against"]) - (A["pts_for"] - A["pts_against"])
        hp, ap = 0.5 * (H["pts_for"] + A["pts_against"]), 0.5 * (A["pts_for"] + H["pts_against"])
        return {"H": H, "A": A, "x": [0.0 if g["neutral"] else 1.0, net], "net": net, "total": hp + ap, "hp": hp, "ap": ap}

    def label(p, m):
        same = (p > 0.5) == (m > 0) if abs(p - 0.5) > 1e-9 and m != 0 else True
        if abs(p - 0.5) <= TOSS_P and abs(m) <= TOSS_M:
            return "TOSS-UP"
        if same and (p >= STRONG_P or p <= 1 - STRONG_P) and abs(m) >= STRONG_M:
            return "STRONG PICK"
        return "MATCH" if same else "SPLIT"

    def predict(f, bc, br):
        p = sigmoid(sum(a * c for a, c in zip(bc, f["x"])))
        m = sum(a * c for a, c in zip(br, f["x"]))
        return p, m

    # walk-forward: each game predicted from models fitted only on earlier games
    rows, bt, cache = [], [], {}
    for g in done:
        f = feats(g)
        if not f:
            continue
        y, mgn = (1.0 if g["hs"] > g["as"] else 0.0), g["hs"] - g["as"]
        prior = [x for x in rows if x["t"] < g["date_utc"]]
        if len(prior) >= MIN_TRAIN:
            if cache.get("n") != len(prior):  # refit only when the set of earlier games changed (same-day games share it)
                X = [x["x"] for x in prior]
                cache.update(n=len(prior), bc=logit_fit(X, [x["y"] for x in prior]), br=ols_fit(X, [x["m"] for x in prior]))
            bc, br = cache["bc"], cache["br"]
            p, m = predict(f, bc, br); base = sum(x["y"] for x in prior) / len(prior)
            bt.append({"p": min(max(p, 1e-6), 1 - 1e-6), "m": m, "y": y, "mg": mgn, "base": base, "lab": label(p, m), "sc_err": abs(0.5 * (f["total"] + m) - g["hs"]) + abs(0.5 * (f["total"] - m) - g["as"])})
        rows.append({"t": g["date_utc"], "x": f["x"], "y": y, "m": mgn})

    def ll(p, y):
        return -(y * math.log(p) + (1 - y) * math.log(1 - p))
    backtest = None
    if bt:
        by = {}
        for b in bt:
            s = by.setdefault(b["lab"], {"games": 0, "right": 0}); s["games"] += 1; s["right"] += int((b["p"] > 0.5) == (b["y"] == 1))
        backtest = {
            "how": f"Walk-forward, out-of-sample only: each 2026-27 game is predicted by models fitted only on games played before it (starts once {MIN_TRAIN} earlier games exist). Half-life and agreement thresholds were NOT tuned on these games (fixed before testing).",
            "games": len(bt),
            "classification": {"log_loss": r(sum(ll(b["p"], b["y"]) for b in bt) / len(bt), 4), "accuracy_pct": r(100 * sum((b["p"] > 0.5) == (b["y"] == 1) for b in bt) / len(bt), 1)},
            "regression": {"margin_mae_pts": r(sum(abs(b["m"] - b["mg"]) for b in bt) / len(bt), 2), "side_accuracy_pct": r(100 * sum((b["m"] > 0) == (b["y"] == 1) for b in bt) / len(bt), 1), "score_mae_pts_per_team": r(sum(b["sc_err"] for b in bt) / (2 * len(bt)), 2)},
            "base_rate_benchmark": {"log_loss": r(sum(ll(min(max(b["base"], 1e-6), 1 - 1e-6), b["y"]) for b in bt) / len(bt), 4), "what": "home-win rate of all earlier games (walk-forward); no market benchmark: ESPN keeps no odds for past games"},
            "by_label": {k: {"games": v["games"], "accuracy_pct": r(100 * v["right"] / v["games"], 1)} for k, v in sorted(by.items())},
        }
    # live models: fitted on every completed game
    up = []
    coef = None
    if len(rows) >= MIN_TRAIN:
        X = [x["x"] for x in rows]
        bc, br = logit_fit(X, [x["y"] for x in rows]), ols_fit(X, [x["m"] for x in rows])
        coef = {"classification": {"home": r(bc[0], 4), "net_diff": r(bc[1], 4)}, "regression": {"home": r(br[0], 3), "net_diff": r(br[1], 4)}, "fitted_on_games": len(rows)}
        for g in todo:
            f = feats(g)
            if not f:
                continue
            p, m = predict(f, bc, br)
            up.append({"espn_id": g["id"], "tip_utc": g["date_utc"], "home": g["home"], "away": g["away"], "neutral": g["neutral"],
                       "home_win_prob": r(p, 4), "margin": r(m, 2), "home_pts": r(0.5 * (f["total"] + m), 1), "away_pts": r(0.5 * (f["total"] - m), 1),
                       "agreement": label(p, m), "home_games_used": f["H"]["games"], "away_games_used": f["A"]["games"]})
    teams = {t: {k: (r(v, 2) if isinstance(v, float) else v) for k, v in fit(t, "9999").items()} for t in sorted(logs)}
    out = {
        "schema_version": 1, "sport": "nba", "season": season.get("displayName"),
        "model": "athena_huo Model (NBA)", "credit": "Method from @athena_huo reels, Dec 2026; parameters untuned",
        "reel_urls": ["https://www.instagram.com/reel/DhdyxcoRVST/", "https://www.instagram.com/reel/DhgI49YRiYh/"],
        "status": "SIM (UNPROVEN)", "generated_utc": now.isoformat().replace("+00:00", "Z"),
        "sources": [{"name": f"ESPN NBA scoreboard JSON, one request per ET date ({ndays} dates, {nfail} failed this run)", "url": SB.format(d="YYYYMMDD"), "updated_utc": now.isoformat().replace("+00:00", "Z")}],
        "params": {
            "half_life_games": HALF_LIFE_GAMES, "half_life_label": "untuned (not given by source)",
            "weight_rule": "weight = 0.5 ^ (games_ago / half_life); every game of the season kept",
            "features": "net = (home recency pts for - pts against) - (away recency pts for - pts against); home = 1 unless neutral site (no separate intercept: at a neutral site both models start from even)",
            "classification": "logistic regression P(home win) on [home, net], fitted on earlier games only",
            "regression": "linear regression home margin on [home, net]; total = home recency pts (avg of its pts for and the opponent's pts against) + the same for the away team; score = (total +/- margin) / 2",
            "agreement_rule": f"STRONG PICK: both pick the same team, win % >= {int(STRONG_P*100)}% (or <= {100-int(STRONG_P*100)}%) and |margin| >= {STRONG_M:g}; TOSS-UP: win % within {int(TOSS_P*100)} pts of 50% and |margin| <= {TOSS_M:g}; MATCH: same team otherwise; SPLIT: they pick different teams. Thresholds untuned (not given by source).",
            "min_train_games": MIN_TRAIN,
        },
        "coefficients": coef, "teams": teams, "upcoming": up, "backtest": backtest, "completed_games": len(done),
    }
    os.makedirs(out_dir, exist_ok=True)
    json.dump(out, open(os.path.join(out_dir, "nba.json"), "w"), indent=1)
    print(f"recency nba: {len(done)} completed, {len(up)} upcoming, backtest {backtest and {k: backtest[k] for k in ('games', 'classification', 'regression', 'base_rate_benchmark')}}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="recency"); a = ap.parse_args()
    build(a.out)
