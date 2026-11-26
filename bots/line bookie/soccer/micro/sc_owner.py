# -*- coding: utf-8 -*-
r"""
sc_owner.py - one current club per player (2026-10-18, Phase 4d).

Root cause this fixes: sc_squad.build() (Phase 4b) ADDS every player seen in a club's matchday squad
this season when he is missing from the club's ESPN roster. A player who featured for club A in
August and then moved (permanent or loan) to club B is on B's ESPN roster AND keeps being re-added to
A from A's old matchday squads (e.g. Arijon Ibrahimovic: Bayern Aug squads -> on loan at Augsburg;
Enzo Fernandez: Chelsea squads -> Man City roster). Stale light-tier rosters (a relegated club pulled
under its old league slug, e.g. Wolfsburg via ger.1) add a second source of double listings.

  audit(verify=True)   index every club's current squad (all tiers: 6 leagues, europe, cups); every
                       player id in >1 club, and (verify) every player whose ESPN current team
                       (core API athlete.defaultTeam, cached 7 days) is not the club holding him
  enforce()            resolve each player to exactly one club and rewrite squad_current.json:
                         1) ESPN current team, if it is one of our clubs -> owner; else, if he was in one
                            of our clubs' matchday squads in the last 120 days -> that club (loans / B-team
                            call-ups where ESPN keeps the parent); else removed from all of ours
                         2) no ESPN answer: latest matchday appearance (summaries we hold)
                         3) then ESPN roster entry over a matchday-squad add, full tier over light
                       writes _shared/player_owner.json (the load-time guard in sc_model reads it)
  guards               sc_squad.build skips adds/keeps owned elsewhere; sc_model._load_club filters every
                       squad through player_owner.json; sc_updater re-runs enforce after squads/mdsquads/europe
  guard_ok()           -> (ok, n_dups) on the effective (filtered) squads

    python sc_owner.py audit [noverify] | enforce | guard
"""
import json
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

CORE = "https://sports.core.api.espn.com/v2/sports/soccer/athletes/{}"
CACHE = C.SHARED / "player_team_cache.json"
OWNER = C.SHARED / "player_owner.json"
TTL_DAYS = 7
THREADS = 6


def _squad(lg, club):
    f = C.DATA / lg / club / "squad_current.json"
    sc = C.read_json(f, None)
    if sc and sc.get("squad") is not None:
        return sc["squad"], True
    return (C.read_json(C.DATA / lg / club / "team.json", {}) or {}).get("squad") or [], False


def index(effective=False):
    """player key -> [(league, club, entry)], club team ids, team id -> (league, club).
    effective=True applies the load-time owner filter, i.e. the squads the model actually uses."""
    own = defaultdict(list)
    tid = {}
    for lg in C.club_leagues():
        for club in C.clubs(lg):
            tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
            if tj.get("espn_team_id"):
                tid[str(tj["espn_team_id"])] = (lg, club)
            sq, _ = _squad(lg, club)
            for p in sq:
                k = str(p.get("espn_player_id") or "") or "name:" + C.norm(p.get("name"))
                if effective and p.get("espn_player_id"):
                    o = owner_of(k)
                    if o and o != (lg, club):
                        continue
                own[k].append((lg, club, p))
    return own, tid


def _src(p):
    return "matchday" if p.get("added_from") else "roster"


def espn_team(pids, refresh=False):
    """player id -> ESPN current team id (athlete.defaultTeam), cached TTL_DAYS."""
    cache = C.read_json(CACHE, {}) or {}
    now = C.now_et()
    todo = [p for p in pids if p and not p.startswith("name:") and (refresh or p not in cache
            or (now - (C.to_et(cache[p].get("t")) or now)).days >= TTL_DAYS)]

    def one(pid):
        for i in range(2):
            try:
                d = C.get_json(CORE.format(pid))
                ref = ((d.get("defaultTeam") or {}).get("$ref") or "")
                t = ref.split("/teams/")[1].split("?")[0] if "/teams/" in ref else None
                return pid, {"team": t, "name": d.get("displayName"), "t": now.isoformat()}
            except Exception:                           # noqa: BLE001
                time.sleep(0.5)
        return pid, None

    if todo:
        with ThreadPoolExecutor(THREADS) as ex:
            for pid, v in ex.map(one, todo):
                if v:
                    cache[pid] = v
        C.write_json(CACHE, cache, indent=None)
    return {p: (cache.get(p) or {}).get("team") for p in pids}


