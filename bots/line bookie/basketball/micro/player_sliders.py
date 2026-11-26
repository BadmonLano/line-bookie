# -*- coding: utf-8 -*-
r"""
player_sliders.py - per-player TUNE sliders applied before every NBA sim run (2026-10-30).

Before this, the engine played each player's BLENDED rates (blend.py: current season shrunk to
last season, w = MIN/(MIN+K)) and only moved MINUTES for availability (Out -> redistribute,
injury_risk status mixture, returner caps, b2b older-end cut). Nothing touched a player's
attributes for a body-part injury, the injury-prone tracker, or the owner's tags.

Now every rotation player gets a slider card, built from data he already has:
  injury body part (live ESPN feed detail/comment) x severity (status)  -> min/reb/eff/def/foul/stamina
  injury_prone.py tier (+ back-to-back: a coach manages his minutes)  -> min
  player_tags.py tags (health_managed, reduced_role, elite_defender, ...) -> small nudges
  recent form: blend.py current vs last-season rate, extra recency weight on what the blend
               already shrank (capped +-3%)                              -> usg / eff
Sliders multiply the row the sim reads (min, usg, ts, reb/oreb/dreb, stl_pg, blk_pg, fl_pg).
ENVIRONMENT RETUNES: build_rotation renormalises minutes back to 240 (teammates absorb lost
minutes), usage/rebound/steal shares are relative (teammates absorb), and because per-player TS is
normalised to the team mean, a usage-weighted share of the TS loss is pushed into the team
efficiency (rest_eff_mult), capped at +-1.5%.
CAPS: each slider inside SLIDER_BOUNDS. ADAPTIVE: each factor's strength = ADAPT[factor].scale,
learned by grade() from state\autopsy_rows.jsonl (actual - sim on the stat the factor pushes);
probation until MIN_GRADED samples, scale bounded SCALE_BOUNDS. Nothing here is a fixed rule.
KALSHI_SLIDERS=0 turns it off.

    python player_sliders.py show <team_folder> [YYYY-MM-DD]
    python player_sliders.py grade          # autopsy hook (model_scoreboard build calls it)
    python player_sliders.py calib <home> <away> [date] [sims]
"""
import json, math, os, re, sys, unicodedata
from datetime import datetime
from pathlib import Path

ON = os.environ.get("KALSHI_SLIDERS", "1") != "0"
HERE = Path(__file__).resolve().parent
LB = HERE.parents[1]                                  # ...\bots\line bookie
STATE = LB / "state"
ADAPT_F = STATE / "slider_weights.json"
LOG_DIR = HERE.parent / "logs" / "sliders"
SLIDERS = ("min", "usg", "eff", "reb", "def", "foul", "stamina")
SLIDER_BOUNDS = {"min": (0.82, 1.05), "usg": (0.90, 1.06), "eff": (0.92, 1.04), "reb": (0.85, 1.05),
                 "def": (0.90, 1.06), "foul": (0.90, 1.12), "stamina": (0.90, 1.0)}
SCALE_BOUNDS, MIN_GRADED, LEARN_RATE = (0.4, 1.6), 5, 0.5
TEAM_EFF_CAP = 0.015

# body part -> multipliers at FULL severity (DTD/questionable). Jumping/plant-leg parts hit boards
# and finishing; soft tissue hits minutes and stamina; upper body hits shooting.
BODY = [
    ("quad",       r"quad|thigh",                         {"min": .97, "reb": .90, "eff": .97, "def": .97}),
    ("knee",       r"knee|acl|mcl|meniscus|patell",        {"min": .96, "reb": .93, "eff": .97, "def": .96, "stamina": .97}),
    ("ankle",      r"ankle",                               {"min": .97, "reb": .95, "eff": .97, "def": .95}),
    ("foot",       r"foot|toe|heel|plantar|fascia",        {"min": .95, "reb": .95, "eff": .97, "def": .96, "stamina": .97}),
    ("soft_tissue", r"hamstring|calf|groin|adductor|achilles|strain", {"min": .95, "reb": .97, "eff": .98, "def": .96, "stamina": .96}),
    ("back_hip",   r"back|hip|lumbar|glute|oblique|rib",   {"min": .97, "reb": .96, "eff": .97}),
    ("hand_arm",   r"shoulder|wrist|hand|finger|thumb|elbow|forearm", {"eff": .96, "usg": .97, "foul": 1.0}),
    ("illness",    r"illness|sick|flu|virus",              {"min": .95, "eff": .98, "stamina": .95}),
    ("head",       r"concussion|head|face|nose|eye",       {"min": .97, "eff": .98}),
    ("neck_sore",  r"neck|sore",                           {"min": .98}),
]
SEVERITY = [(r"doubtful", 1.2), (r"probable", 0.5), (r"questionable|game.time", 1.0),
            (r"day.to.day|dtd", 0.8), (r"available|active|cleared|return", 0.3)]
