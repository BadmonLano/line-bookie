#!/usr/bin/env python3
r"""
nba_refresh.py - stats.nba.com enrichment for CURRENT-ROSTER players only.

Reuses team_tracker's fetchers (advanced, synergy offense/defense, shooting zones +
catch-shoot/pull-up, clutch) but, unlike team_tracker's passes, it:
  * writes ONLY files with on_current_roster == True (season_only stubs / departed files
    are never opened for writing, so historical backtests keep their exact inputs)
  * takes the season explicitly (default: the last completed season), because in
    October team_tracker's _current_nba_season() flips to a season with no games yet
  * default --fill-missing: only fills blocks a player is missing; --overwrite refreshes all

stats.nba.com blocks datacenter IPs - run this from the owner's PC.

    python nba_refresh.py                       # season = last completed, fill missing
    python nba_refresh.py --season 2025-26 --overwrite
    python nba_refresh.py --dry                 # count what would change, write nothing
    python nba_refresh.py --season 2024-25 --match-avg-season
        # only players whose basic averages ARE from that season (missed 2025-26 injured:
        # Haliburton, Lillard, Kyrie, ...) - fills their advanced/synergy/zones from the
        # same season their averages come from, never mixes seasons
    python nba_refresh.py --tendencies-only
        # note_card.tendencies from the stored Synergy play types (no network): each
        # player's play-type frequency + PPP + percentile, most frequent first. The sim
        # reads play_types directly (oncourt.play_shooters); this is the readable card.
"""
import asyncio
import sys
from datetime import datetime, timezone

import team_tracker as T


def _last_completed_season() -> str:
    now = datetime.now(timezone.utc)
    # a season labelled by start year Y runs Oct(Y)->Jun(Y+1); "completed" = ended by July
    start = now.year - 1 if now.month >= 7 else now.year - 2
    return f"{start}-{str(start + 1)[-2:]}"


def _arg(flag, default=None):
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return default


def build_tendencies(note):
    """note_card.play_types -> note_card.tendencies (list, most frequent first)."""
    pt = note.get("play_types") or {}
    rows = []
    for t, v in pt.items():
        f = v.get("poss_pct")
        if f is None:
            continue
        rows.append({"play_type": t, "freq": round(float(f), 3), "ppp": v.get("ppp"),
                     "percentile": v.get("percentile"), "poss_pg": v.get("poss")})
    rows.sort(key=lambda r: -r["freq"])
    return rows


def tendencies_only(dry=False) -> int:
    teams = T.load_teams_config()
    n = w = 0
    for tk, meta in teams.items():
        pdir = T.team_dir(meta["folder"]) / "players"
        for pf in sorted(pdir.glob("*.json")):
            p = T._load_json(pf, default={})
            if not p.get("on_current_roster"):
                continue
            note = p.get("note_card") or {}
            rows = build_tendencies(note)
            if not rows:
                continue
            n += 1
            if note.get("tendencies") == rows:
                continue
            note["tendencies"] = rows          # stays a list (team_tracker's shape)
            note["tendencies_source"] = f"nba_synergy_play_types {note.get('synergy_season') or ''}".strip()
            note["tendencies_built_at"] = T._now_iso()
            p["note_card"] = note
            if not dry:
                T._save_json(pf, p)
                w += 1
    T._log(f"tendencies: {n} current-roster players with Synergy play types, {w} files written")
    return 0


