#!/usr/bin/env python3
"""
EuroLeague Telegram agent.

Modes:
  python agent.py auto      # what the scheduler runs: decides by itself what to send
  python agent.py preview   # force the preview for the next round
  python agent.py live      # force a live update for today's games
  python agent.py summary   # force the summary of the last finished round
  python agent.py test      # send a test message to Telegram

Env: TELEGRAM_TOKEN, TELEGRAM_CHAT_ID (required to send; without them messages are printed).
     SEASON (default E2026), DRY_RUN=1 to print instead of sending.
"""
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from html import escape as _esc
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

import scoring


def escape(x):
    return _esc(str(x), quote=False)

SEASON = os.environ.get("SEASON", "E2026")
FEED = "https://feeds.incrowdsports.com/provider/euroleague-feeds/"
IL = ZoneInfo("Asia/Jerusalem")
STATE_FILE = Path(os.environ.get("STATE_FILE", Path(__file__).with_name("state.json")))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
FIXTURES = os.environ.get("FIXTURES")  # folder with saved JSON, for offline testing

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
    "Accept": "application/json",
    "Origin": "https://www.euroleaguebasketball.net",
    "Referer": "https://www.euroleaguebasketball.net/",
}

# ---------------------------------------------------------------- data access

_GET_CACHE = {}

def get(path):
    """GET a feed path and return JSON. With FIXTURES set, read a saved file instead. Season stats are cached per run."""
    if "statistics" in path and path in _GET_CACHE:
        return _GET_CACHE[path]
    out = _get(path)
    if "statistics" in path:
        _GET_CACHE[path] = out
    return out


def _get(path):
    if FIXTURES:
        name = path.replace("/", "_").replace("?", "_").replace("&", "_").replace("=", "-")[:150] + ".json"
        p = Path(FIXTURES) / name
        if not p.exists():
            raise FileNotFoundError(f"fixture missing: {p}")
        return json.loads(p.read_text(encoding="utf-8"))
    last = None
    for attempt in range(3):
        try:
            r = requests.get(FEED + path, headers=HEADERS, timeout=30)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # network hiccup: retry
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"feed failed: {path}: {last}")


STAT_Q = f"seasonMode=Single&limit=500&seasonCode={SEASON}&statisticMode=perGame&statisticSortMode=perGame"

def games_all():
    return get(f"v2/competitions/E/seasons/{SEASON}/games?limit=500")["data"]

def players_season():
    return get(f"v3/competitions/E/statistics/players/traditional?sortDirection=descending&{STAT_Q}")["players"]

def teams_season():
    return get(f"v3/competitions/E/statistics/teams/traditional?{STAT_Q}")["teams"]

def opponents_season():
    return get(f"v3/competitions/E/statistics/teams/opponentsTraditional?{STAT_Q}")["teams"]

LIVE_BOX = "https://live.euroleague.net/api/Boxscore"
_LIVE_KEYS = {"Points": "points", "FieldGoalsMade2": "fieldGoalsMade2", "FieldGoalsAttempted2": "fieldGoalsAttempted2",
              "FieldGoalsMade3": "fieldGoalsMade3", "FieldGoalsAttempted3": "fieldGoalsAttempted3",
              "FreeThrowsMade": "freeThrowsMade", "FreeThrowsAttempted": "freeThrowsAttempted",
              "TotalRebounds": "totalRebounds", "Assistances": "assistances", "Steals": "steals",
              "Turnovers": "turnovers", "BlocksFavour": "blocksFavour", "FoulsCommited": "foulsCommited",
              "FoulsReceived": "foulsReceived", "Valuation": "valuation"}


def _secs(m):
    try:
        mm, ss = str(m).split(":")
        return int(mm) * 60 + int(ss)
    except Exception:
        return 0


def live_box(code):
    """In-game box score (the v3 stats feed is only filled after the final buzzer), converted to the v3 shape."""
    r = requests.get(LIVE_BOX, params={"gamecode": code, "seasoncode": SEASON}, headers=HEADERS, timeout=30)
    r.raise_for_status()
    d = r.json()
    out = {}
    for key, t in zip(("local", "road"), (d.get("Stats") or [])[:2]):
        players = []
        for p in t.get("PlayersStats", []):
            st = {v: p.get(k) or 0 for k, v in _LIVE_KEYS.items()}
            st["timePlayed"] = _secs(p.get("Minutes"))
            players.append({"player": {"person": {"code": str(p.get("Player_ID", "")).strip().lstrip("P"), "name": p.get("Player", "")},
                                       "positionName": ""}, "stats": st})
        out[key] = {"players": players}
    return out


def box(code):
    b = get(f"v3/competitions/E/seasons/{SEASON}/games/{code}/stats")
    has = any((b.get(s) or {}).get("players") for s in ("local", "road"))
    if not has and not FIXTURES:
        try:
            return live_box(code)
        except Exception as e:
            print("live box failed:", code, e)
    return b

# ---------------------------------------------------------------- helpers