def _last_seen():
    """player id -> {team id: last matchday date} from every summaries file we hold."""
    import sc_squad as Q
    out = defaultdict(dict)
    for lg in C.LEAGUE_ORDER:
        for s in Q.seasons(lg):
            for rec in Q.load_summaries(lg, s).values():
                for side in ("home", "away"):
                    t = rec.get(side)
                    if not t:
                        continue
                    for p in t["players"]:
                        k = str(p.get("id") or "")
                        if k and (rec.get("date") or "") > out[k].get(t["id"], ""):
                            out[k][t["id"]] = rec.get("date") or ""
    return out


def audit(verify=True, effective=True):
    own, tid = index(effective)
    dups = {k: v for k, v in own.items() if len({(a, b) for a, b, _ in v}) > 1}
    out = {"players": len(own), "clubs": len(tid), "multi_club": len(dups), "by_tiers": defaultdict(int), "examples": []}
    for k, v in dups.items():
        out["by_tiers"][" + ".join(sorted({x[0] for x in v}))] += 1
    out["examples"] = [f"{v[0][2].get('name')}: " + ", ".join(f"{lg}/{c} ({_src(p)})" for lg, c, p in v) for v in list(dups.values())[:12]]
    if verify:
        et = espn_team(list(own))
        mism, unknown = [], 0
        for k, v in own.items():
            t = et.get(k)
            if t is None:
                unknown += 1
                continue
            for lg, club, p in v:
                ctid = next((i for i, lc in tid.items() if lc == (lg, club)), None)
                if ctid and t != ctid:
                    mism.append((k, lg, club, p.get("name"), t, tid.get(t)))
        out["espn_mismatch"] = len(mism)
        out["espn_mismatch_players"] = len({m[0] for m in mism})
        out["espn_unknown"] = unknown
        out["mismatch_examples"] = [f"{m[3]} held by {m[1]}/{m[2]}, ESPN team {m[4]} ({'/'.join(m[5]) if m[5] else 'not a club we hold'})" for m in mism[:15]]
    out["by_tiers"] = dict(out["by_tiers"])
    return out


