# -*- coding: utf-8 -*-
r"""
sc_coach.py - soccer coaches: compact brief, levers, in-game rules, providers (2026-10-17).

Each coach gets ONE call with a ~450-token brief:
  MATCH / RULES / SIM / CONTEXT / YOU XI / BENCH / OPP / STAFF (4 lines) / LAST (memory) / reply format
Levers (max 4): attack|defend|press|tempo|set_pieces up/down, feature P, rest P (off ~60'),
  bench P (starts on the bench), subs early/late, ride_it_out.
In-game rules (max 3): {"if": trailing|leading|level|red_card|opp_red, "min": N,
  "do": all_out|push|low_block|keep_ball|counter} - checked every minute by the engine.
Providers: xai:grok / xai:gork (Gork mode prefix), anthropic / openai (greyed out while their keys
  are removed), heuristic:<persona> = offline coach (no API), used by diag tests.
"""
import json
import random
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_memory as MEM
import sc_model as M
import sc_providers as PR
import sc_staff as ST

LEVERS = ("attack", "defend", "press", "tempo", "set_pieces", "feature", "rest", "bench", "subs", "formation", "mode",
          "instruct", "ride_it_out")
SLIDERS = ("get_forward", "stay_wide", "roam", "creative", "press", "attack_box")
RULE_IF = ("trailing", "leading", "level", "red_card", "opp_red")
RULE_DO = ("all_out", "push", "low_block", "keep_ball", "counter", "park_bus", "back_five", "two_up",
           "sub_target", "sub_pace", "sub_protect")
MODES = ("park", "attack", "balanced")
MAX_LEVERS, MAX_RULES = 4, 3
GORK_PREFIX = "Enter gork mode."
SYSTEM = """You coach one club in a calibrated minute-by-minute soccer simulator that already prices talent, home edge, rest, injuries and form. Pull a lever only when a briefing number justifies it; default ride_it_out. Use only names from the briefing.
Reply ONE JSON object, nothing else:
{"levers":[max 4],"rules":[max 3],"why":"<=20 words"}
lever = {"do":"attack"|"defend"|"press"|"tempo"|"set_pieces","dir":"up"|"down"} | {"do":"feature"|"rest"|"bench","player":P} | {"do":"subs","dir":"early"|"late"} | {"do":"formation","shape":one of CAN FIELD} | {"do":"mode","style":"park"|"attack"|"balanced"} | {"do":"instruct","player":P,"set":"get_forward"|"stay_wide"|"roam"|"creative"|"press"|"attack_box","dir":"up"|"down"} | {"do":"ride_it_out"}
rule = {"if":"trailing"|"leading"|"level"|"red_card"|"opp_red","min":0-90,"do":"all_out"|"push"|"low_block"|"keep_ball"|"counter"|"park_bus"|"back_five"|"two_up"|"sub_target"|"sub_pace"|"sub_protect"}
Game state is built in: leaders sit deeper and trailers push from ~60', harder by 85', scaled by the manager's habit (SHAPE line) and the stakes. mode leans that all match; park_bus = deep block + back five, all_out = everything forward (keeper up for late corners); back_five / two_up change shape; sub_target (aerial striker, more crosses), sub_pace (runner, more counters), sub_protect (holding mid, deeper block) make a change with a sub window. Shape effects are capped (about 8%). ROLES shows each starter's real role (from his ESPN numbers); instruct nudges one player within his real range (capped, about 5%)."""


def soccer_playbook():
    """2026-10-30: soccer-only coach instructions, config\\soccer_coach_instructions.md (hot reload)."""
    try:
        f = C.CONFIG / "soccer_coach_instructions.md"
        return f.read_text(encoding="utf-8-sig").strip() if f.exists() else ""
    except Exception:                        # noqa: BLE001
        return ""


def system_for(persona):
    base = SYSTEM + (("\n\n" + soccer_playbook()) if soccer_playbook() else "")
    return (GORK_PREFIX + "\n\n" + base) if persona == "gork" else base


def tokens(text):
    return round(len(text) / 4)


def _sh(n):
    parts = str(n or "").split()
    return parts[-1] if parts else str(n)