def name(raw):
    """'CLARK III, JIMMY' -> 'Jimmy Clark III'"""
    def word(x):
        if not x:
            return x
        p = x[:1].upper() + x[1:].lower()
        if p.upper() in ("II", "III", "IV"):
            return p.upper()
        if p.lower() == "jr":
            return "Jr"
        if p.lower().startswith("mc") and len(p) > 2:
            return "Mc" + p[2].upper() + p[3:]
        if len(p) == 2 and p.isalpha() and not any(v in p.lower() for v in "aeiouy"):
            return p.upper()
        if "'" in p:
            a, b = p.split("'", 1)
            return a + "'" + b[:1].upper() + b[1:]
        return p
    def tc(w):
        return " ".join("-".join(word(x) for x in part.split("-")) for part in w.split(" "))
    raw = str(raw)
    if "," in raw:
        last, first = [x.strip() for x in raw.split(",", 1)]
        return f"{tc(first)} {tc(last)}".strip()
    return tc(raw.strip())

def t_il(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(IL)

TEAM_HE = scoring.TEAM_HE

def team_name(side):
    return TEAM_HE.get(side.get("code")) or side.get("editorialName") or side.get("abbreviatedName") or side.get("code")


def pname(person):
    return name(person.get("name", ""))


def my_players_map():
    """EuroLeague code -> display name, and display name -> team code, for the players in my_team.json."""
    my = scoring.load_my_team()
    if not my:
        return {}, {}
    raw = players_season()
    by_norm = {scoring.norm(o["player"]["name"]): o for o in raw}
    codes, teams = {}, {}
    for n in my["players"]:
        k = scoring.norm(n)
        o = by_norm.get(k)
        if not o:
            last = k.split()[-1] if k else ""
            c = [v for kk, v in by_norm.items() if kk.split()[-1:] == [last]]
            o = c[0] if len(c) == 1 else None
        if o:
            dn = name(o["player"]["name"])
            codes[o["player"]["code"]] = dn
            teams[dn] = o["player"]["team"]["code"].split(";")[-1]
        else:  # low-minute players are missing from the season list: look them up in recent box scores
            hit = recent_people().get(k) or next((v for kk, v in recent_people().items() if kk.split()[-1:] == k.split()[-1:]), None)
            if hit:
                codes[hit["code"]] = hit["name"]
                teams[hit["name"]] = hit["team"]
    return codes, teams


_PEOPLE = {}

def recent_people():
    """norm name -> {code, name, team, pos} for everyone in the box scores of the last 3 finished rounds."""
    if "m" in _PEOPLE:
        return _PEOPLE["m"]
    out = {}
    try:
        games = games_all()
        done = sorted({g["round"]["round"] for g in games if g["status"] == "result"})
        for rnd in done[-3:]:
            for g in [g for g in games if g["round"]["round"] == rnd]:
                try:
                    b = box(g["code"])
                except Exception:
                    continue
                for side, tc in ((b.get("local") or {}, g["home"]["code"]), (b.get("road") or {}, g["away"]["code"])):
                    for pl in side.get("players", []):
                        pr = pl["player"]["person"]
                        out[scoring.norm(pr.get("name", ""))] = {"code": pr["code"], "name": name(pr.get("name", "")), "team": tc,
                                                               "pos": POS.get(pl["player"].get("positionName"), "?")}
    except Exception:
        pass
    _PEOPLE["m"] = out
    return out


def phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))

def r1(x):
    return round(x + 0.0, 1)

POS = {"Guard": "G", "Forward": "F", "Center": "C"}
POS_HE = {"G": "גארד", "F": "פורוורד", "C": "סנטר", "?": "?"}

# ---------------------------------------------------------------- state

def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"preview_sent": 0, "summary_sent": 0, "live": {}, "picks": {}}

def save_state(s):
    # keep the file small
    s["live"] = {k: v for k, v in s.get("live", {}).items() if v.get("day", "") >= (datetime.now(IL) - timedelta(days=3)).strftime("%Y-%m-%d")}
    s["picks"] = {k: v for k, v in s.get("picks", {}).items() if int(k) >= max(0, s.get("summary_sent", 0) - 3)}
    STATE_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")

# ---------------------------------------------------------------- telegram

def _to_whatsapp(text):
    """Telegram-style HTML -> WhatsApp formatting (*bold*, _italic_)."""
    import re
    from html import unescape
    t = re.sub(r"</?b>", "*", text)
    t = re.sub(r"</?i>", "_", t)
    t = re.sub(r"<[^>]+>", "", t)
    return unescape(t)


def _chunks(text, size):
    out = []
    while text:
        if len(text) <= size:
            out.append(text); break
        cut = text.rfind("\n", 0, size)
        cut = cut if cut > 0 else size
        out.append(text[:cut]); text = text[cut:].lstrip("\n")
    return out


def send(text):
    """Send to every configured channel: Telegram and/or WhatsApp (CallMeBot). Without any, print."""
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    wa_phone, wa_key = os.environ.get("WHATSAPP_PHONE"), os.environ.get("WHATSAPP_APIKEY")
    if DRY_RUN or not ((token and chat) or (wa_phone and wa_key)):
        print("----- MESSAGE -----\n" + text + "\n-------------------")
        return
    if token and chat:
        for c in _chunks(text, 3900):
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": c, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=30)
            if not r.ok:
                raise RuntimeError(f"telegram error {r.status_code}: {r.text[:300]}")
    if wa_phone and wa_key:
        for c in _chunks(_to_whatsapp(text), 1500):
            r = requests.get("https://api.callmebot.com/whatsapp.php",
                             params={"phone": wa_phone, "apikey": wa_key, "text": c}, timeout=40)
            if not r.ok:
                raise RuntimeError(f"whatsapp error {r.status_code}: {r.text[:300]}")
            time.sleep(3)

# ---------------------------------------------------------------- model

