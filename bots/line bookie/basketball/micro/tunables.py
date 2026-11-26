# -*- coding: utf-8 -*-
r"""
tunables.py - the ONE place engine knobs live for autopsy-driven tuning (2026-10-17).

basketball\config\tunables.json (BB_TUNABLES = other path) holds every knob the tuner may touch,
each with a hard min/max and a max step per change. apply() is called once when jgame is
imported and pushes the values into the engine modules. An explicit KALSHI_* env var for the
same knob still wins (tests / manual experiments). Only micro\tune.py writes the file.
Never covers overrides.json or roster data.
"""
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILE = Path(os.environ.get("BB_TUNABLES") or (HERE.parent / "config" / "tunables.json"))
ENV_WINS = {"bonus_ft_carve": "KALSHI_BONUS_CARVE"}
APPLIED = {}


def load(path=None):
    try:
        return json.loads(Path(path or FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"knobs": {}}


def values(blob=None):
    blob = blob or load()
    return {k: float(v["value"]) for k, v in (blob.get("knobs") or {}).items() if v.get("value") is not None}


def apply():
    """Push the file's values into the modules. Never raises."""
    try:
        v = values()
    except Exception:                                # noqa: BLE001
        return {}
    done = {}
    try:
        import oncourt as OC
        if "k_scale" in v and not getattr(OC, "_K_SCALED", False):
            OC.K_EMPIRICAL *= v["k_scale"]; OC._K_SCALED = True; done["k_scale"] = v["k_scale"]
        import jgame as J
        if "home_court_pts" in v:
            J.HOME_COURT_PTS = v["home_court_pts"]; done["home_court_pts"] = v["home_court_pts"]
        if "bonus_ft_carve" in v and not os.environ.get(ENV_WINS["bonus_ft_carve"]):
            J.BONUS_FT_CARVE = v["bonus_ft_carve"]; done["bonus_ft_carve"] = v["bonus_ft_carve"]
        import fatigue as FAT
        if "fatigue_scale" in v:
            FAT.SCALE = v["fatigue_scale"]; done["fatigue_scale"] = v["fatigue_scale"]
        import style as STY
        if "style_scale" in v:
            STY.SCALE = v["style_scale"]; done["style_scale"] = v["style_scale"]
        import roster_adjust as RA
        if "role_weight" in v:
            RA.ROLE_W_MAX = v["role_weight"]; done["role_weight"] = v["role_weight"]
    except Exception:                                # noqa: BLE001
        pass
    APPLIED.update(done)
    return done