def brief_ctx(prep, side, sim, persona):
    me, opp = prep[side], prep["away" if side == "home" else "home"]
    lu = prep["lineups"]
    xi, bench, form = M.pick_xi(me, None, None, lu.get(side))
    xo, _bo, fo = M.pick_xi(opp, None, None, lu.get("away" if side == "home" else "home"))
    ws = sim["home_win"] if side == "home" else sim["away_win"]
    wl = sim["away_win"] if side == "home" else sim["home_win"]
    m = sim["mean"]
    o = "away" if side == "home" else "home"
    lg = prep["league"]
    rules = ("league: 3 pts win, 1 draw, no extra time" if not prep["knockout"] else
             "knockout: level after 90 -> extra time (30) + penalties")
    c = {"side": side, "you": me, "opp": opp, "ya": me["abbr"], "oa": opp["abbr"], "xi": xi, "bench": bench,
         "formation": form, "xi_opp": xo, "shapes": _shapes(me, xi + bench, form), "names": [p["name"] for p in xi + bench], "persona": persona,
         "lines": {
             "match": f"MATCH: {me['abbr']} (you, {side}) vs {opp['abbr']} | {C.LEAGUES[lg]['short']} "
                      f"{C.season_label(lg, prep['when'])}{' | ' + prep['comp'] if prep['comp'] else ''}",
             "rules": f"RULES: {rules}; 5 subs in 3 windows (+HT); 2nd yellow = red",
             "sim": f"SIM: you W {ws:.0%} D {sim['draw']:.0%} L {wl:.0%} | xG {m[side + '_xg']:.2f}-{m[o + '_xg']:.2f} | "
                    f"shots {m[side + '_shots']:.0f}-{m[o + '_shots']:.0f} | poss {m[side + '_poss']:.0f}%",
             "context": prep["ctx"].get("line") or "CONTEXT: -",
             "xi": f"YOU XI {form}: " + ", ".join(f"{_sh(p['name'])} {p['pos']}{' %.2f' % (p['xg90'] + p['xa90']) if p['pos'] != 'G' else ''}"
                                                + (" hot" if p.get("form", 1) >= 1.2 else "") for p in xi),
             "bench": "BENCH: " + ", ".join(f"{_sh(p['name'])} {p['pos']}" for p in bench[:9]),
             "opp": f"OPP {fo}: " + ", ".join(f"{_sh(p['name'])} {p['pos']}" for p in xo),
             "shape": _shape_line(me, opp, xi + bench, form, fo),
             "roles": _roles_line(xi, bench, "ROLES"), "roles_opp": _roles_line(xo, [], "OPP ROLES"),
             "staff": ST.lines(me, opp, xi, bench, xo, prep["ctx"]["rest"].get(side), lg),
             "memory": MEM.line_for(persona, f"{me['league']}/{me['club']}"),
             "market": _market_line(sim, side),
             "h2h": _h2h_line(prep),
         }}
    return c


def _h2h_line(prep):
    try:                                     # 2026-10-30: head-to-head history for the coach (sc_h2h.py)
        import sc_h2h as H2H
        return H2H.line(prep)
    except Exception:                        # noqa: BLE001
        return ""


def _market_line(sim, side):
    # Private sim-first coach: market odds only after prediction lock.
    return ""


def render(c):
    L = c["lines"]
    from line_bookie import soccer_total_bias_context
    out = [L["match"], L["rules"], L["sim"], soccer_total_bias_context()["note"]]
    if L.get("market"):
        out.append(L["market"])
    out += [L["context"], L["xi"], L["bench"], L["opp"]]
    if L.get("h2h"):
        out.append(L["h2h"])
    if L.get("shape"):
        out.append(L["shape"])
    for k in ("roles", "roles_opp"):
        if L.get(k):
            out.append(L[k])
    out.append("STAFF: " + " | ".join(L["staff"]))
    if L.get("memory"):
        out.append(L["memory"])
    out.append("(xG+xA per 90 after each name)")
    return "\n".join(out)


def _shapes(me, players, form):
    try:
        import sc_formation as FM
        return [f for f, _a in FM.feasible(players, (me.get("formation") or form))][:6]
    except Exception:                                # noqa: BLE001
        return [form]