def build_model(games):
    """Season stats + matchup projection for the next round."""
    P, T, O = players_season(), teams_season(), opponents_season()
    team = {t["team"]["code"]: t for t in T}
    opp = {t["team"]["code"]: t for t in O}
    K = {"pts": "pointsScored", "reb": "totalRebounds", "ast": "assists", "stl": "steals", "blk": "blocks",
         "tov": "turnovers", "pir": "pir", "tpm": "threePointersMade"}
    lg = {k: sum(t[v] for t in O) / len(O) for k, v in K.items()}

    rec = {}
    for g in sorted([g for g in games if g["status"] == "result"], key=lambda g: g["date"]):
        for a, b in ((g["home"], g["away"]), (g["away"], g["home"])):
            r = rec.setdefault(a["code"], {"w": 0, "l": 0, "form": ""})
            w = a["score"] > b["score"]
            r["w" if w else "l"] += 1
            r["form"] = (r["form"] + ("W" if w else "L"))[-5:]

    upcoming = [g for g in games if g["status"] != "result"]
    nxt = min((g["round"]["round"] for g in upcoming), default=None)
    ngames = sorted([g for g in games if g["round"]["round"] == nxt], key=lambda g: g["date"]) if nxt else []

    max_gp = max(p["gamesPlayed"] for p in P)
    players = []
    for o in P:
        players.append({
            "code": o["player"]["code"], "name": name(o["player"]["name"]),
            "team": o["player"]["team"]["code"].split(";")[-1], "gp": o["gamesPlayed"], "gs": o["gamesStarted"],
            "min": o["minutesPlayed"], **{k: o[v] for k, v in K.items()},
        })

    match = []
    for g in ngames:
        h, a = g["home"]["code"], g["away"]["code"]
        eh = (team[h]["pointsScored"] + opp[a]["pointsScored"]) / 2 + 1.5
        ea = (team[a]["pointsScored"] + opp[h]["pointsScored"]) / 2 - 1.5
        match.append({"g": g, "h": h, "a": a, "hn": team_name(g["home"]), "an": team_name(g["away"]),
                      "eh": eh, "ea": ea, "ph": phi((eh - ea) / 11.5), "date": g["date"]})
    vs = {}
    for m in match:
        vs[m["h"]] = {"o": m["a"], "on": m["an"], "home": True, "m": m, "p": m["ph"]}
        vs[m["a"]] = {"o": m["h"], "on": m["hn"], "home": False, "m": m, "p": 1 - m["ph"]}

    proj = []
    for p in players:
        v = vs.get(p["team"])
        if not v or p["min"] < 12 or p["gp"] < 3:
            continue
        hf = 1.03 if v["home"] else 0.97
        x = dict(p)
        for k in K:
            fac = (opp[v["o"]][K[k]] / lg[k]) ** 0.7
            x["p_" + k] = p[k] * fac * (1 if k == "tov" else hf)
        x["opp"], x["oppn"], x["home"], x["date"], x["winp"] = v["o"], v["on"], v["home"], v["m"]["date"], v["p"]
        x["rel"] = min(1, p["gs"] / p["gp"] * 0.4 + 0.6) * min(1, p["gp"] / max_gp + 0.25)
        x["score"] = x["p_pir"] * x["rel"]
        proj.append(x)
    return {"next": nxt, "match": match, "proj": proj, "players": players, "rec": rec, "team": team, "opp": opp, "lg": lg}


def positions_from_last_round(games):
    """Map player code -> G/F/C using the box scores of the last finished round."""
    done = sorted({g["round"]["round"] for g in games if g["status"] == "result"})
    pos = {}
    for rnd in reversed(done[-2:]):
        for g in [g for g in games if g["round"]["round"] == rnd]:
            try:
                b = box(g["code"])
            except Exception:
                continue
            for side in (b.get("local") or {}, b.get("road") or {}):
                for pl in side.get("players", []):
                    c = pl["player"]["person"]["code"]
                    pos.setdefault(c, POS.get(pl["player"].get("positionName"), "?"))
    return pos

# ---------------------------------------------------------------- messages

def _where(v):
    if not v:
        return "לא משחק"
    return ("בבית מול " if v["home"] else "בחוץ מול ") + escape(TEAM_HE.get(v["o"], v["o"]))


