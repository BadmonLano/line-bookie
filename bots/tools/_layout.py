"""Shared path layout for the Line Bookie agent tools (lane_run).

Repo root = WORKSPACE_DIR (environment or bots/.env), else the folder above bots/.
  inbox      <root>/inbox                  sub-bot findings (security_warden, code_tuner, agent_anomaly)
  results    <root>/inbox_results          done / failed after a lane handles a packet
  logs       <root>/bots/bot_logs          sub-bot logs, ack + anomaly buses, inbox_cron_audit.log
  relay      <root>/bots/json_relay
  lb_inbox   <root>/bots/line bookie/comms/inbox    Line Bookie's own packets (read through the betting-machine skill)
  lb_pending <root>/bots/line bookie/comms/pending  tickets waiting for the OWNER's typed confirmation
"""
import os
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
BOTS = os.path.dirname(TOOLS)
sys.path.insert(0, os.path.join(BOTS, "sub-bots"))


def layout():
    import _lb_layout as LAY
    return {"kind": "drop", "root": LAY.ROOT, "relay": LAY.JSON_RELAY, "logs": LAY.BOT_LOGS, "inbox": LAY.INBOX,
            "results": os.path.join(LAY.ROOT, "inbox_results"),
            "audit": os.path.join(LAY.BOT_LOGS, "inbox_cron_audit.log"),
            "lb_inbox": os.path.join(LAY.LB_DIR, "comms", "inbox"), "lb_pending": LAY.LB_PENDING}