PRONE = {"elevated": {"min": .97}, "high": {"min": .94}, "blocked": {"min": .94}}
PRONE_B2B = {"min": .95, "stamina": .97}             # coach manages an injury-prone guy on a b2b
TAGS = {"health_managed": {"min": .96}, "reduced_role": {"usg": .96, "min": .97},
        "elite_defender": {"def": 1.04}, "focal_point_doubled": {"eff": .99},
        "role_changed": {}, "pass_first": {"usg": .98}}
FORM_W, FORM_CAP = 0.15, 0.02          # extra recency on top of blend.py; TS needs 5+ gp


def _nk(s):
    t = unicodedata.normalize("NFKD", str(s or ""))
    return re.sub(r"[^a-z]", "", "".join(c for c in t if not unicodedata.combining(c)).lower().replace(" jr", ""))


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _mod(name, fn):
    import importlib.util as iu
    sp = iu.spec_from_file_location(name, LB / fn); m = iu.module_from_spec(sp); sp.loader.exec_module(m); return m


_CACHE = {}


def _ext():
    if "ip" not in _CACHE:
        try: _CACHE["ip"] = _mod("injury_prone", "injury_prone.py"); _CACHE["ips"] = _CACHE["ip"].load()
        except Exception: _CACHE["ip"] = None
        try: _CACHE["pt"] = _mod("player_tags", "player_tags.py")
        except Exception: _CACHE["pt"] = None
    return _CACHE


def load_adapt():
    try: return json.loads(ADAPT_F.read_text(encoding="utf-8"))
    except Exception: return {"factors": {}}


def _scale(adapt, factor):
    f = (adapt.get("factors") or {}).get(factor) or {}
    return float(f.get("scale", 1.0)) if f.get("n", 0) >= MIN_GRADED else 1.0


def _fold(acc, mults, factor, why, scale, why_list):
    for k, m in mults.items():
        acc[k] = acc.get(k, 1.0) * (1.0 + (m - 1.0) * scale)
    if mults:
        why_list.append({"factor": factor, "why": why, "scale": round(scale, 2),
                         "push": {k: round(1.0 + (v - 1.0) * scale, 3) for k, v in mults.items()}})


def player_card(p, *, b2b=False, adapt=None):
    adapt = adapt or load_adapt(); ext = _ext(); acc = {}; why = []
    det = p.get("injury_detail") or {}
    st = str(p.get("injury_status") or "")
    txt = " ".join(str(det.get(k) or "") for k in ("detail", "comment", "type")).lower()
    sev_txt = (st + " " + txt).lower()
    if txt.strip() and st.lower() not in ("out", "inactive"):
        sev = next((s for rx, s in SEVERITY if re.search(rx, sev_txt)), 0.6)
        for part, rx, mults in BODY:
            if re.search(rx, txt):
                f = f"body:{part}"
                _fold(acc, {k: 1.0 + (v - 1.0) * sev for k, v in mults.items()}, f,
                      f"{det.get('detail') or part} ({st or 'listed'}, severity {sev})", _scale(adapt, f), why)
                break
    if ext.get("ip"):
        try:
            sc = ext["ip"].score(p["name"], ext["ips"])
            if sc["tier"] in PRONE:
                f = f"prone:{sc['tier']}"
                _fold(acc, PRONE[sc["tier"]], f, f"injury-prone {sc['tier']} (score {sc['score']})", _scale(adapt, f), why)
                if b2b:
                    _fold(acc, PRONE_B2B, "prone:b2b", "injury-prone on a back-to-back: minutes managed", _scale(adapt, "prone:b2b"), why)
        except Exception:
            pass
    if ext.get("pt"):
        try:
            g = ext["pt"].get(p["name"]) or {}
            for t in g.get("tags") or []:
                if TAGS.get(t):
                    f = f"tag:{t}"; _fold(acc, TAGS[t], f, f"tag {t}", _scale(adapt, f), why)
        except Exception:
            pass
    bl = p.get("blend") or {}
    cur, last, w = bl.get("current") or {}, bl.get("last") or {}, bl.get("w") or {}
    gp = bl.get("cur_gp") or 0
    if gp >= 3:
        fm = {}
        for k_s, k_r in (("usg", "usg"), ("eff", "ts")):
            if k_s == "eff" and gp < 5: continue
            c, l = cur.get(k_r), last.get(k_r)
            if c and l:
                rest_w = 1.0 - float(w.get(k_r, 0.0))
                fm[k_s] = 1.0 + _clamp(FORM_W * rest_w * (c / l - 1.0), -FORM_CAP, FORM_CAP)
        if any(abs(v - 1) > 0.004 for v in fm.values()):
            _fold(acc, fm, "form:recent", f"recent form {bl.get('cur_gp')} gp vs last season (extra recency weight)",
                  _scale(adapt, "form:recent"), why)
    st_ = acc.get("stamina", 1.0)
    # Injury indicators describe the SAME minutes limitation, not independent penalties.
    injury_candidates = [float(f["push"]["min"]) for f in why
                         if (f["factor"].startswith(("body:", "prone:")) or f["factor"] == "tag:health_managed") and "min" in f["push"]]
    if st_ < 1.0:
        injury_candidates.append(1.0 - (1.0 - st_) * 0.5)
    injury_ratio = min([1.0] + injury_candidates)
    noninjury_min = 1.0
    for f in why:
        if not (f["factor"].startswith(("body:", "prone:")) or f["factor"] == "tag:health_managed"):
            noninjury_min *= float(f["push"].get("min", 1.0))
    acc["min"] = noninjury_min * injury_ratio
    out = {k: round(_clamp(acc.get(k, 1.0), *SLIDER_BOUNDS[k]), 4) for k in SLIDERS}
    return {"name": p.get("name"), "sliders": out, "factors": why,
            "injury_minutes_ratio": injury_ratio, "noninjury_minutes_ratio": noninjury_min,
            "active": any(abs(v - 1) > 0.0005 for v in out.values())}