def msg_preview_rules(model, games):
    """Round preview by the published scoring rules, from public EuroLeague data only."""
    R, match = model["next"], model["match"]
    pos = positions_from_last_round(games)
    pool, coaches = scoring.build_pool(model, players_season(), pos, name)
    L = [f"🏀 <b>פנטזי יורוליג · תחזית למחזור {R}</b>", "<i>ניקוד לפי חוקי ערוץ הספורט, מנתוני היורוליג הציבוריים</i>", ""]
    L.append("<b>משחקי המחזור · סיכוי ניצחון לבית</b>")
    for m in match:
        L.append(f"{t_il(m['date']):%d/%m %H:%M} {escape(m['hn'])} – {escape(m['an'])}: {round(m['ph']*100)}% (צפי {m['eh']:.0f}-{m['ea']:.0f})")
    if match:
        first = min(t_il(m["date"]) for m in match)
        L.append(f"⏰ החלון באתר נסגר בערך ב-{(first - timedelta(minutes=30)):%d/%m %H:%M}")
    L.append("")

    my = scoring.load_my_team()
    plist, cap_code = [], None
    if my:
        mine, missing = scoring.match_my_players(my, pool)
        still = []
        for n in missing:
            k = scoring.norm(n)
            hit = recent_people().get(k) or next((v for kk, v in recent_people().items() if kk.split()[-1:] == k.split()[-1:]), None)
            if hit:
                mine.append({"code": hit["code"], "name": hit["name"], "norm": k, "team": hit["team"], "pos": hit["pos"],
                             "gp": 0, "min": 0, "fppg": 0.0, "proj": 0.0, "vs": None, "low": True})
            else:
                still.append(n)
        missing = still
        coach_team = my.get("coach_team")
        cp = next((c["proj"] for c in coaches if c["team"] == coach_team), 0.0)
        L.append("👤 <b>הקבוצה שלך</b>")
        if missing:
            L.append("⚠️ לא זיהיתי: " + ", ".join(escape(x) for x in missing) + " (בדוק את האיות ב-my_team.json)")
        lu = scoring.best_lineup(mine, cp) if len(mine) >= 5 else None
        if lu:
            L.append(f"צפי למחזור: <b>{lu['total']:.0f}</b> נק' (כולל קפטן ×2, ספסל 50% ומאמן)")
            L.append(f"👑 קפטן מומלץ: <b>{escape(lu['captain']['name'])}</b> ({lu['captain']['proj']:.1f}, {_where(lu['captain']['vs'])})")
            L.append(f"🥈 סגן: {escape(lu['vice']['name'])} ({lu['vice']['proj']:.1f})")
            L.append("חמישייה: " + ", ".join(f"{escape(x['name'])} {x['proj']:.0f}" for x in lu["starters"]))
            L.append("ספסל: " + ", ".join(f"{escape(x['name'])} {x['proj']:.0f}" for x in lu["bench"]))
            cur_cap = my.get("captain")
            if cur_cap and scoring.norm(cur_cap) != lu["captain"]["norm"]:
                L.append(f"💡 כרגע הקפטן שלך הוא {escape(cur_cap)}: שקול להעביר ל-{escape(lu['captain']['name'])}.")
            if lu["captain"]["proj"] >= 45:
                L.append(f"💡 תחזית חריגה לקפטן ({lu['captain']['proj']:.0f}): אולי זה הזמן ל<b>טריפל קפטן</b>.")
            cap_code = lu["captain"]["code"]
        if coach_team:
            L.append(f"🧑‍💼 המאמן שלך ({escape(TEAM_HE.get(coach_team, coach_team))}): צפי {cp:+.1f}")
        # upgrade ideas: for the weakest players, stronger options at the same position
        weak = sorted([x for x in mine if x["pos"] in "GFC"], key=lambda x: x["proj"])[:3]
        mine_codes = {x["code"] for x in mine}
        ideas = []
        for w in weak:
            opts = [r for r in pool if r["pos"] == w["pos"] and r["code"] not in mine_codes and r["proj"] > w["proj"] + 5]
            opts.sort(key=lambda r: -r["proj"])
            if opts:
                ideas.append(f"{escape(w['name'])} ({w['proj']:.0f}) ← " + ", ".join(f"{escape(r['name'])} {r['proj']:.0f}" for r in opts[:3]))
        if ideas:
            L.append("")
            L.append("🔁 <b>רעיונות לחילוף</b> (ההחלטה באתר שלך):")
            L += ideas
        plist = [{"code": x["code"], "name": x["name"], "proj": round(x["proj"], 1), "mine": True} for x in mine]
        L.append("")

    L.append("🧑‍💼 <b>מאמנים מומלצים:</b> " + ", ".join(f"{escape(TEAM_HE.get(c['team'], c['team']))} {c['proj']:+.1f}" for c in coaches[:4]))
    for p in "GFC":
        top = sorted([r for r in pool if r["pos"] == p and r["proj"] > 0], key=lambda r: -r["proj"])[:5]
        if top:
            L.append(f"⭐ <b>{scoring.POS_HE[p]}ים הכי חזקים:</b> " + ", ".join(f"{escape(r['name'])} ({escape(TEAM_HE.get(r['team'], r['team']))}) {r['proj']:.0f}" for r in top))
    caps = sorted([r for r in pool if r["proj"] > 0], key=lambda r: -r["proj"])[:5]
    L.append("👑 <b>מועמדים לקפטן:</b> " + ", ".join(f"{escape(r['name'])} {r['proj']:.0f}" for r in caps))
    boost = sorted([r for r in pool if r["fppg"] >= 15 and r["proj"] > 0], key=lambda r: -(r["proj"] - r["fppg"]))[:4]
    trap = sorted([r for r in pool if r["fppg"] >= 20 and r["proj"] > 0], key=lambda r: (r["proj"] - r["fppg"]))[:3]
    if boost:
        L.append("📈 <b>מאצ'אפ נוח:</b> " + ", ".join(f"{escape(r['name'])} (+{r['proj']-r['fppg']:.1f})" for r in boost))
    if trap:
        L.append("📉 <b>מאצ'אפ קשה:</b> " + ", ".join(f"{escape(r['name'])} ({r['proj']-r['fppg']:.1f})" for r in trap))
    L.append("")
    L.append("<i>תחזית סטטיסטית בלבד. לא כוללת פציעות, אז כדאי לבדוק את הסגל לפני סגירת החלון.</i>")
    top15 = sorted([r for r in pool if r["proj"] > 0], key=lambda r: -r["proj"])[:15]
    seen = {x["code"] for x in plist}
    plist += [{"code": r["code"], "name": r["name"], "proj": round(r["proj"], 1), "mine": False} for r in top15 if r["code"] not in seen]
    return "\n".join(L), plist, cap_code


