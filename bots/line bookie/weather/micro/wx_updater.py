#!/usr/bin/env python3
r"""wx_updater.py - the weather sector's own updater (separate from soccer/basketball updaters).
Run by Windows Task Scheduler (tasks 'LineBookie Weather Ensemble' and 'LineBookie Weather Daily'), no bot restarts needed.
    python wx_updater.py saver     # ensemble snapshot (scheduled 01:30, 07:30, 13:30, 19:30 local, after the 00/06/12/18z runs post)
    python wx_updater.py daily     # incremental collectors: CLI, forecasts, NBM, ASOS, Kalshi settled + candles (09:45 local)
    python wx_updater.py paper     # PAPER log (no orders): decisions due in the last 60 min + grade settled rows (every 15 min)
    python wx_updater.py live      # (gated by the ONE switch) wx_packets.due(): slate/game_package/packet_update/autopsy -> comms\inbox, then
                                   # LIVE paper packets for net slots -> weather\packets\bets (local only, delivery to the agent forced OFF; every 15 min)
    python wx_updater.py cleanup   # prune hourly ensemble blobs older than 180 days (daily member highs/lows kept forever)
    python wx_updater.py status    # last runs
Writes logs\updater_status.json."""
import json, sys, traceback
from datetime import datetime
from wx_common import LOGS, log

STATUS = LOGS / "updater_status.json"


def _status(job, ok, note=""):
    s = json.loads(STATUS.read_text()) if STATUS.exists() else {}
    s[job] = {"at": datetime.now().isoformat(timespec="seconds"), "ok": ok, "note": note[:300]}
    STATUS.write_text(json.dumps(s, indent=1))


def main(a):
    job = a[0] if a else "status"
    if job == "status":
        print(STATUS.read_text() if STATUS.exists() else "{}")
        return 0
    try:
        if job == "saver":
            import wx_ensemble_saver
            saved = wx_ensemble_saver.snapshot()
            _status("saver", True, saved)
        elif job == "paper":
            import wx_paper, argparse
            a = argparse.Namespace(force=False, st=None, dec=None)
            n = wx_paper.do_log(a)
            if datetime.now().minute < 15:   # grade once an hour
                wx_paper.do_grade(a)
            _status("paper", True, f"rows {n}")
        elif job == "live":
            import io, contextlib, wx_live, wx_packets
            on, _t = wx_packets.switch_on()
            if not on:      # 2026-10-28 owner: ONE switch for everything (bookie_tunables cadence_enabled + lane_weather)
                _status("live", True, "switch off: idle"); _status("packets", True, "switch off: idle")
                return 0
            try:            # parity packets (slate / game_package / packet_update / autopsy) -> comms\inbox at their slots
                msgs = wx_packets.due()
                log(" | ".join(msgs), "wx_packets")
                _status("packets", True, " | ".join(msgs)[:300])
            except Exception as e:
                log(f"packets failed: {e}\n{traceback.format_exc()}", "wx_packets")
                _status("packets", False, str(e))
            C = wx_live.cfg()
            # 2026-10-28 owner: weather on for full test; delivery follows wx_live_config.json deliver_inbox (was hard-locked False)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                wx_live.net_pass(C, False)
            out = buf.getvalue().strip()
            if out:
                log(out, "wx_live")
            _status("live", True, out.replace("\n", " | ") or "no slot due")
        elif job == "cleanup":
            import wx_ensemble_saver
            note = wx_ensemble_saver.prune()
            _status("cleanup", True, note)
        elif job == "daily":
            import wx_collect
            sys.argv = ["wx_collect.py", "all"]
            wx_collect.main()
            import wx_ensemble_saver
            note = wx_ensemble_saver.prune()
            _status("daily", True, note)
        else:
            print("jobs: saver | daily | status")
            return 2
        return 0
    except Exception as e:
        log(f"updater {job} failed: {e}\n{traceback.format_exc()}", "updater")
        _status(job, False, str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