def _shape_line(me, opp, players, form, fo):
    """SHAPE: usual formation (real XIs), shapes the squad can field, manager's late-game habits."""
    try:
        import sc_formation as FM, sc_gamestate as G
        inf = FM.team_info(me) or {}
        usual = me.get("formation") or form
        n = len(inf.get("last") or [])
        cnt = (inf.get("last") or []).count(usual)
        can = [f for f, _a in FM.feasible(players, usual)][:6]
        st = G.style(me)
        habit = (f" | manager when ahead late: {'sits deeper' if st.get('park', 1) > 1.08 else 'keeps going' if st.get('park', 1) < 0.92 else 'average'}"
                 f" (x{st.get('park', 1):.2f}); behind late: {'goes for it' if st.get('attack', 1) > 1.08 else 'patient' if st.get('attack', 1) < 0.92 else 'average'}"
                 f" (x{st.get('attack', 1):.2f})") if st else ""
        return (f"SHAPE: usual {usual}{f' ({cnt} of last {n})' if cnt and n else ''} | opp {opp.get('formation') or fo}"
                f" | can field: {', '.join(can)}{habit}")
    except Exception:                                # noqa: BLE001
        return None


_ABBR = {"anchor (holding CDM)": "anchor", "deep-lying playmaker": "DLP", "box-to-box": "B2B", "advanced playmaker": "AP",
         "ball-playing CB": "ball-playing", "overlapping full-back": "overlap", "inverted full-back": "inverted",
         "defensive full-back": "def FB", "touchline winger": "touchline", "inverted winger": "inverted", "inside forward": "inside fwd",
         "target man": "target", "false 9": "false 9", "complete forward": "complete", "shadow striker": "shadow", "free roamer": "free roam",
         "sweeper-keeper": "sweeper", "line keeper": "line GK"}


def _roles_line(xi, bench, tag):
    """ROLES: real role + standout attributes + versatility, compact."""
    try:
        import sc_roles as R
    except Exception:                                # noqa: BLE001
        return None
    parts, vers = [], []
    for p in xi:
        r = R.player(p)
        if not r:
            continue
        a = r.get("attrs") or {}
        top = [f"{k[:3]} {v}" for k, v in sorted(a.items(), key=lambda kv: -kv[1]) if v >= 75 and k != "stamina"][:2]
        parts.append(f"{_sh(p['name'])} {_ABBR.get(r.get('role'), r.get('role'))}" + (f" ({', '.join(top)})" if top else ""))
    for p in bench[:9]:
        r = R.player(p) or {}
        pos = [k for k, v in (r.get("positions") or {}).items() if v >= 75]
        if len(pos) >= 3:
            vers.append(f"{_sh(p['name'])} {'/'.join(pos[:4])}")
    if not parts:
        return None
    return f"{tag}: " + ", ".join(parts) + (f" | versatile bench: {', '.join(vers[:4])}" if vers else "")


def _player(raw, names):
    n = C.norm(raw)
    for nm in names:
        if C.norm(nm) == n:
            return nm
    for nm in names:
        if n and (C.norm(nm).endswith(" " + n) or n in C.norm(nm)):
            return nm
    return None