def round_lines(games, R, season_avg):
    out, results = [], []
    for g in sorted([g for g in games if g["round"]["round"] == R], key=lambda g: g["date"]):
        hn, an = team_name(g["home"]), team_name(g["away"])
        results.append((hn, g["home"]["score"], g["away"]["score"], an))
        try:
            b = box(g["code"])
        except Exception:
            continue
        for side, tm, op in ((b.get("local") or {}, hn, an), (b.get("road") or {}, an, hn)):
            for pl in side.get("players", []):
                st = pl.get("stats") or {}
                if not st.get("timePlayed"):
                    continue
                c = pl["player"]["person"]["code"]
                avg = season_avg.get(c)
                out.append({"code": c, "n": pname(pl["player"]["person"]), "team": tm, "opp": op,
                            "pir": st.get("valuation", 0), "pts": st.get("points", 0), "reb": st.get("totalRebounds", 0),
                            "ast": st.get("assistances", 0), "stl": st.get("steals", 0), "blk": st.get("blocksFavour", 0),
                            "tov": st.get("turnovers", 0), "avg": avg[0] if avg else None, "gp": avg[1] if avg else 0,
                            "fp": scoring.fantasy_from_box(st)})
    return out, results


def msg_summary(games, R, state):
    season = {o["player"]["code"]: (o["pir"], o["gamesPlayed"]) for o in players_season()}
    lines, results = round_lines(games, R, season)
    m = [f"📊 <b>סיכום מחזור {R}</b>", "", "<b>תוצאות</b>"]
    for hn, hs, as_, an in results:
        m.append(f"{escape(hn)} {hs}-{as_} {escape(an)}" + ("" if hs > as_ else " ✈️"))
    m.append("")
    use_fp = True
    key = "fp" if use_fp else "pir"
    top = sorted(lines, key=lambda x: -x[key])[:10]
    m.append("<b>הטובים במחזור (נקודות פנטזי ערוץ הספורט)</b>" if use_fp else "<b>הטובים במחזור (PIR)</b>")
    for i, x in enumerate(top, 1):
        m.append(f"{i}. {escape(x['n'])} ({escape(x['team'])}) – {x['pts']} נק', {x['reb']} ריב', {x['ast']} אס' · <b>{x[key]:.0f}</b>")
    m.append("")
    def lead(k, lbl, n=3):
        t = sorted(lines, key=lambda x: -x[k])[:n]
        return f"{lbl}: " + ", ".join(f"{escape(x['n'])} {x[k]}" for x in t)
    m += ["<b>מובילי המחזור</b>", lead("pts", "נקודות"), lead("reb", "ריבאונדים"), lead("ast", "אסיסטים"),
          lead("stl", "חטיפות", 2), lead("blk", "חסימות", 2), lead("tov", "איבודים", 2), ""]
    over = sorted([x for x in lines if x["avg"] is not None and x["gp"] >= 5], key=lambda x: -(x["pir"] - x["avg"]))[:4]
    under = sorted([x for x in lines if x["avg"] is not None and x["gp"] >= 5 and x["avg"] >= 12], key=lambda x: (x["pir"] - x["avg"]))[:3]
    if over:
        m.append("🔥 <b>הפתעות (PIR):</b> " + ", ".join(f"{escape(x['n'])} {x['pir']} (ממוצע {x['avg']:.1f})" for x in over))
    if under:
        m.append("🧊 <b>אכזבות (PIR):</b> " + ", ".join(f"{escape(x['n'])} {x['pir']} (ממוצע {x['avg']:.1f})" for x in under))
    picks = state.get("picks", {}).get(str(R))
    if picks:
        actual = {x["code"]: x[key] for x in lines}
        mine = [p for p in picks["list"] if p.get("mine")]
        if mine:
            capc = picks.get("captain")
            tot = sum((actual.get(p["code"]) or 0) * (2 if p["code"] == capc else 1) for p in mine)
            m += ["", f"👤 <b>השחקנים שלך במחזור</b> (לפני ספסל 50% ומאמן): ~{tot:.0f}"]
            m += [f"{escape(p['name'])}: " + (f"{actual[p['code']]:.0f}" if p["code"] in actual else "לא שיחק") + (" 👑" if p["code"] == capc else "") for p in mine]
        rows = [(p["name"], p["proj"], actual.get(p["code"])) for p in picks["list"] if not p.get("mine")][:10]
        played = [r for r in rows if r[2] is not None]
        if played:
            hit = sum(1 for r in played if r[2] >= r[1])
            m += ["", f"🎯 <b>איך עבדו ההמלצות שלי:</b> {hit}/{len(played)} עברו את התחזית"]
            m += [f"{escape(n)}: צפי {p:.1f} → {a:.0f}" if a is not None else f"{escape(n)}: צפי {p:.1f} → לא שיחק" for n, p, a in rows[:6]]
            cap = next((p for p in picks["list"] if p["code"] == picks.get("captain")), None)
            if cap:
                m.append(f"קפטן {escape(cap['name'])}: {actual.get(cap['code'], 'לא שיחק')} (x2)")
    return "\n".join(m)