async def main() -> int:
    if "--tendencies-only" in sys.argv:
        return tendencies_only(dry="--dry" in sys.argv)
    season = _arg("--season", _last_completed_season())
    overwrite = "--overwrite" in sys.argv
    dry = "--dry" in sys.argv
    match_avg = "--match-avg-season" in sys.argv
    T._log(f"nba_refresh: season {season}  mode {'overwrite' if overwrite else 'fill-missing'}"
           f"{'  DRY' if dry else ''}  (current-roster files only)")

    adv = await T.fetch_player_advanced(season) or {}
    off = await T.fetch_synergy("offensive", T.SYNERGY_OFFENSIVE_TYPES, season)
    deff = await T.fetch_synergy("defensive", T.SYNERGY_DEFENSIVE_TYPES, season)
    zones = await T.fetch_player_shot_zones(season) or {}
    types = await T.fetch_player_shot_types(season) or {}
    clutch = await T.fetch_player_clutch(season) or {}
    off_idx, def_idx = off.get("index") or {}, deff.get("index") or {}
    T._log(f"sources: advanced {len(adv)}, synergy off {len(off_idx)} / def {len(def_idx)}, "
           f"zones {len(zones)}, shot-types {len(types)}, clutch {len(clutch)}")
    if not any((adv, off_idx, def_idx, zones, types, clutch)):
        T._log("nba_refresh: no data at all (throttled/blocked?) - nothing written")
        return 1

    teams = T.load_teams_config()
    counts = {"current": 0, "skipped_not_current": 0, "advanced": 0, "synergy_off": 0,
              "synergy_def": 0, "shooting": 0, "clutch": 0, "files_written": 0}
    still_missing = []
    now = T._now_iso()
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        pdir = T.team_dir(meta["folder"]) / "players"
        if not pdir.exists():
            continue
        for pf in sorted(pdir.glob("*.json")):
            p = T._load_json(pf, default={})
            name = p.get("name") or ""
            if not name:
                continue
            if not p.get("on_current_roster"):
                counts["skipped_not_current"] += 1
                continue                        # never written
            if match_avg and (p.get("season_stats") or {}).get("season_display") != season:
                continue
            counts["current"] += 1
            key = T._norm_name(name)
            ss = p.setdefault("season_stats", {})
            note = p.setdefault("note_card", {})
            changed = False

            hit = adv.get(key)
            if hit and (overwrite or (ss.get("advanced") or {}).get("usg_pct") is None):
                ss["advanced"] = {k: hit.get(k) for k in (
                    "usg_pct", "ts_pct", "efg_pct", "ast_pct", "reb_pct", "oreb_pct",
                    "dreb_pct", "tov_pct", "pie", "off_rating", "def_rating", "net_rating", "pace")}
                ss["advanced_season"] = season
                if not p.get("nba_player_id") and hit.get("player_id"):
                    p["nba_player_id"] = hit["player_id"]
                p["advanced_last_updated"] = now
                counts["advanced"] += 1; changed = True

            oh, dh = off_idx.get(key), def_idx.get(key)
            if oh and (overwrite or not note.get("play_types")):
                note["play_types"] = oh["play_types"]
                note["primary_playtypes"] = T._primary_playtypes(oh["play_types"])
                counts["synergy_off"] += 1; changed = True
            if dh and (overwrite or not note.get("defense_play_types")):
                note["defense_play_types"] = dh["play_types"]
                note["primary_defense"] = T._primary_playtypes(dh["play_types"])
                counts["synergy_def"] += 1; changed = True
            if oh or dh:
                if changed:
                    note["synergy_season"] = season
                    p["synergy_last_updated"] = now
                    if not p.get("nba_player_id"):
                        p["nba_player_id"] = (oh or dh)["player_id"]

            z, t = zones.get(key), types.get(key)
            if (z or t) and (overwrite or not (ss.get("shooting") or {}).get("zones")):
                ss["shooting"] = {"zones": (z or {}).get("zones"),
                                  "catch_shoot": (t or {}).get("catch_shoot"),
                                  "pull_up": (t or {}).get("pull_up"),
                                  "season": season}
                p["shooting_last_updated"] = now
                counts["shooting"] += 1; changed = True

            c = clutch.get(key)
            if c and (overwrite or not ss.get("clutch")):
                ss["clutch"] = c
                p["clutch_last_updated"] = now
                counts["clutch"] += 1; changed = True

            if (ss.get("advanced") or {}).get("usg_pct") is None:
                still_missing.append(f"{meta['folder']}/{p.get('slug') or name}")
            if changed and not dry:
                T._save_json(pf, p)
                counts["files_written"] += 1
    T._log("nba_refresh done: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    T._log(f"current-roster players still without NBA advanced ({len(still_missing)}): "
           "no 2025-26 NBA minutes (rookies / two-ways / overseas) - see rookie_estimates.py")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