def validate(obj, names, shapes=None):
    notes = []
    if not isinstance(obj, dict):
        return None, ["not an object"]
    raw = obj.get("levers")
    if not isinstance(raw, list):
        return None, ["no 'levers' list"]
    levers, seen = [], set()
    for lv in raw:
        if not isinstance(lv, dict) or lv.get("do") not in LEVERS:
            notes.append(f"dropped lever {str(lv)[:40]}"); continue
        d = lv["do"]
        if d in ("feature", "rest", "bench"):
            p = _player(lv.get("player"), names)
            if not p:
                notes.append(f"unknown player {lv.get('player')}"); continue
            lv = {"do": d, "player": p}
        elif d in ("attack", "defend", "press", "tempo", "set_pieces"):
            lv = {"do": d, "dir": "down" if str(lv.get("dir")).lower() == "down" else "up"}
        elif d == "subs":
            lv = {"do": d, "dir": "late" if str(lv.get("dir")).lower() == "late" else "early"}
        elif d == "formation":
            sh = str(lv.get("shape") or lv.get("value") or "").strip()
            if shapes is not None and sh not in shapes:
                notes.append(f"shape {sh or '?'} not one the squad can field"); continue
            lv = {"do": d, "shape": sh}
        elif d == "instruct":
            p = _player(lv.get("player"), names)
            st = str(lv.get("set") or "").lower()
            if not p or st not in SLIDERS:
                notes.append(f"bad instruction {str(lv)[:40]}"); continue
            lv = {"do": d, "player": p, "set": st, "dir": "down" if str(lv.get("dir")).lower() == "down" else "up"}
        elif d == "mode":
            st = str(lv.get("style") or lv.get("value") or "").lower()
            if st not in MODES:
                notes.append(f"unknown mode {st or '?'}"); continue
            lv = {"do": d, "style": st}
        else:
            lv = {"do": "ride_it_out"}
        key = (lv["do"], lv.get("player"), lv.get("set"))
        if key in seen:
            continue
        seen.add(key); levers.append(lv)
    if len(levers) > 1:
        levers = [x for x in levers if x["do"] != "ride_it_out"]
    if len(levers) > MAX_LEVERS:
        notes.append(f"kept first {MAX_LEVERS} levers"); levers = levers[:MAX_LEVERS]
    rules = []
    for r in obj.get("rules") or []:
        if not isinstance(r, dict) or r.get("if") not in RULE_IF or r.get("do") not in RULE_DO:
            notes.append(f"dropped rule {str(r)[:40]}"); continue
        try:
            mn = max(0, min(90, int(r.get("min", 0) or 0)))
        except (TypeError, ValueError):
            mn = 0
        rules.append({"when": r["if"], "min": mn, "act": r["do"]})
    return {"levers": levers or [{"do": "ride_it_out"}], "rules": rules[:MAX_RULES],
            "why": str(obj.get("why") or "")[:140]}, notes


def dials_from(levers):
    d = {"attack": 1.0, "quality": 1.0, "defend": 1.0, "press": 0.0, "tempo": 1.0, "set_pieces": 1.0, "sub_shift": 0}
    for lv in levers:
        k, up = lv["do"], lv.get("dir") != "down"
        if k == "attack":
            d["attack"] *= 1.07 if up else 0.94; d["defend"] *= 0.96 if up else 1.05
        elif k == "defend":
            d["defend"] *= 1.07 if up else 0.95; d["attack"] *= 0.95 if up else 1.03
        elif k == "press":
            d["press"] += 0.6 if up else -0.6
        elif k == "tempo":
            d["tempo"] *= 1.05 if up else 0.95
        elif k == "set_pieces":
            d["set_pieces"] *= 1.12 if up else 0.95
        elif k == "subs":
            d["sub_shift"] += -6 if lv.get("dir") == "early" else 6
        elif k in ("feature", "rest", "bench"):
            d[k] = lv["player"]
        elif k == "formation":
            d["formation"] = lv["shape"]
        elif k == "instruct":
            d.setdefault("instruct", []).append({"player": lv["player"], "set": lv["set"], "dir": lv["dir"]})
        elif k == "mode" and lv["style"] != "balanced":
            d["mode"] = lv["style"]
    return d


def describe(lv):
    if lv["do"] in ("feature", "rest", "bench"):
        return f"{lv['do']} {lv['player']}"
    if lv["do"] == "formation":
        return f"shape {lv['shape']}"
    if lv["do"] == "instruct":
        return f"{lv['player']}: {lv['set'].replace('_', ' ')} {lv['dir']}"
    if lv["do"] == "mode":
        return f"mode {lv['style']}"
    if lv.get("dir"):
        return f"{lv['do']} {lv['dir']}"
    return lv["do"]


def describe_rule(r):
    return f"if {r['when']}{' from ' + str(r['min']) + chr(39) if r.get('min') else ''}: {r['act']}"