def game_phase(g):
    st = g.get("status")
    if st == "confirmed":
        return "pre", 0
    if st == "result":
        return "final", 5
    q = g.get("quarter")
    try:
        q = int(q)
    except (TypeError, ValueError):
        mins = g.get("minute") or "0:0"
        try:
            played = int(str(mins).split(":")[0])
        except ValueError:
            played = 0
        q = min(5, played // 10 + 1)
    return "live", q


def live_events(games, state, force=False):
    now = datetime.now(IL)
    today = now.strftime("%Y-%m-%d")
    # today's games (Israel date) plus anything that tipped off in the last 8 hours (late games end after midnight)
    todays = [g for g in games if t_il(g["date"]).strftime("%Y-%m-%d") == today
              or 0 <= (now - t_il(g["date"])).total_seconds() < 8 * 3600]
    todays.sort(key=lambda g: g["date"])
    events, board = [], []
    for g in todays:
        key = str(g["code"])
        s = state["live"].setdefault(key, {"day": t_il(g["date"]).strftime("%Y-%m-%d"), "phase": "pre", "q": 0, "clutch": False})
        ph, q = game_phase(g)
        hn, an = team_name(g["home"]), team_name(g["away"])
        hs, as_ = g["home"].get("score") or 0, g["away"].get("score") or 0
        score = f"{escape(hn)} {hs}-{as_} {escape(an)}"
        if ph == "pre":
            board.append(f"🕒 {t_il(g['date']):%H:%M} {escape(hn)} – {escape(an)}")
        elif ph == "live":
            board.append(f"🔴 {score} · {'הארכה' if q > 4 else f'רבע {q}'} {g.get('remainingTime') or ''}")
        else:
            board.append(f"✅ סיום: {score}")

        if ph == "live" and s["phase"] == "pre":
            events.append(f"▶️ התחיל: {escape(hn)} – {escape(an)}")
        if ph == "live" and q > s["q"] and s["q"] in (2, 3, 4):
            label = {2: "מחצית", 3: "סוף רבע 3", 4: "הארכה!"}[s["q"]]
            events.append(f"⏱ {label}: {score}{top_line(g)}")
        if ph == "live" and q >= 4 and not s["clutch"]:
            rem = g.get("remainingTime") or "10:00"
            try:
                mm = int(rem.split(":")[0])
            except ValueError:
                mm = 10
            if mm < 3 and abs(hs - as_) <= 5:
                events.append(f"🔥 קלאץ': {score} · {rem} לסיום")
                s["clutch"] = True
        if ph == "final" and s["phase"] != "final":
            events.append(f"🏁 סיום: {score}{top_line(g, final=True)}")
        s["phase"], s["q"] = ph, q
    return events, board


def top_line(g, final=False):
    try:
        b = box(g["code"])
    except Exception:
        return ""
    best = []
    for side in (b.get("local") or {}, b.get("road") or {}):
        pl = [p for p in side.get("players", []) if (p.get("stats") or {}).get("timePlayed")]
        if pl:
            p = max(pl, key=lambda p: scoring.fantasy_from_box(p["stats"]) if TEAM_HE else p["stats"].get("valuation", 0))
            st = p["stats"]
            fp = scoring.fantasy_from_box(st) if TEAM_HE else None
            best.append(f"{pname(p['player']['person'])} {st.get('points',0)} נק' " + (f"({fp:.0f} פנטזי)" if fp is not None else f"(PIR {st.get('valuation',0)})"))
    return ("\n   ⭐ " + " | ".join(escape(x) for x in best)) if best else ""

def my_live_lines(games):
    """Current Sport5 points of the user's players in today's started games."""
    want, _ = my_players_map()
    if not want:
        return []
    now = datetime.now(IL)
    got = []
    for g in games:
        if g["status"] == "confirmed" or not (0 <= (now - t_il(g["date"])).total_seconds() < 8 * 3600):
            continue
        try:
            b = box(g["code"])
        except Exception:
            continue
        for side in (b.get("local") or {}, b.get("road") or {}):
            for pl in side.get("players", []):
                c = pl["player"]["person"]["code"]
                if c in want and (pl.get("stats") or {}).get("timePlayed"):
                    got.append((want[c], scoring.fantasy_from_box(pl["stats"])))
    if not got:
        return []
    got.sort(key=lambda x: -x[1])
    return ["", "👤 <b>השחקנים שלך הערב:</b> " + ", ".join(f"{escape(n)} {v:.0f}" for n, v in got)]


# ---------------------------------------------------------------- real-time live loop

def tg_post(method, payload):
    token = os.environ.get("TELEGRAM_TOKEN")
    if DRY_RUN or not token:
        return None
    r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=30)
    try:
        return r.json()
    except Exception:
        return None


def stat_line(st):
    """Full box-score line for one player, in Hebrew."""
    g = lambda k: int(float(st.get(k) or 0))
    sec = g("timePlayed")
    fgm, fga = g("fieldGoalsMade2") + g("fieldGoalsMade3"), g("fieldGoalsAttempted2") + g("fieldGoalsAttempted3")
    return (f"{sec // 60}:{sec % 60:02d} דק' · {g('points')} נק' (2: {g('fieldGoalsMade2')}/{g('fieldGoalsAttempted2')}, "
            f"3: {g('fieldGoalsMade3')}/{g('fieldGoalsAttempted3')}, ע: {g('freeThrowsMade')}/{g('freeThrowsAttempted')}, "
            f"שדה {fgm}/{fga}) · {g('totalRebounds')} ריב' · {g('assistances')} אס' · {g('steals')} חט' · "
            f"{g('blocksFavour')} חס' · {g('turnovers')} איב' · {g('foulsCommited')} עב' · {g('foulsReceived')} סחט' · PIR {g('valuation')}")


