"""
Fantasy EuroLeague – published scoring rules applied to public EuroLeague stats.
Uses only public EuroLeague statistics and the game's published scoring rules.

Rules (public rules page of the game):
  5 starters (1-3 G, 1-3 F, 1-2 C) + bench 1 G, 1 F, 1 C at 50% + coach; captain x2 (negatives doubled too)
  player points: pts +1, reb +2, ast +2, stl +3, blk +3, foul drawn +1, turnover -2, missed shot -1, foul -1,
                 double-double +10, triple-double +20
  coach: win -> +5 + margin, loss -> -(5 + margin)
"""
import itertools
import json
import math
import unicodedata
from pathlib import Path

HERE = Path(__file__).parent
POS_HE = {"G": "גארד", "F": "פורוורד", "C": "סנטר", "?": "?"}
TEAM_HE = {
    "IST": "אנדולו אפס", "BAS": "באסקוניה", "RED": "הכוכב האדום", "DUB": "דובאי", "MIL": "מילאנו",
    "BAR": "ברצלונה", "MUN": "באיירן מינכן", "ULK": "פנרבחצ'ה", "HTA": "הפועל ת\"א", "ASV": "וילרבאן",
    "TEL": "מכבי ת\"א", "OLY": "אולימפיאקוס", "PAN": "פנאתינייקוס", "PRS": "פריז", "PAR": "פרטיזן",
    "MAD": "ריאל מדריד", "PAM": "ולנסיה", "VIR": "וירטוס בולוניה", "ZAL": "ז'לגיריס", "BES": "בשיקטאש",
}


def fantasy_from_box(st):
    """Sport5 points for one game from a EuroLeague box-score 'stats' object."""
    g = lambda k: float(st.get(k) or 0)
    pts, reb, ast, stl, blk = g("points"), g("totalRebounds"), g("assistances"), g("steals"), g("blocksFavour")
    miss = (g("fieldGoalsAttempted2") - g("fieldGoalsMade2")) + (g("fieldGoalsAttempted3") - g("fieldGoalsMade3")) \
        + (g("freeThrowsAttempted") - g("freeThrowsMade"))
    tens = sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10)
    bonus = 20 if tens >= 3 else 10 if tens == 2 else 0
    return pts + 2 * reb + 2 * ast + 3 * stl + 3 * blk + g("foulsReceived") - 2 * g("turnovers") - miss - g("foulsCommited") + bonus


def fantasy_per_game(o):
    """Expected Sport5 points per game from EuroLeague season per-game averages (double-double bonus estimated)."""
    g = lambda k: float(o.get(k) or 0)
    pts, reb, ast = g("pointsScored"), g("totalRebounds"), g("assists")
    miss = (g("twoPointersAttempted") - g("twoPointersMade")) + (g("threePointersAttempted") - g("threePointersMade")) \
        + (g("freeThrowsAttempted") - g("freeThrowsMade"))
    base = pts + 2 * reb + 2 * ast + 3 * g("steals") + 3 * g("blocks") + g("foulsDrawn") - 2 * g("turnovers") - miss - g("foulsCommited")
    second = sorted([pts, reb, ast])[1]
    p_dd = max(0.0, min(0.9, (second - 6.5) / 5.0))
    return base + 10 * p_dd


def norm(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    if "," in s:
        last, first = [x.strip() for x in s.split(",", 1)]
        s = f"{first} {last}"
    return " ".join("".join(ch if ch.isalnum() or ch == " " else " " for ch in s).split())


def load_my_team():
    p = HERE / "my_team.json"
    if not p.exists():
        return None
    try:
        t = json.loads(p.read_text(encoding="utf-8"))
        return t if t.get("players") else None
    except Exception:
        return None


def coach_projection(margin, sd=11.5):
    """Expected Sport5 coach points given the expected margin: E[X] + 5*(2P(win)-1)."""
    pwin = 0.5 * (1 + math.erf(margin / (sd * math.sqrt(2))))
    return margin + 5 * (2 * pwin - 1)


def build_pool(model, raw_players, positions, display_name):
    """Projected Sport5 points for every EuroLeague player in the next round, plus coach projections by team."""
    opp, lg, team = model["opp"], model["lg"], model["team"]
    vs = {}
    for m in model["match"]:
        margin = m["eh"] - m["ea"]
        vs[m["h"]] = {"o": m["a"], "home": True, "margin": margin, "date": m["date"]}
        vs[m["a"]] = {"o": m["h"], "home": False, "margin": -margin, "date": m["date"]}
    team_gp = {c: t.get("gamesPlayed", 14) for c, t in team.items()}
    pool = []
    for o in raw_players:
        code = o["player"]["code"]
        tc = o["player"]["team"]["code"].split(";")[-1]
        gp = o.get("gamesPlayed") or 0
        fppg = fantasy_per_game(o)
        r = {"code": code, "name": display_name(o["player"]["name"]), "norm": norm(o["player"]["name"]), "team": tc,
             "pos": positions.get(code, "?"), "gp": gp, "min": o.get("minutesPlayed") or 0, "fppg": fppg,
             "proj": 0.0, "vs": vs.get(tc)}
        v = r["vs"]
        if v and r["min"] >= 8 and gp >= 2:
            fac = (opp[v["o"]]["pir"] / lg["pir"]) ** 0.7
            hf = 1.03 if v["home"] else 0.97
            rel = min(1.0, gp / max(team_gp.get(tc, 14), 1) + 0.25)
            r["proj"] = fppg * fac * hf * rel
        pool.append(r)
    coaches = [{"team": c, "proj": coach_projection(v["margin"]), "vs": v} for c, v in vs.items()]
    coaches.sort(key=lambda x: -x["proj"])
    return pool, coaches


def match_my_players(my, pool):
    """User's names (as written in my_team.json) -> pool rows, by normalized name (exact, then by last name)."""
    found, missing = [], []
    for n in my.get("players", []):
        k = norm(n)
        hit = next((r for r in pool if r["norm"] == k), None)
        if not hit:
            last = k.split()[-1] if k else ""
            cands = [r for r in pool if r["norm"].split()[-1:] == [last]]
            hit = cands[0] if len(cands) == 1 else None
        (found if hit else missing).append(hit if hit else n)
    return found, missing


def best_lineup(players, coach_proj=0.0, strict=True):
    """Best starting five from the user's 8 (1-3 G, 1-3 F, 1-2 C), rest on the bench at 50%, captain x2.
    Positions come from EuroLeague box scores and can differ from the game's own; if no five fits, constraints are dropped."""
    best = None
    for five in itertools.combinations(players, 5):
        c = {p: sum(1 for x in five if x["pos"] == p) for p in "GFC"}
        unknown = sum(1 for x in five if x["pos"] not in "GFC")
        if strict and unknown == 0 and not (1 <= c["G"] <= 3 and 1 <= c["F"] <= 3 and 1 <= c["C"] <= 2):
            continue
        bench = [x for x in players if x not in five]
        st = sorted(five, key=lambda x: -x["proj"])
        total = sum(x["proj"] for x in st) + st[0]["proj"] + 0.5 * sum(x["proj"] for x in bench) + coach_proj
        if best is None or total > best["total"]:
            best = {"starters": st, "bench": bench, "captain": st[0], "vice": st[1], "total": total}
    if best is None and strict:
        return best_lineup(players, coach_proj, strict=False)
    return best