def heuristic_reply(c, persona):
    """Offline coach: facts only. Grok plays percentages, Gork leans aggressive."""
    sim_line = c["lines"]["sim"]
    try:
        w = float(sim_line.split("W ")[1].split("%")[0]) / 100
        l_ = float(sim_line.split("L ")[1].split("%")[0]) / 100
    except (IndexError, ValueError):
        w, l_ = 0.4, 0.3
    lv, rules = [], []
    star = max([p for p in c["xi"] if p["pos"] != "G"], key=lambda p: p["xg90"] + p["xa90"], default=None)
    ctx = c["lines"]["context"]
    if "rotation risk" in ctx and c["ya"] + " have" in ctx and star and star["share"] > 0.8 and w > 0.5:
        lv.append({"do": "rest", "player": star["name"]})
    elif star:
        lv.append({"do": "feature", "player": star["name"]})
    if "concede corners" in " ".join(c["lines"]["staff"]):
        lv.append({"do": "set_pieces", "dir": "up"})
    if w >= 0.55:
        rules.append({"if": "leading", "min": 75, "do": "low_block" if persona == "grok" else "keep_ball"})
        rules.append({"if": "trailing", "min": 65, "do": "push"})
    elif l_ >= 0.45:
        lv.append({"do": "defend", "dir": "up"})
        if persona == "gork":
            lv.append({"do": "press", "dir": "up"})
        rules.append({"if": "trailing", "min": 60 if persona == "gork" else 70, "do": "all_out"})
        rules.append({"if": "leading", "min": 70, "do": "low_block"})
    else:
        if persona == "gork":
            lv.append({"do": "attack", "dir": "up"})
        rules.append({"if": "trailing", "min": 65, "do": "push"})
        rules.append({"if": "level", "min": 80, "do": "keep_ball" if persona == "grok" else "push"})
    rules.append({"if": "red_card", "min": 0, "do": "low_block"})
    return json.dumps({"levers": lv[:4] or [{"do": "ride_it_out"}], "rules": rules[:3], "why": "heuristic: facts only"})


# 2026-10-19: xAI grok-4.7 measured 51-95 s (median ~69 s) for a ~500-token brief; the old 60 s cap
# timed out 3 of 9 UCL coached games. Timeout comes from settings.json coach_timeout_s (default 180).
def _coach_timeout():
    try:
        return float(C.settings().get("coach_timeout_s") or 180)
    except Exception:                                   # noqa: BLE001
        return 180.0


RETRY_BACKOFF = (10, 30)          # seconds before the 2nd / 3rd try on a timeout or network error


def _post(url, body, headers, timeout=None):
    timeout = timeout or _coach_timeout()
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def call_model(spec, system, user):
    prov = spec.split(":")[0]
    if prov == "xai":
        key = C.env_key(*PR.PROVIDERS["grok"]["keys"])
        if not key:
            raise RuntimeError("xai: no API key")
        model = C.env_key("XAI_MODEL") or "grok-4.7"
        d = _post("https://api.x.ai/v1/chat/completions", {"model": model, "temperature": 0.2,
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                  "response_format": {"type": "json_object"}}, {"Authorization": f"Bearer {key}"})
        return d["choices"][0]["message"]["content"], model
    if prov == "anthropic":
        key = C.env_key(*PR.PROVIDERS["claude"]["keys"])
        if not key:
            raise RuntimeError("anthropic: key removed")
        model = C.env_key("ANTHROPIC_MODEL") or "claude-sonnet-4-5"
        d = _post("https://api.anthropic.com/v1/messages", {"model": model, "max_tokens": 600, "temperature": 0.2,
                  "system": system, "messages": [{"role": "user", "content": user}]},
                  {"x-api-key": key, "anthropic-version": "2023-06-01"})
        return "".join(b.get("text", "") for b in d.get("content") or [] if b.get("type") == "text"), model
    if prov == "openai":
        key = C.env_key(*PR.PROVIDERS["openai"]["keys"])
        if not key:
            raise RuntimeError("openai: key removed")
        model = C.env_key("OPENAI_MODEL") or "gpt-4o-mini"
        d = _post("https://api.openai.com/v1/chat/completions", {"model": model, "temperature": 0.2,
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                  "response_format": {"type": "json_object"}}, {"Authorization": f"Bearer {key}"})
        return d["choices"][0]["message"]["content"], model
    raise RuntimeError(f"unknown provider {prov}")


def _extract(text):
    t = str(text or "").strip()
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        return json.loads(t[i:j + 1])
    except ValueError:
        return None