def board_text(todays, boxes, my, mine_fp, now):
    L = [f"🔴 <b>לייב יורוליג</b> · עודכן {now:%H:%M}", ""]
    for g in todays:
        ph, q = game_phase(g)
        hn, an = team_name(g["home"]), team_name(g["away"])
        hs, as_ = g["home"].get("score") or 0, g["away"].get("score") or 0
        if ph == "pre":
            L.append(f"🕒 {t_il(g['date']):%H:%M} {escape(hn)} – {escape(an)}")
        elif ph == "live":
            L.append(f"🏀 {escape(hn)} <b>{hs}-{as_}</b> {escape(an)} · {'הארכה' if q > 4 else f'רבע {q}'} {g.get('remainingTime') or ''}")
        else:
            L.append(f"✅ {escape(hn)} {hs}-{as_} {escape(an)}")
    if my and mine_fp:
        cap = my.get("captain")
        L += ["", "👤 <b>השחקנים שלך</b>"]
        total = 0
        for n, (v, status) in sorted(mine_fp.items(), key=lambda kv: -(kv[1][0] or 0)):
            mult = 2 if n == cap else 1
            if v is not None:
                total += v * mult
            L.append(f"{escape(n)}{' 👑' if n == cap else ''}: " + (f"<b>{v:.0f}</b>" + (f" (x2 = {v*2:.0f})" if mult == 2 else "") if v is not None else status))
            if v is not None and status:
                L.append(f"   <i>{status}</i>")
        L.append(f"סה\"כ הערב (בלי ספסל/מאמן): <b>{total:.0f}</b>")
    return "\n".join(L)


def live_loop(max_minutes=350, every=120):
    """Runs for the whole game night: one live board edited every 2 minutes + alerts for key moments."""
    start = time.time()
    games = games_all()
    now = datetime.now(IL)
    today = now.strftime("%Y-%m-%d")
    todays_codes = {g["code"] for g in games if t_il(g["date"]).strftime("%Y-%m-%d") == today
                    or (g["status"] not in ("confirmed", "result") and 0 <= (now - t_il(g["date"])).total_seconds() < 8 * 3600)}
    if not todays_codes:
        print("no games today"); return
    rounds = sorted({g["round"]["round"] for g in games if g["code"] in todays_codes})
    first_tip = min(t_il(g["date"]) for g in games if g["code"] in todays_codes)
    wait = (first_tip - datetime.now(IL)).total_seconds() - 15 * 60
    if wait > 0:
        if wait > (max_minutes - 30) * 60:
            print("first game too far away"); return
        print(f"waiting {wait/60:.0f} min for tip-off"); time.sleep(wait)

    my = scoring.load_my_team()
    my_codes, team_of = my_players_map()
    cap_name = None
    if my and my.get("captain"):
        cap_name = next((dn for dn in team_of if scoring.norm(dn) == scoring.norm(my["captain"])), my["captain"])
        my = dict(my, captain=cap_name)
    st, board_id, last_board, baseline = {}, None, None, True
    milestones = {}

    while time.time() - start < max_minutes * 60:
        try:
            cur = []
            try:
                for R in rounds:
                    cur += get(f"v2/competitions/E/seasons/{SEASON}/games?roundNumber={R}")["data"]
            except FileNotFoundError:  # offline fixtures
                cur = games_all()
            todays = sorted([g for g in cur if g["code"] in todays_codes], key=lambda g: g["date"])
            boxes, events = {}, []
            for g in todays:
                if g["status"] != "confirmed":
                    try:
                        boxes[g["code"]] = box(g["code"])
                    except Exception:
                        pass
            # my players' live fantasy points
            mine_fp = {}
            if my:
                playing = {g[side]["code"]: g for g in todays for side in ("home", "away")}
                for nm in team_of:
                    g = playing.get(team_of.get(nm))
                    if g is None:
                        mine_fp[nm] = (None, "לא משחק הערב")
                    elif g["status"] == "confirmed":
                        mine_fp[nm] = (None, f"משחק ב-{t_il(g['date']):%H:%M}")
                    else:
                        mine_fp[nm] = (None, "טרם עלה" if g["status"] != "result" else "לא שיחק")
                for g in todays:
                    b = boxes.get(g["code"]) or {}
                    for side in (b.get("local") or {}, b.get("road") or {}):
                        for pl in side.get("players", []):
                            c = pl["player"]["person"]["code"]
                            stt = pl.get("stats") or {}
                            if c in my_codes and stt.get("timePlayed"):
                                mine_fp[my_codes[c]] = (scoring.fantasy_from_box(stt), stat_line(stt))
            # key moments
            for g in todays:
                k = g["code"]
                s = st.setdefault(k, {"phase": None, "q": 0, "clutch": False})
                ph, q = game_phase(g)
                hn, an = team_name(g["home"]), team_name(g["away"])
                hs, as_ = g["home"].get("score") or 0, g["away"].get("score") or 0
                score = f"{escape(hn)} {hs}-{as_} {escape(an)}"
                if not baseline:
                    if ph == "live" and s["phase"] == "pre":
                        events.append(f"▶️ התחיל: {escape(hn)} – {escape(an)}")
                    if ph == "live" and q > s["q"] >= 1:
                        label = {1: "סוף רבע 1", 2: "מחצית", 3: "סוף רבע 3", 4: "הארכה!"}.get(s["q"], "סוף הארכה")
                        events.append(f"⏱ {label}: {score}")
                    if ph == "final" and s["phase"] != "final":
                        events.append(f"🏁 סיום: {score}{top_line(g, final=True)}")
                if ph == "live" and q >= 4 and not s["clutch"]:
                    rem = g.get("remainingTime") or "10:00"
                    try:
                        mm = int(rem.split(":")[0])
                    except ValueError:
                        mm = 10
                    if mm < 3 and abs(hs - as_) <= 5:
                        if not baseline:
                            events.append(f"🔥 קלאץ': {score} · {rem} לסיום")
                        s["clutch"] = True
                s["phase"], s["q"] = ph, q
            # milestones of my players
            for nm, (v, _) in mine_fp.items():
                if v is None:
                    continue
                for thr in (30, 45, 60):
                    if v >= thr and milestones.get(nm, 0) < thr:
                        if not baseline:
                            events.append(f"🚀 {escape(nm)} עבר {thr} נקודות פנטזי ({v:.0f})" + (" 👑" if nm == (my or {}).get("captain") else ""))
                        milestones[nm] = thr
            if events:
                send("\n".join(["🔔 <b>עדכון לייב</b>"] + events))
            # the live board (Telegram: one message edited in place)
            text = board_text(todays, boxes, my, mine_fp, datetime.now(IL))
            core = text.split("\n", 1)[1]
            if core != last_board:
                if os.environ.get("TELEGRAM_TOKEN") and not DRY_RUN:
                    if board_id is None:
                        res = tg_post("sendMessage", {"chat_id": os.environ.get("TELEGRAM_CHAT_ID"), "text": text, "parse_mode": "HTML", "disable_notification": True})
                        board_id = ((res or {}).get("result") or {}).get("message_id")
                        if board_id:
                            tg_post("pinChatMessage", {"chat_id": os.environ.get("TELEGRAM_CHAT_ID"), "message_id": board_id, "disable_notification": True})
                    else:
                        tg_post("editMessageText", {"chat_id": os.environ.get("TELEGRAM_CHAT_ID"), "message_id": board_id, "text": text, "parse_mode": "HTML"})
                elif DRY_RUN:
                    print("----- BOARD -----\n" + text)
                last_board = core
            baseline = False
            if todays and all(g["status"] == "result" for g in todays):
                print("all games finished"); break
        except Exception as e:  # keep the loop alive through hiccups
            print("loop error:", e)
        if FIXTURES and os.environ.get("LOOP_ONCE", "1") == "1":  # offline test: one pass
            break
        time.sleep(every)