def enforce(verify=True):
    """Resolve every player to one club; rewrite squad_current.json for touched clubs."""
    own, tid = index()
    et = espn_team(list(own)) if verify else {}
    seen = _last_seen()
    cutoff = (C.now_et() - __import__("datetime").timedelta(days=120)).date().isoformat()
    full = set(C.LEAGUE_ORDER)
    club_tid = {lc: t for t, lc in tid.items()}
    remove = defaultdict(list)          # (lg, club) -> [(key, why)]
    owner = {}
    for k, v in own.items():
        claim = {(lg, club): p for lg, club, p in v}
        t = et.get(k)
        win = None
        last = seen.get(k, {})
        # playing for one of our claimants recently (last 120 days) - covers loans, where ESPN's default team can
        # stay the parent club
        recent = sorted((d, club_tid.get(lc), lc) for lc in claim for d in [last.get(club_tid.get(lc), "")] if d >= cutoff)
        if t:
            if t in tid and tid[t] in claim:
                win, why = tid[t], "ESPN current team"
            elif recent:
                win, why = recent[-1][2], f"ESPN default team {t} but playing here (latest matchday squad {recent[-1][0]})"
            elif t in tid:
                win, why = None, f"ESPN current team is {tid[t][0]}/{tid[t][1]} (not listed there)"
            else:
                win, why = None, f"ESPN current team {t} is not a club we hold"
        else:
            if len(claim) == 1:
                win, why = next(iter(claim)), "single club"
            else:
                ranked = sorted(claim, key=lambda lc: (last.get(club_tid.get(lc), ""), _src(claim[lc]) == "roster", lc[0] in full),
                                reverse=True)
                win, why = ranked[0], "latest matchday appearance / roster over matchday add"
        for lc in claim:
            if lc != win:
                remove[lc].append((k, (f"owned by {win[0]}/{win[1]} ({why})" if win else why)))
        if win:
            owner[k] = {"league": win[0], "club": win[1], "team_id": club_tid.get(win), "why": why}
        elif not k.startswith("name:"):
            owner[k] = {"league": "_external", "club": str(t), "team_id": t, "why": why}
    touched = 0
    for (lg, club), rows in remove.items():
        sq, has_cur = _squad(lg, club)
        if not has_cur:                 # light tier on team.json: leave the file (it refreshes); the owner map +
            touched += 1                # load-time filter remove the player
            continue
        drop = {k for k, _ in rows}
        why = dict(rows)
        keep = [p for p in sq if (str(p.get("espn_player_id") or "") or "name:" + C.norm(p.get("name"))) not in drop]
        f = C.DATA / lg / club / "squad_current.json"
        sc = C.read_json(f, None) or {"built": C.now_et().isoformat(), "source": "ESPN roster (light tier)", "dropped": [], "added": []}
        sc["squad"] = keep
        sc["dropped"] = (sc.get("dropped") or []) + [{"name": p.get("name"), "id": str(p.get("espn_player_id") or ""), "pos": p.get("position"),
                                                      "why": why[str(p.get("espn_player_id") or "") or "name:" + C.norm(p.get("name"))]}
                                                     for p in sq if (str(p.get("espn_player_id") or "") or "name:" + C.norm(p.get("name"))) in drop]
        sc["owner_enforced"] = C.now_et().isoformat()
        C.write_json(f, sc)
        touched += 1
    C.write_json(OWNER, {"built": C.now_et().isoformat(), "players": owner}, indent=None)
    return {"removed": sum(len(v) for v in remove.values()), "clubs_touched": touched, "owners": len(owner)}


_OWN = {"mt": None, "players": {}}


def owner_of(pid):
    """Load-time guard: -> (league, club) that owns this player id, or None (unknown)."""
    try:
        mt = OWNER.stat().st_mtime
    except OSError:
        return None
    if _OWN["mt"] != mt:
        _OWN["players"] = (C.read_json(OWNER, {}) or {}).get("players") or {}
        _OWN["mt"] = mt
    o = _OWN["players"].get(str(pid))
    return (o["league"], o["club"]) if o else None


def blocks_add(pid, league, club):
    """sc_squad.build guard: refuse a matchday add when the owner map gives the player to another club."""
    o = owner_of(pid)
    return bool(o) and o != (league, club)


def filter_squad(league, club, squad):
    """Load-time guard: drop players owned by another club (player_owner.json); unknown ids pass."""
    out, gone = [], []
    for p in squad or []:
        o = owner_of(p.get("espn_player_id")) if p.get("espn_player_id") else None
        (gone if o and o != (league, club) else out).append(p)
    if gone:
        C.log(f"owner_guard {league}/{club}: blocked {len(gone)} players owned elsewhere: " + ", ".join(str(p.get("name")) for p in gone[:5]), "owner_guard.log")
    return out


def guard_ok():
    own, _ = index(effective=True)
    n = sum(1 for v in own.values() if len({(a, b) for a, b, _ in v}) > 1)
    return n == 0, n


def main(argv):
    cmd = argv[0] if argv else "audit"
    if cmd == "audit":
        print(json.dumps(audit(verify="noverify" not in argv), indent=1, ensure_ascii=False))
    elif cmd == "guard":
        print(guard_ok())
    elif cmd == "enforce":
        print(enforce(verify="noverify" not in argv))
        print(json.dumps(audit(verify=False), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