def pregame(c, spec, persona):
    """One coach, one call (+1 repair). Never raises."""
    user, system = render(c), system_for(persona)
    res = {"side": c["side"], "club": c["ya"], "spec": spec, "persona": persona, "coach": PR.label(spec),
           "ok": False, "levers": [{"do": "ride_it_out"}], "rules": [], "why": None, "notes": [], "error": None,
           "brief": user, "brief_tokens": tokens(user), "system_tokens": tokens(system), "calls": []}
    prov = spec.split(":")[0]
    msg = user
    net_fail = 0
    for attempt in (1, 2, 3):
        if attempt == 3 and not net_fail:
            break                                    # 3rd try only after a timeout / network error
        t0 = time.time()
        try:
            if prov == "heuristic":
                text, model = heuristic_reply(c, persona), "heuristic"
            else:
                text, model = call_model(spec, system, msg)
        except Exception as e:                      # noqa: BLE001
            res["calls"].append({"attempt": attempt, "ok": False, "error": f"{type(e).__name__}",
                                 "seconds": round(time.time() - t0, 1)})
            res["error"] = f"{type(e).__name__}: {str(e)[:80]}"
            if "key" in str(e).lower():
                break
            net_fail += 1
            C.log(f"coach {c['ya']} {spec} try {attempt} {type(e).__name__} after {time.time() - t0:.0f}s", "coach.log")
            if attempt < 3:
                time.sleep(RETRY_BACKOFF[min(attempt - 1, len(RETRY_BACKOFF) - 1)])
            continue
        obj = _extract(text)
        val, notes = validate(obj, c["names"], c.get("shapes")) if obj is not None else (None, ["malformed JSON"])
        res["calls"].append({"attempt": attempt, "model": model, "ok": val is not None, "seconds": round(time.time() - t0, 1),
                             "reply": str(text)[:800]})
        if val:
            res.update(ok=True, error=None, notes=notes, **val)
            break
        res["notes"] += notes
        msg = user + "\n\nYOUR LAST REPLY WAS INVALID. Reply with ONLY the JSON object in the format above."
    if not res["ok"] and prov in ("anthropic", "openai"):
        C.log(f"coach {c['ya']} {spec} failed ({res['error']}) -> xai:{persona}", "coach.log")
        r2 = pregame(c, f"xai:{persona}", persona)
        r2["fallback"] = r2.get("fallback") or {"from": spec, "error": res["error"]}
        r2["coach"] = r2["coach"] if "fallback" in r2["coach"] else f"{r2['coach']} (fallback from {PR.label(spec)})"
        return r2
    if not res["ok"] and prov == "xai":
        C.log(f"coach {c['ya']} {spec} failed ({res['error']}) -> offline heuristic", "coach.log")
        r2 = pregame(c, f"heuristic:{persona}", persona)
        r2["fallback"] = {"from": spec, "error": res["error"], "calls": res["calls"]}
        r2["coach"] = f"{PR.label(spec)} (offline fallback)"     # never a silent substitute: shows on card + packet
        return r2
    return res


def coin_flip(rng=None):
    rng = rng or random.Random()
    return {"grok_side": "home" if rng.random() < 0.5 else "away"}


def coach_both(prep, sim, matchup=None, rng=None):
    """Coin flip -> providers -> both briefs -> replies. Returns dict for the packet."""
    sides = coin_flip(rng)
    matchup = matchup or PR.current()
    hs, as_, info = PR.specs(matchup, sides)
    out = {"sides": sides, "matchup": info, "home": None, "away": None}
    for side, spec in (("home", hs), ("away", as_)):
        persona = "gork" if spec.endswith("gork") else ("grok" if spec.endswith("grok") else
                                                        ("grok" if sides["grok_side"] == side else "gork"))
        c = brief_ctx(prep, side, sim, persona)
        out[side] = pregame(c, spec, persona)
    out["dials"] = {s: dials_from(out[s]["levers"]) for s in ("home", "away")}
    out["rules"] = {s: out[s]["rules"] for s in ("home", "away")}
    C.append_jsonl(C.LOGS / "coach_sides.jsonl", {
        "ts": C.now_et().isoformat(), "league": prep["league"], "home": prep["home"]["club"], "away": prep["away"]["club"],
        "grok_side": sides["grok_side"], "matchup": info.get("matchup_used"), "fallback": info.get("fallback"),
        "home_coach": out["home"]["coach"], "away_coach": out["away"]["coach"],
        "home_spec": out["home"]["spec"], "away_spec": out["away"]["spec"],
        "home_levers": [describe(x) for x in out["home"]["levers"]], "away_levers": [describe(x) for x in out["away"]["levers"]]})
    return out