def _b2b(pb, game_date):
    try:
        import lineup_rest as LR
        r = LR.rest_status(pb.get("schedule") or [], game_date)
        return bool(r.get("back_to_back") or r.get("third_in_four"))
    except Exception:
        return False


def compute(pb, game_date=None):
    adapt = load_adapt(); b2b = _b2b(pb, game_date)
    cards = [player_card(p, b2b=b2b, adapt=adapt) for p in pb.get("players") or []]
    return {"on": ON, "back_to_back": b2b, "cards": cards,
            "active": [c for c in cards if c["active"]],
            "note": "multipliers on the blended (current+last season) row; teammates absorb minutes/shares"}


def apply(pb, game_date=None):
    """Return a copy of pb with sliders folded into player rows. Idempotent (flag)."""
    if not ON or not isinstance(pb, dict) or pb.get("_sliders_applied"):
        return pb
    try:
        rep = compute(pb, game_date)
    except Exception as e:                            # never break a sim
        return dict(pb, player_sliders={"on": False, "error": type(e).__name__})
    by = {c["name"]: c for c in rep["cards"]}
    players, num, den = [], 0.0, 0.0
    for p in pb.get("players") or []:
        card = by.get(p.get("name")) or {}; s = card.get("sliders"); p = dict(p)
        if s:
            base = float(p.get("min") or 0.0)
            # Scenario status cap and body-part slider overlap: choose the stronger,
            # never apply a status haircut on top of a body haircut.
            status_ratio = float(p.get("_injury_minutes_ratio", 1.0))
            injury_ratio = min(float(card.get("injury_minutes_ratio", 1.0)), status_ratio)
            selected = float(card.get("noninjury_minutes_ratio", s["min"])) * injury_ratio
            p["min"] = base * selected
            if injury_ratio < 1.0:
                p["min_cap"] = min(float(p.get("min_cap") or 99.0), base * selected)
                p["injury_minutes_haircut"] = {"policy": "strongest_single_not_product", "base_minutes": base,
                    "status_ratio": status_ratio, "slider_ratio": s["min"], "applied_ratio": selected}
            if p.get("usg"): p["usg"] *= s["usg"]
            if p.get("ts"): p["ts"] *= s["eff"]
            for k in ("reb", "oreb", "dreb"):
                if p.get(k): p[k] *= s["reb"]
            for k in ("stl_pg", "blk_pg"):
                if p.get(k): p[k] *= s["def"]
            if p.get("fl_pg"): p["fl_pg"] *= s["foul"]
            p["sliders"] = s
            wgt = (p.get("usg") or 0) * (p.get("min") or 0)
            num += wgt * (s["eff"] - 1.0); den += wgt
        players.append(p)
    team_eff = 1.0 + _clamp(num / den if den else 0.0, -TEAM_EFF_CAP, TEAM_EFF_CAP)
    rep["injury_minutes_haircuts"] = [{"name": p.get("name"), **p["injury_minutes_haircut"]} for p in players if p.get("injury_minutes_haircut")]
    rep["team_eff_mult"] = round(team_eff, 4)
    out = dict(pb, players=players, player_sliders=rep, _sliders_applied=True)
    out["rest_eff_mult"] = float(pb.get("rest_eff_mult") or 1.0) * team_eff
    _log(pb, game_date, rep)
    return out