# ---------------------------------------------------------------- runner

def run(mode):
    state = load_state()
    games = games_all()
    now = datetime.now(timezone.utc)
    sent = []

    # 1) round summary when a round has fully finished
    rounds = sorted({g["round"]["round"] for g in games})
    finished = [r for r in rounds if all(g["status"] == "result" for g in games if g["round"]["round"] == r)]
    last_done = finished[-1] if finished else 0
    if mode == "summary" or (mode == "auto" and last_done > state.get("summary_sent", 0) and state.get("summary_sent", 0) > 0):
        send(msg_summary(games, last_done, state)); sent.append(f"summary {last_done}")
        state["summary_sent"] = last_done
    elif mode == "auto" and state.get("summary_sent", 0) == 0:
        state["summary_sent"] = last_done  # first run: don't spam an old round

    # 2) live updates
    if mode == "live" or (mode == "auto" and os.environ.get("AUTO_LIVE") == "1"):
        events, board = live_events(games, state)
        if mode == "auto" and any(x.startswith("summary") for x in sent):
            events = []  # the round summary just covered these games
        if mode == "live" or events:
            body = ["🏀 <b>לייב יורוליג</b>"] + events
            if mode == "live" or any(e.startswith(("⏱", "🏁")) for e in events):
                body += ["", "<b>כל משחקי הערב</b>"] + board
                body += my_live_lines(games)
            if len(body) > 1:
                send("\n".join(body)); sent.append("live")

    # 3) preview for the next round, ~30h before its first game
    upcoming = [g for g in games if g["status"] != "result"]
    nxt = min((g["round"]["round"] for g in upcoming), default=None)
    if nxt:
        first = min(datetime.fromisoformat(g["date"].replace("Z", "+00:00")) for g in games if g["round"]["round"] == nxt)
        no_live = not any(g["status"] not in ("confirmed", "result") for g in games)
        due = timedelta(0) < first - now < timedelta(hours=30) and no_live
        if mode == "preview" or (mode == "auto" and due and state.get("preview_sent", 0) < nxt):
            model = build_model(games)
            text, picks, cap = msg_preview_rules(model, games)
            send(text); sent.append(f"preview {nxt}")
            state["preview_sent"] = nxt
            state.setdefault("picks", {})[str(nxt)] = {"list": picks, "captain": cap}

    save_state(state)
    print("sent:", sent or "nothing")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "auto"
    if mode == "liveloop":
        live_loop()
    elif mode == "test":
        send("✅ סוכן היורוליג מחובר! מכאן תקבל תחזיות לכל מחזור, עדכוני לייב וסיכומים.")
    else:
        run(mode)