def _log(pb, game_date, rep):
    try:
        if not game_date or os.environ.get("BB_NO_SLIDER_LOG"): return
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        f = LOG_DIR / f"{game_date}.json"
        d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        for c in rep["active"]:
            d[c["name"]] = {"team": pb.get("folder"), "sliders": c["sliders"], "factors": [x["factor"] for x in c["factors"]],
                            "push": {x["factor"]: x["push"] for x in c["factors"]}}
        f.write_text(json.dumps(d, indent=1), encoding="utf-8")
    except Exception:
        pass


STAT_OF = {"min": ("min",), "reb": ("reb",), "eff": ("pts",), "usg": ("pts",), "def": ("stl", "blk")}


def grade():
    """Autopsy hook: for each factor, residual (actual - sim) on the stat it pushes, signed by its
    push. Same sign as push = slider too weak -> scale up; opposite = too strong -> scale down."""
    rows_f = STATE / "autopsy_rows.jsonl"
    if not rows_f.exists():
        return {"graded": 0, "note": "no autopsy_rows yet"}
    logs = {}
    for f in LOG_DIR.glob("*.json"):
        try: logs[f.stem] = json.loads(f.read_text(encoding="utf-8"))
        except Exception: pass
    acc = {}
    for line in rows_f.read_text(encoding="utf-8").splitlines():
        try: r = json.loads(line)
        except Exception: continue
        if r.get("sport") not in (None, "nba", "basketball"): continue
        day = str(r.get("day") or "")[:10]; lg = logs.get(day) or {}
        for pr in r.get("players") or []:
            L = lg.get(pr.get("name"))
            if not L or pr.get("sim") in (None, 0) or pr.get("actual") is None: continue
            rel = (float(pr["actual"]) - float(pr["sim"])) / max(1.0, abs(float(pr["sim"])))
            for fac, push in (L.get("push") or {}).items():
                for sk, stats in STAT_OF.items():
                    if pr.get("stat") in stats and abs(push.get(sk, 1.0) - 1.0) > 1e-4:
                        sign = 1.0 if push[sk] < 1.0 else -1.0       # push down: actual even lower -> rel<0 -> agree
                        acc.setdefault(fac, []).append(-rel * sign)
    ad = load_adapt(); F = ad.setdefault("factors", {})
    for fac, xs in acc.items():
        n = len(xs); m = sum(xs) / n
        sd = (sum((x - m) ** 2 for x in xs) / max(1, n - 1)) ** 0.5 if n > 1 else 1.0
        t = m / (sd / math.sqrt(n)) if sd > 0 else 0.0
        scale = _clamp(1.0 + LEARN_RATE * math.tanh(t / 2.0), *SCALE_BOUNDS)
        F[fac] = {"n": n, "mean_agree": round(m, 4), "t": round(t, 2), "scale": round(scale, 3),
                  "status": "active" if n >= MIN_GRADED else "probation"}
    ad["graded_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    ad["how"] = "scale>1: factor's push kept coming true and was too weak; <1: overshot. Bounds 0.4-1.6, probation <5."
    STATE.mkdir(exist_ok=True)
    tmp = ADAPT_F.with_suffix(".tmp"); tmp.write_text(json.dumps(ad, indent=1), encoding="utf-8"); os.replace(tmp, ADAPT_F)
    return {"graded_factors": len(acc), "samples": sum(len(v) for v in acc.values())}


def calib(home, away, date=None, sims=400):
    import jgame as J
    cfg_l = J.league_context(list(__import__("jengine").load_teams_config()))
    res = {}
    for flag in ("0", "1"):
        global ON
        ON = flag == "1"
        r = J.simulate_game(J.load_playbook(home), J.load_playbook(away), cfg_l, sims=sims, seed=7,
                            game_date=date, apply_coaches=False)
        res["after" if ON else "before"] = {"home": r["home"].get("mean"), "away": r["away"].get("mean"),
                                            "total": r["total"].get("mean"), "margin": r["margin"].get("mean"),
                                            "win_p_home": r.get("win_prob_home")}
    ON = os.environ.get("KALSHI_SLIDERS", "1") != "0"
    return res


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__); sys.exit(0)
    if a[0] == "show":
        import jgame as J
        print(json.dumps(compute(J.load_playbook(a[1]), a[2] if len(a) > 2 else None)["active"], indent=1))
    elif a[0] == "grade":
        print(json.dumps(grade()))
    elif a[0] == "calib":
        print(json.dumps(calib(a[1], a[2], a[3] if len(a) > 3 else None, int(a[4]) if len(a) > 4 else 400), indent=1))

