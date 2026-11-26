#!/usr/bin/env python3
r"""line_bookie.py - Line Bookie canonical application file.

One bot file for non-sim app logic: UI, headless cadence, orchestration, autopsy,
proposals, risk, order intake, notification, and adoption. Sport sim engines stay
in basketball/, soccer/, and weather/. The Kalshi client stays a vendor library.
Path helpers live in this file. Credentials are never bundled here; keys
are read by name from the neighboring bots/.env (or env vars) when a live call
needs them.

    python line_bookie.py                 interactive UI
    python line_bookie.py --headless      same-window supervisor + cadence loop
    python line_bookie.py --help          help (does not start the loop)
    python line_bookie.py --plan          cadence plan for today (no loop)
    python line_bookie.py --status        lock / execution / sectors (no loop)
    python line_bookie.py --stop          request graceful stop of a running loop
    python line_bookie.py --smoke         read-only UI smoke; orders locked
    python line_bookie.py --once          one cadence tick (legacy; no daemon)
    python line_bookie.py card submit <json>  box-score PNG pipeline (no loop)
    python line_bookie.py card drain          comms\\cards\\inbox (no loop)
    python line_bookie.py autopsy|cadence|chair-gateway|coach|paths|order-intake|...

Importing this module does not start the scheduler, place orders, or open a UI.
    python line_bookie.py confirm               list the tickets waiting for your yes/no
    python line_bookie.py confirm <id> --yes    approve ONE ticket (the owner said yes); it is re-checked, then sent once
    python line_bookie.py confirm <id> --no     deny it (same as: python line_bookie.py deny <id>)

PUBLIC BUILD: nothing is written to Kalshi without the owner's yes for that specific ticket. The agent suggests
(box score, legs, combos, stake, prices), shows the ticket to the owner in chat and asks "Place this bet? yes/no".
A yes is recorded with `confirm <id> --yes` (kalshi_client/confirm.py). The scheduler, order intake, the chair,
retries and boot recovery can only park tickets in comms\\pending, where they expire after pending_expiry_min.
agent_execution_enabled (config\\bookie_tunables.json,
default true) is a kill switch on top: false refuses even a ticket you approved. The scheduler (cadence_enabled) and
the coached game (coach_mode_enabled, coach_provider auto) ship ON; your only manual step is confirm / deny per ticket.
"""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


# =============================================================================
# SECTION paths  (folded from paths.py)
# =============================================================================
r"""
paths.py - Line Bookie: ONE place that knows where everything lives.
(formerly kalshi_paths.py; kalshi_paths.py shims re-export this so old imports keep working)

LAYOUT  (root = the "line bookie" folder; found by line_bookie.py sitting in it)
  line_bookie.py         major bot (routes to the sector sub bots)
  assets\, kalshi_client\ (future shared order client)
  logs\                  router-level log only (line_bookie.log)
  _archive\              dead code: og_kalshi\ (retired kalshi_bot.py + tools), to_delete\, ...
  <sector>\              basketball\ soccer\ weather\ - each one self-contained:
      <sector>.py        sector sub bot
      micro\             micro sub bots (every helper .py, flat)
      data\              basketball: teams\<team>\ + backtest\ narratives\ odds\ referees\ series\
                         soccer:     <league>\<club>\
      packets\ cache\ logs\ diag\ _archive\

THE TWO PILES
  LINE-BOOKIE-OWNED  under the root. Safe to move/recreate.
  SHARED BUS         outside, never relocate: bots\.env, bots\json_relay, inbox\ (repo root),
                     inbox_results, bots\bot_logs, bots\tuner, bots\flow_cycle_site\data.

OVERRIDES (env): KALSHI_ROOT, KALSHI_WORKSPACE, KALSHI_BOT_LOGS, KALSHI_JSON_RELAY,
                 KALSHI_INBOX, KALSHI_INBOX_RESULTS, KALSHI_TUNER_DIR, KALSHI_FLOW_DATA

    python paths.py            # print the resolved map
    python paths.py --init     # create every owned dir (never overwrites)
    python paths.py --check    # exit 1 if anything required is missing
"""

import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
SECTORS = ("basketball", "soccer", "weather")   # crypto archived 2026-10-28 -> _archive\crypto_shelved_20261028
_SUBS = ("micro", "data", "packets", "cache", "logs", "diag", "_archive")


def _looks_like_root(p: Path) -> bool:
    """Root marker = the major bot + this path map. Does NOT depend on any data folder,
    so moving data can never make root detection silently fall through."""
    try:
        return (p / "line_bookie.py").is_file()
    except OSError:
        return False


def find_root(start: Path = None) -> Path:
    """KALSHI_ROOT env, else this file's folder or the first parent holding line_bookie.py."""
    env = os.environ.get("KALSHI_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    start = (start or _HERE).resolve()
    for c in [start, *list(start.parents)[:4]]:
        if _looks_like_root(c):
            return c
    return start


def _env_dir(name: str, default: Path) -> Path:
    v = os.environ.get(name)
    return Path(v).expanduser().resolve() if v else default


class _Sector:
    """<root>\\<name>\\{<name>.py, micro, data, packets, cache, logs, diag, _archive}"""
    def __init__(self, root: Path, name: str):
        self.name = name
        self.dir = root / name
        self.entry = self.dir / f"{name}.py"
        for s in _SUBS:
            setattr(self, s.lstrip("_"), self.dir / s)

    def dirs(self):
        return [self.dir] + [getattr(self, s.lstrip("_")) for s in _SUBS]


class _Paths:
    def __init__(self, root: Path = None):
        self.root = (root or find_root()).resolve()

        ws_guess = self.root
        for p in [self.root, *self.root.parents]:
            # public repo layout: <repo>/bots/line bookie/line_bookie.py and <repo>/bots/.env
            if (p / "bots").is_dir() and ((p / "inbox").is_dir() or (p / "bots" / self.root.name).resolve() == self.root):
                ws_guess = p
                break
        else:
            for p in self.root.parents:
                if p.name.lower() == "workspace":
                    ws_guess = p
                    break
        self.workspace = _env_dir("KALSHI_WORKSPACE", ws_guess)
        self.bots_dir = self.workspace / "bots"
        self.env_file = self.bots_dir / ".env"          # .env stays in bots\ (never moved)

        # ── LINE-BOOKIE-OWNED: shared at the root ────────────────────────────
        self.assets = self.root / "assets"
        self.kalshi_client = self.root / "kalshi_client"
        self.archive = self.root / "_archive"
        self.shared = self.root / "shared"               # 2026-10-31 sport-agnostic modules (lb_weather, ...)
        self.sub_bots = self.root / "sub_bots"           # 2026-10-31 bookie helper modules (tg_notify, slips, ...)
        self.logs = _env_dir("KALSHI_BOT_LOGS", self.root / "logs")   # router log only

        # ── sectors ──────────────────────────────────────────────────────────
        self.sectors = {n: _Sector(self.root, n) for n in SECTORS}
        bb = self.basketball = self.sectors["basketball"]
        sc = self.soccer_sector = self.sectors["soccer"]
        self.weather = self.sectors["weather"]

        # basketball (names kept so every existing import keeps working)
        self.bb_micro = bb.micro
        self.bb_data = bb.data                           # was <root>\data (KALSHI_DIR)
        self.bb_logs = bb.logs
        self.bb_diag = bb.diag
        self.bb_packets = bb.packets
        self.bb_cache = bb.cache
        self.sports_basketball = bb.data / "teams"       # was <root>\data\basketball
        self.teams_config = self.sports_basketball / "_TEAMS_CONFIG.json"
        self.matchups = self.sports_basketball / "_matchups"
        self.backtest = bb.data / "backtest"
        self.referees = bb.data / "referees"
        self.narratives = bb.data / "narratives"
        self.series = bb.data / "series"
        self.odds = bb.data / "odds"
        self.packets_basketball = bb.packets
        self.brain2_cache = bb.cache / "brain2"
        # soccer
        self.soccer = sc.data                            # <league>\<club>\  (soccer_sim ROOT)

        # compat aliases (old flat layout names) - all point at basketball now
        self.data = self.bb_data
        self.sports = self.bb_data
        self.diag = self.bb_diag
        self.cache = self.bb_cache
        self.packets = self.bb_packets
        self.lanes = self.root                           # sectors live at the root now
        self.lane_basketball = bb.dir
        self.lane_soccer = sc.dir
        self.lane_weather = self.weather.dir

        # ── SHARED BUS (outside; do NOT relocate) ────────────────────────────
        self.tuner = _env_dir("KALSHI_TUNER_DIR", self.bots_dir / "tuner")
        self.json_relay = _env_dir("KALSHI_JSON_RELAY", self.bots_dir / "json_relay")
        # -- Line Bookie's OWN comms lanes (2026-10-26, config\comms.json)
        self.comms = self.root / "comms"
        self.comms_inbox = self.comms / "inbox"          # bot -> agent packets
        self.comms_orders = self.comms / "orders"        # agent -> bot order requests
        self.comms_done = self.comms / "done"            # done\packets, done\orders, done\failed
        self.comms_relay = self.comms / "relay"          # receipts + events (agent, phone app, other bots)
        self.legacy_inbox = self.workspace / "inbox"     # old shared inbox (legacy order read only)
        self.legacy_orders = self.legacy_inbox / "bookie_orders"
        self.inbox = _env_dir("KALSHI_INBOX", self.comms_inbox)
        self.inbox_results = _env_dir("KALSHI_INBOX_RESULTS", self.comms_done)
        self.inbox_done = self.inbox_results / "packets"
        self.inbox_failed = self.inbox_results / "failed"
        self.shared_logs = self.bots_dir / "bot_logs"
        self.flow_data = _env_dir("KALSHI_FLOW_DATA", self.bots_dir / "flow_cycle_site" / "data")

        self.poly_implied_probs = self.shared_logs / "polymarket_implied_probabilities.json"
        self.poly_cross_edge = self.shared_logs / "polymarket_cross_edge_snapshot.json"
        self.macro = self.shared_logs / "macro.json"
        self.news_catalysts = self.shared_logs / "news_catalysts.json"
        self.shadow_heartbeat = self.shared_logs / "shadow_heartbeat.json"

        pk = os.environ.get("KALSHI_PRIVATE_KEY_PATH")
        self.private_key = (Path(pk).expanduser() if pk
                            else Path.home() / "kalshi_private_key.pem")

    # ── helpers ──────────────────────────────────────────────────────────────
    def sector(self, name: str) -> _Sector:
        return self.sectors[name]

    def add_shared_bots_to_path(self):
        """Put workspace\\bots on sys.path (shared modules live there), plus line bookie shared\\ and sub_bots\\ (2026-10-31)."""
        for x in (self.shared, self.sub_bots):
            if x.is_dir() and str(x) not in sys.path:
                sys.path.append(str(x))
        d = str(self.bots_dir)
        if self.bots_dir.is_dir() and d not in sys.path:
            sys.path.append(d)
        return self.bots_dir.is_dir()

    def team_dir(self, folder: str) -> Path:
        return self.sports_basketball / folder

    def log(self, name: str) -> Path:
        return self.logs / name

    def relay(self, name: str) -> Path:
        return self.json_relay / name

    def in_box(self, name: str) -> Path:
        return self.inbox / name

    def owned_dirs(self):
        out = [self.root, self.assets, self.kalshi_client, self.archive, self.logs,
               self.comms, self.comms_inbox, self.comms_orders, self.comms_done, self.comms_relay]
        for s in self.sectors.values():
            out += s.dirs()
        out += [self.sports_basketball, self.matchups, self.backtest, self.referees,
                self.narratives, self.series, self.odds, self.brain2_cache]
        return out

    def shared_dirs(self):
        return [self.json_relay, self.inbox, self.inbox_results,
                self.inbox_done, self.inbox_failed, self.shared_logs, self.flow_data]

    def init(self, verbose=True, touch_shared=False):
        """Create every owned dir. Idempotent; never touches files."""
        made = []
        for d in self.owned_dirs():
            if not d.exists():
                d.mkdir(parents=True, exist_ok=True)
                made.append(("dir ", d))
        if touch_shared:
            for d in self.shared_dirs():
                if not d.exists():
                    d.mkdir(parents=True, exist_ok=True)
                    made.append(("dir*", d))
        if verbose:
            if made:
                print(f"  created {len(made)} item(s):")
                for kind, p in made:
                    print(f"    [{kind}] {p}")
            else:
                print("  nothing to create - already initialised")
        return made

    def check(self, need_key: bool = False):
        """Required pieces. The Kalshi RSA key is only required when need_key=True
        (order placement); the sims and coaching never need it."""
        problems = []
        if not _looks_like_root(self.root):
            problems.append(f"root marker (line_bookie.py) missing in: {self.root}")
        if not self.sports_basketball.is_dir():
            problems.append(f"NBA data tree missing: {self.sports_basketball}")
        if not self.teams_config.is_file():
            problems.append(f"teams config missing: {self.teams_config}")
        if not self.soccer.is_dir():
            problems.append(f"soccer data tree missing: {self.soccer}")
        if not self.env_file.is_file():
            problems.append(f".env missing: {self.env_file}")
        if need_key and not self.private_key.is_file():
            problems.append("Kalshi RSA key missing (set KALSHI_PRIVATE_KEY_PATH)")
        for d in self.shared_dirs():
            if not d.is_dir():
                problems.append(f"shared bus dir missing (another bot owns it): {d}")
        return problems

    def count_teams(self):
        if not self.sports_basketball.is_dir():
            return 0
        return sum(1 for p in self.sports_basketball.iterdir()
                   if p.is_dir() and not p.name.startswith("_"))

    def count_clubs(self):
        if not self.soccer.is_dir():
            return 0
        return sum(1 for lg in self.soccer.iterdir() if lg.is_dir()
                   for c in lg.iterdir() if c.is_dir())

    def report(self):
        L = ["", "=" * 78, "  LINE BOOKIE PATH MAP", "=" * 78,
             f"  root       {self.root}", f"  workspace  {self.workspace}", "",
             "  SECTORS"]
        for s in self.sectors.values():
            L.append(f"    [{'ok ' if s.entry.is_file() else 'NEW'}] {s.name:<11} {s.dir}")
        L += ["", "  BASKETBALL DATA"]
        for name in ("sports_basketball", "backtest", "referees", "narratives", "series",
                     "odds", "packets_basketball", "brain2_cache", "bb_logs", "bb_diag"):
            p = getattr(self, name)
            L.append(f"    [{'ok ' if p.exists() else 'NEW'}] {name:<20} {p}")
        L += ["", "  SHARED (root)"]
        for name in ("kalshi_client", "assets", "logs", "archive"):
            p = getattr(self, name)
            L.append(f"    [{'ok ' if p.exists() else 'NEW'}] {name:<20} {p}")
        L += ["", "  SHARED BUS (owned by other bots - never relocate)"]
        for name in ("env_file", "tuner", "json_relay", "inbox", "inbox_results",
                     "shared_logs", "flow_data"):
            p = getattr(self, name)
            L.append(f"    [{'ok ' if p.exists() else '!! '}] {name:<20} {p}")
        L += ["", f"  secrets    key {'FOUND' if self.private_key.is_file() else 'MISSING'}"
                  f"  (path not printed; only needed for orders)",
              f"  data       {self.count_teams()} NBA team folders, "
              f"{self.count_clubs()} soccer club folders"]
        probs = self.check()
        L.append("")
        if probs:
            L.append(f"  {len(probs)} PROBLEM(S):")
            L += [f"    - {p}" for p in probs]
        else:
            L.append("  no problems")
        L.append("=" * 78)
        return "\n".join(L)


P = _Paths()

import threading as _inbox_threading
_INBOX_TLS = _inbox_threading.local()


def agent_inbox_dir():
    """Agent inbox for THIS thread. A manual menu run sends its packets to an isolated test folder through a
    thread-local override, so it can never redirect (or be redirected by) the scheduler's packets."""
    o = getattr(_INBOX_TLS, 'inbox', None)
    return Path(o) if o else Path(P.inbox)


def paths_cli(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--init" in argv:
        print(P.report())
        print("\n  initialising owned dirs...")
        P.init(touch_shared="--touch-shared" in argv)
        return 0
    if "--check" in argv:
        probs = P.check(need_key="--need-key" in argv)
        for p in probs:
            print(f"  MISSING: {p}")
        print("  OK" if not probs else f"  {len(probs)} problem(s)")
        return 1 if probs else 0
    print(P.report())
    return 0




ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _sim in (ROOT / "basketball" / "micro", ROOT / "soccer" / "micro"):
    if _sim.is_dir() and str(_sim) not in sys.path:
        sys.path.append(str(_sim))

ET = ZoneInfo("America/New_York")


# =============================================================================
# SECTION sports_policy  (from sports_policy.py)
# =============================================================================
"""Exact sports-series classification for edge policy. Never trusts a request sports flag."""
import math, re
NBA = {'GAME', 'SPREAD', 'TOTAL', 'TEAMTOTAL', 'PTS', '3PT', 'AST', 'REB', 'PRA', 'STL', 'BLK', 'STOCKS', 'DD', 'TD', 'DOUBLEDOUBLE', 'TRIPLEDOUBLE', '2D', '3D', 'STOCK'}
SOCCER = {'GAME', 'SPREAD', 'TOTAL', 'TEAMTOTAL', 'BTTS', 'SCORE', '1H', '2H', '1HTOTAL', '2HTOTAL', '1HSPREAD', '2HSPREAD', '1HBTTS', '2HBTTS', '1HSCORE', 'CORNERS', 'TCORNERS'}
PREFIXES = ('EPL', 'LALIGA', 'SERIEA', 'BUNDESLIGA', 'LIGUE1', 'MLS')

def sports_ticker(t):
    if not isinstance(t, str) or not re.fullmatch('[A-Z0-9]+-\\d{2}[A-Z]{3}\\d{2}[A-Z0-9.]+(?:-[A-Z0-9.]+)+', t):
        return False
    s = t.split('-', 1)[0]
    if s.startswith('KXNBA'):
        return (s[5:-4] if s.endswith('PROT') else s[5:]) in NBA
    return any((s.startswith('KX' + p) and s[len(p) + 2:] in SOCCER for p in PREFIXES))

def sports_probability(tickers, q):
    return bool(tickers) and all((sports_ticker(t) for t in tickers)) and (not isinstance(q, bool)) and isinstance(q, (int, float)) and math.isfinite(q) and (0 <= q <= 1)

# =============================================================================
# SECTION sports_coverage  (from sports_coverage.py)
# =============================================================================
"""Downstream listed-market coverage review; sim-first intents live in sim_proposals.py. Pure data only; never quotes, submits or changes risk settings."""
import math
from itertools import combinations

def market_rows(packet):
    """Flat packet lines omit status/strike: join the actual nested Kalshi rows by ticker."""
    metadata = {}

    def walk(x):
        if isinstance(x, dict):
            tk = x.get('ticker')
            if tk and x.get('status') in ('active', 'open', 'closed', 'settled', 'finalized'):
                metadata[tk] = x
            for value in x.values():
                walk(value)
        elif isinstance(x, list):
            for value in x:
                walk(value)
    walk(packet)
    out = []
    for row in packet.get('lines') or []:
        m = metadata.get(row.get('ticker'), {})
        merged = dict(m)
        merged.update(row)
        if not merged.get('status') and m.get('status'):
            merged['status'] = m['status']
        out.append(merged)
    return out

def review(packet, min_stake=0.5, min_price=5, regular_range=(2, 10)):
    game = str(packet.get('game_key') or '')
    if not game.startswith(('nba:', 'soccer:')):
        return {'status': 'not_sports', 'singles': [], 'combo_reviews': []}
    blocked = []
    for row in packet.get('injury_prone') or []:
        if isinstance(row, dict) and (row.get('blocked') or row.get('block')):
            blocked.append(str(row.get('name') or row.get('player') or '').lower())
    for rows in ((packet.get('bb_hard_filter') or {}).get('bet_tags') or {}).values():
        for row in rows or []:
            if isinstance(row, dict) and str(row.get('tag')).lower() == 'skip':
                blocked.append(str(row.get('name') or row.get('player') or '').lower())
    out = []
    rejected = []
    seen = set()
    for ln in market_rows(packet):
        tk = str(ln.get('ticker') or '')
        label = str(ln.get('label') or tk)
        reason = None
        q = ln.get('sim_p')
        if not tk or tk.startswith(('KXHIGH', 'KXLOW', 'KXRAIN', 'KXSNOW')):
            continue
        if str(ln.get('status') or '').lower() not in ('active', 'open'):
            reason = 'market_closed_or_status_unknown'
        elif q is None or not isinstance(q, (int, float)) or (not math.isfinite(q)) or (not 0 <= q <= 1):
            reason = 'missing_or_invalid_sim_probability'
        elif ln.get('injury_status') in ('Out', 'OUT', 'out') or any((n and n in label.lower() for n in blocked)):
            reason = 'injury_or_hard_player_block'
        if reason:
            rejected.append({'ticker': tk, 'reason': reason})
            continue
        for side, px, prob in (('yes', ln.get('kalshi_ask'), q), ('no', 100 - ln['kalshi_bid'] if isinstance(ln.get('kalshi_bid'), (int, float)) else None, 1 - q)):
            if not isinstance(px, (int, float)) or not math.isfinite(px) or int(px) != px or (not min_price <= px <= 100 - min_price):
                rejected.append({'ticker': tk, 'side': side, 'reason': 'no_executable_quote_in_price_range'})
                continue
            if (tk, side) in seen:
                continue
            seen.add((tk, side))
            n = max(1, math.ceil(min_stake * 100 / px - 1e-09))
            fee = 7 * (px / 100) * (1 - px / 100)
            edge = prob * 100 - px - fee
            kind = 'prop' if tk.startswith(('KXNBAPTS', 'KXNBA3PT', 'KXNBAAST', 'KXNBAREB', 'KXNBAPRA', 'KXNBASTL', 'KXNBABLK')) else 'team_market'
            pref = 2 if tk.startswith(('KXNBAPTS', 'KXNBA3PT', 'KXNBAAST')) else 1 if tk.startswith('KXNBAREB') else 0
            out.append({'ticker': tk, 'label': label, 'side': side, 'price_c': int(px), 'p_model': prob, 'edge_pts': round(edge, 4), 'count': n, 'cost_usd': round(n * px / 100, 2), 'kind': kind, 'strike': ln.get('strike'), 'preference': pref, 'forced_low_edge': edge <= 0})
    out.sort(key=lambda x: (x['edge_pts'] > 0, x['edge_pts'], x['preference']), reverse=True)
    plans = []
    if regular_range[0] <= 2 <= regular_range[1]:
        for a, c in combinations(out[:24], 2):
            if a['ticker'] == c['ticker']:
                continue
            if a['ticker'].rsplit('-', 1)[0] == c['ticker'].rsplit('-', 1)[0]:
                continue
            if nested_ladder_conflict([a, c]):
                continue
            plans.append({'legs': [{'ticker': v['ticker'], 'side': v['side']} for v in (a, c)], 'status': 'requires_joint_probability_collection_validation_and_real_quote', 'joint_p': None, 'price_c': None})
            if len(plans) >= 24:
                break
    return {'status': 'review_required' if out else 'blocked', 'hard_blocks': rejected, 'singles': out, 'combo_reviews': plans, 'regular_range': list(regular_range), 'warning': 'Lower thresholds or extra legs do not guarantee edge. These are suggestions, not authorized orders. Risk, cash, confirmation and live-window checks remain mandatory.'}

# =============================================================================
# SECTION forecast_provenance  (from forecast_provenance.py)
# =============================================================================
"""Freshness status, readiness, and pretip cutoff helpers.

Does not fetch data, place orders, or refuse a forecast solely because inputs
are stale. Stale/unknown/missing are explicit flags so a forecast can still be
constructed under the user's sports coverage policy. Stale is never labeled
ready or current.
"""
import hashlib
from pathlib import Path
forecast_provenance_CUTOFF_POLICY = 'pretip_inputs_must_not_postdate_tip_or_declared_as_of'

def annotate_freshness(block):
    """Add explicit statuses to an existing updater freshness_block() result."""
    fresh = dict(block or {})
    stale = list(fresh.get('stale') or [])
    ages = fresh.get('ages_h') or {}
    statuses = {}
    for job, age in ages.items():
        if age is None and job not in stale:
            statuses[job] = 'unknown'
        elif job in stale:
            statuses[job] = 'missing' if age is None else 'stale'
        else:
            statuses[job] = 'current'
    if not statuses and (not stale):
        as_of_status = 'unknown'
    elif any((v == 'missing' for v in statuses.values())) and (not any((v == 'stale' for v in statuses.values()))) and stale and all((statuses.get(j) == 'missing' for j in stale)):
        as_of_status = 'missing' if not any((v == 'current' for v in statuses.values())) else 'stale'
    elif stale:
        as_of_status = 'stale'
    else:
        as_of_status = 'current'
    fresh['statuses'] = statuses
    fresh['as_of_status'] = as_of_status
    if as_of_status == 'unknown':
        fresh['as_of_honesty'] = 'legacy_or_unchecked'
    if as_of_status == 'current' and fresh.get('ok'):
        fresh['readiness'] = 'ready'
    elif as_of_status == 'unknown':
        fresh['readiness'] = 'unknown_as_of'
    elif as_of_status == 'missing':
        fresh['readiness'] = 'missing_inputs'
    elif as_of_status == 'stale':
        fresh['readiness'] = 'stale_inputs'
    else:
        fresh['readiness'] = 'not_current'
    fresh['coverage_allowed'] = True
    fresh['cutoff_policy'] = forecast_provenance_CUTOFF_POLICY
    return fresh

def hash_file(path):
    p = Path(path)
    if not p.is_file():
        return None
    data = p.read_bytes()
    return {'path': str(p), 'sha256': hashlib.sha256(data).hexdigest(), 'nbytes': len(data)}

def hash_dir_manifest(folder, pattern='*.json'):
    folder = Path(folder)
    if not folder.is_dir():
        return None
    entries = []
    for path in sorted(folder.glob(pattern)):
        rec = hash_file(path)
        if rec:
            entries.append({'name': path.name, 'sha256': rec['sha256'], 'nbytes': rec['nbytes']})
    raw = ''.join((e['name'] + e['sha256'] for e in entries)).encode()
    return {'path': str(folder), 'entries': entries, 'sha256': hashlib.sha256(raw).hexdigest() if entries else None, 'n': len(entries)}

def source_content(sim, root=None):
    """Hash actual source/config files when they are present on disk."""
    sim = sim or {}
    root = Path(root) if root else Path(__file__).resolve().parent
    files = []
    explicit = []
    for key in ('source_files', 'input_files'):
        xs = sim.get(key) or []
        if isinstance(xs, (list, tuple)):
            explicit.extend(xs)
    for key in ('home_team_json', 'away_team_json', 'team_json'):
        if sim.get(key):
            explicit.append(sim[key])
    for path in explicit:
        rec = hash_file(path)
        if rec:
            files.append(rec)
    home, away, league = (sim.get('home'), sim.get('away'), sim.get('league'))
    for folder in (home, away):
        if not folder:
            continue
        nba = root / 'basketball' / 'data' / 'teams' / str(folder) / 'team.json'
        if nba.is_file():
            rec = hash_file(nba)
            if rec:
                files.append(rec)
            man = hash_dir_manifest(nba.parent / 'players')
            if man and man.get('sha256'):
                files.append(man)
        if league:
            soccer = root / 'soccer' / 'data' / str(league) / str(folder) / 'team.json'
            if soccer.is_file():
                rec = hash_file(soccer)
                if rec:
                    files.append(rec)
                man = hash_dir_manifest(soccer.parent / 'players')
                if man and man.get('sha256'):
                    files.append(man)
    configs = []
    for cfg in ('config/bookie_tunables.json', 'config/risk_limits.json'):
        rec = hash_file(root / cfg)
        if rec:
            configs.append(rec)
    reproducibility = 'content_hashed' if files else 'summary_only'
    return {'files': files, 'configs': configs, 'reproducibility': reproducibility, 'note': 'File bytes were hashed.' if files else 'Only a summary of selected fields was hashed; that hash alone does not reproduce the sim.'}

# =============================================================================
# SECTION context_ablation  (from context_ablation.py)
# =============================================================================
"""Context ablation harness mapped to implemented engine flags.

Paired runs use the same seeds and frozen inputs. Hypotheses are stored
separately from demonstrated deltas. Fatigue load/q4 are mapped but not
toggled on; they are not re-enabled "for realism". A hash split keeps a
protected eval slice out of any knob-tuning recommendation.
"""
import hashlib
import json
import os
from pathlib import Path
KNOBS = [{'id': 'oncourt', 'env': 'KALSHI_ONCOURT', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'The five-on-the-floor engine should move lineup-sensitive player boxes more than team totals.'}, {'id': 'garbage_time', 'env': 'KALSHI_GARBAGE', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'Garbage-time sit-downs should change blowout minutes/usage more than close-game totals.'}, {'id': 'tv_timeouts', 'env': 'KALSHI_TV_TIMEOUTS', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'Mandatory TV timeouts slightly change late-quarter scoring runs, not season-long means much.'}, {'id': 'def_lapses', 'env': 'KALSHI_DEF_LAPSES', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'Random defensive lapses add a small amount of scoring variance.'}, {'id': 'penalty', 'env': 'KALSHI_PENALTY', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'The bonus/penalty free-throw model changes FTA more than field-goal makes.'}, {'id': 'crunch', 'env': 'KALSHI_CRUNCH', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'Endgame/crunch rules should show up in close games and foul rates, not every box.'}, {'id': 'minutes_uncertainty', 'env': 'LB_MINUTES_UNCERTAINTY', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'Minutes sampling increases player-stat variance; team totals should move less.'}, {'id': 'star_weighting', 'env': 'KALSHI_STAR_WEIGHTING', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'Star weighting shifts usage toward high-minute players.'}, {'id': 'crowd_squeeze', 'env': 'KALSHI_CROWD_SQUEEZE', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'Crowd squeeze slightly changes home/road role minutes.'}, {'id': 'blend', 'env': 'KALSHI_BLEND', 'on': '1', 'off': '0', 'default': '1', 'implemented': True, 'ablate': True, 'hypothesis': 'Current/prior season blend changes rate priors for players with thin current samples.'}, {'id': 'playoff', 'arg': 'playoff', 'on': True, 'off': False, 'default': False, 'implemented': True, 'ablate': True, 'hypothesis': 'Playoff pace/efficiency/rotation multipliers shrink scoring and tighten rotations.'}, {'id': 'cup', 'arg': 'cup', 'on': True, 'off': False, 'default': False, 'implemented': True, 'ablate': True, 'hypothesis': 'In-season cup rotation is deeper than a regular-season night.'}, {'id': 'fatigue_load', 'env': 'BB_LOAD', 'on': '1', 'off': '0', 'default': '0', 'implemented': True, 'ablate': False, 'reason': 'do_not_reenable_fatigue_for_realism', 'hypothesis': 'Fatigue load (when enabled elsewhere) trims late-game shooting; not toggled here.'}, {'id': 'fatigue_q4', 'env': 'BB_LOADQ4', 'on': '1', 'off': '0', 'default': '0', 'implemented': True, 'ablate': False, 'reason': 'do_not_reenable_fatigue_for_realism', 'hypothesis': 'Q4 fatigue meter is a separate flag and is left at its existing default.'}, {'id': 'total_sd_scale', 'env': 'BB_TOTAL_SD_SCALE', 'on': '1.0', 'off': '1.0', 'default': '1.0', 'implemented': True, 'ablate': False, 'reason': 'labeled_team_total_variance_calibration_not_a_context_flag', 'hypothesis': 'BB_TOTAL_SD_SCALE is a score-pair variance label, not a gameplay context knob.'}]

def mapped_knobs():
    return list(KNOBS)

def knob_by_id(kid):
    for k in KNOBS:
        if k['id'] == kid:
            return k
    return None

def protect_split(game_key, salt='line-bookie-context-ablation-v1', eval_frac=0.25):
    """Stable split. protected_eval must not be used to pick which knobs to keep."""
    raw = f'{salt}|{game_key}'.encode('utf-8')
    digest = hashlib.sha256(raw).hexdigest()
    bucket = int(digest[:8], 16) / 4294967295
    split = 'protected_eval' if bucket < float(eval_frac) else 'tune_candidates'
    return {'game_key': game_key, 'split': split, 'eval_frac': eval_frac, 'digest8': digest[:8]}

def _extract_metrics(result):
    if not isinstance(result, dict):
        return {}
    home = result.get('home')
    away = result.get('away')
    if isinstance(home, dict):
        ht = home.get('mean')
        at = away.get('mean') if isinstance(away, dict) else None
    else:
        ht, at = (home, away)
    total = result.get('total')
    if isinstance(total, dict):
        total = total.get('mean')
    margin = result.get('margin')
    if isinstance(margin, dict):
        margin = margin.get('mean')
    return {'home': home if not isinstance(home, dict) else ht, 'away': away if not isinstance(away, dict) else at, 'total': total, 'margin': margin, 'win_prob_home': result.get('win_prob_home'), 'sims': result.get('sims')}

def _infer_engine_state(result):
    if not isinstance(result, dict):
        return {}
    if isinstance(result.get('engine_state'), dict) and result['engine_state']:
        base = dict(result['engine_state'])
    else:
        base = {}
    oc = result.get('oncourt') if isinstance(result.get('oncourt'), dict) else {}
    gt = oc.get('garbage_time') if isinstance(oc.get('garbage_time'), dict) else {}
    fouls = oc.get('fouls') if isinstance(oc.get('fouls'), dict) else {}
    runs = oc.get('runs_timeouts') if isinstance(oc.get('runs_timeouts'), dict) else {}
    mu = result.get('minutes_uncertainty') if isinstance(result.get('minutes_uncertainty'), dict) else {}
    crunch = result.get('crunch') if isinstance(result.get('crunch'), dict) else {}
    flags = result.get('runtime_flags') if isinstance(result.get('runtime_flags'), dict) else {}
    out = {'oncourt_engine': base.get('oncourt_engine', oc.get('engine') if oc else None), 'garbage_time_on': base.get('garbage_time_on', gt.get('on') if gt else flags.get('garbage_time')), 'penalty_model': base.get('penalty_model', fouls.get('penalty_model') if fouls else flags.get('penalty')), 'tv_timeouts': base.get('tv_timeouts', runs.get('tv_timeouts') if runs else flags.get('tv_timeouts')), 'def_lapses': base.get('def_lapses', runs.get('def_lapses') if runs else flags.get('def_lapses')), 'crunch_on': base.get('crunch_on', crunch.get('on') if crunch else flags.get('crunch')), 'minutes_uncertainty_enabled': base.get('minutes_uncertainty_enabled', mu.get('enabled')), 'playoff': base.get('playoff', bool(result.get('playoff')) or result.get('mode') == 'playoff'), 'cup': base.get('cup', bool(result.get('cup')) or result.get('mode') == 'cup'), 'star_weighting': base.get('star_weighting', flags.get('star_weighting')), 'crowd_squeeze': base.get('crowd_squeeze', flags.get('crowd_squeeze')), 'blend': base.get('blend', flags.get('blend'))}
    return out

def _delta(on_m, off_m):
    out = {}
    for k in ('home', 'away', 'total', 'margin', 'win_prob_home'):
        a, b = (on_m.get(k), off_m.get(k))
        try:
            out[k] = None if a is None or b is None else round(float(a) - float(b), 4)
        except (TypeError, ValueError):
            out[k] = None
    return out

def run_paired(simulate_fn, frozen_inputs, knob_id, seeds, overlap_control=None):
    """Run the same frozen inputs at the listed seeds with a knob on and off."""
    knob = knob_by_id(knob_id)
    if knob is None:
        return {'status': 'unknown_knob', 'knob_id': knob_id}
    if not knob.get('implemented'):
        return {'status': 'not_implemented', 'knob': knob}
    if not knob.get('ablate'):
        return {'status': 'skipped', 'knob': knob, 'reason': knob.get('reason'), 'hypothesis': knob.get('hypothesis'), 'demonstrated': None}
    pairs = []
    env_key = knob.get('env')
    env_original = os.environ.get(env_key) if env_key else None
    try:
        for seed in seeds:
            payload = dict(frozen_inputs or {})
            payload['seed'] = seed
            if overlap_control:
                payload['overlap_control'] = overlap_control
            if env_key:
                os.environ[env_key] = str(knob['on'])
                on_res = simulate_fn(dict(payload, **{env_key: knob['on']}))
                os.environ[env_key] = str(knob['off'])
                off_res = simulate_fn(dict(payload, **{env_key: knob['off']}))
            else:
                arg = knob['arg']
                on_res = simulate_fn(dict(payload, **{arg: knob['on']}))
                off_res = simulate_fn(dict(payload, **{arg: knob['off']}))
            on_m, off_m = (_extract_metrics(on_res), _extract_metrics(off_res))
            on_st, off_st = (_infer_engine_state(on_res), _infer_engine_state(off_res))
            pairs.append({'seed': seed, 'on': on_m, 'off': off_m, 'delta': _delta(on_m, off_m), 'input_fingerprint': (frozen_inputs or {}).get('input_fingerprint'), 'engine_state': {'on': on_st, 'off': off_st, 'changed': on_st != off_st}})
    finally:
        if env_key:
            if env_original is None:
                os.environ.pop(env_key, None)
            else:
                os.environ[env_key] = env_original
    demonstrated = {}
    for metric in ('home', 'away', 'total', 'margin', 'win_prob_home'):
        xs = [p['delta'].get(metric) for p in pairs if p['delta'].get(metric) is not None]
        demonstrated[metric] = {'n': len(xs), 'mean_delta': None if not xs else round(sum(xs) / len(xs), 4), 'max_abs': None if not xs else round(max((abs(x) for x in xs)), 4)}
    state_changed = [p for p in pairs if (p.get('engine_state') or {}).get('changed')]
    return {'status': 'ran', 'knob': {k: knob[k] for k in ('id', 'env', 'arg', 'hypothesis') if k in knob}, 'hypothesis': knob.get('hypothesis'), 'demonstrated': demonstrated, 'pairs': pairs, 'n_seeds': len(seeds), 'overlap_control': overlap_control, 'same_seeds_frozen_inputs': True, 'same_input_fingerprint': all((p.get('input_fingerprint') for p in pairs)), 'engine_state_changed_n': len(state_changed), 'sensitivity_only': True, 'causal_claim': False, 'accuracy_improvement_claimed': False, 'note': 'Hypothesis is not proof. Demonstrated values are paired sensitivity deltas only, not accuracy gains.'}

def run_modest_offline(simulate_fn, frozen_inputs, knob_ids, seeds, game_key='archive'):
    """Run a small no-network ablation set and label the protected split."""
    split = protect_split(game_key)
    results = []
    for kid in knob_ids:
        results.append(run_paired(simulate_fn, frozen_inputs, kid, seeds))
    return {'game_key': game_key, 'split': split, 'used_for_tuning': False if split['split'] == 'protected_eval' else 'candidates_only_not_auto_applied', 'results': results, 'no_paid_coaching': True, 'no_network_required': True}

def build_report(runs, extra=None):
    report = {'schema': 'context_ablation_report_v1', 'mapped_knobs': mapped_knobs(), 'runs': runs, 'protected_eval_policy': 'Do not retune knobs using rows labeled protected_eval.', 'fatigue_policy': 'BB_LOAD and BB_LOADQ4 are mapped and left untouched.'}
    if extra:
        report.update(extra)
    return report

def write_report(path, report):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')
    tmp.replace(path)
    return str(path)

def load_report(path):
    path = Path(path)
    if not path.is_file():
        return {'status': 'missing', 'path': str(path)}
    return json.loads(path.read_text(encoding='utf-8'))

def summary_for_packet(packet, report_path=None):
    """Internal diagnostic snippet for autopsy. Does not retune anything."""
    keys = [k['id'] for k in KNOBS if k.get('implemented')]
    skipped = [k['id'] for k in KNOBS if not k.get('ablate')]
    out = {'mapped_knob_ids': keys, 'not_toggled': skipped, 'this_game_key': (packet or {}).get('game_key') or (packet or {}).get('event_id'), 'note': 'Ablation results are diagnostic. Protected eval rows are not for repeated tuning.'}
    if report_path:
        loaded = load_report(report_path)
        out['report_status'] = loaded.get('schema') or loaded.get('status')
        out['report_path'] = str(report_path)
    return out

# =============================================================================
# SECTION sample_store  (from sample_store.py)
# =============================================================================
"""Aligned run samples for joint parlay evaluation.

Raw Monte Carlo samples already live on the sim packet. Coached Monte Carlo
averages used to drop the matching per-run draws; write those to a sidecar so
joint evaluation can load them without stuffing every run into the inbox
delivery.
"""
import hashlib
import json
import os
from pathlib import Path

def write_runs(folder, filename, result, layer, game_key=None):
    """Write score_pairs + player_runs to folder/filename. Returns None if no folder."""
    if not folder:
        return None
    path = Path(folder) / filename
    if path.is_file() and game_key:
        try:
            old = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            old = {}
        old_key = old.get('game_key')
        if old_key and str(old_key) != str(game_key):
            stem = path.stem
            path = path.with_name(f'{stem}_{_safe_key(game_key)}{path.suffix}')
    payload = {'schema': 'line-bookie-run-samples/v1', 'layer': layer, 'game_key': game_key, 'sims': result.get('sims'), 'score_pairs': result.get('score_pairs'), 'player_runs': result.get('player_runs'), 'samples_coherent': result.get('samples_coherent'), 'score_pair_calibration': result.get('score_pair_calibration'), 'score_eff_mu': result.get('score_eff_mu'), 'total_sd_scale': result.get('total_sd_scale')}
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':'), default=str)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(raw, encoding='utf-8')
    os.replace(tmp, path)
    return {'path': str(path), 'sha256': digest, 'n': len(result.get('score_pairs') or []), 'layer': layer, 'game_key': game_key}

def _safe_key(game_key):
    return ''.join((ch if ch.isalnum() or ch in '-_' else '_' for ch in str(game_key)))[:80]

def missing_sidecar(artifact):
    """Explicit missing-sidecar report. Does not invent samples."""
    if not isinstance(artifact, dict):
        return {'status': 'missing', 'reason': 'no_artifact'}
    path = artifact.get('path')
    if not path:
        return {'status': 'missing', 'reason': 'no_path'}
    if not Path(path).is_file():
        return {'status': 'missing_sidecar', 'reason': 'path_not_found', 'path': path, 'game_key': artifact.get('game_key')}
    return {'status': 'ok', 'path': path, 'game_key': artifact.get('game_key')}

def load_joint_samples(source, layer='raw'):
    """Load aligned score_pairs and player_runs for a prediction layer.

    source may be a packet dict, a coached dict, or a filesystem path.
    layer: raw|uncoached|sim or coached|coached_mc.
    """
    obj = source
    if isinstance(source, (str, Path)):
        obj = json.loads(Path(source).read_text(encoding='utf-8'))
    if not isinstance(obj, dict):
        return None
    kind = (layer or 'raw').lower()
    if kind in ('coached', 'coached_mc'):
        mc = obj.get('coached_mc') or obj.get('mc') or obj
        art = (mc or {}).get('runs_artifact') if isinstance(mc, dict) else None
        if isinstance(art, dict) and art.get('path'):
            if not Path(art['path']).is_file():
                raise FileNotFoundError('coached_runs_artifact_missing')
            raw = Path(art['path']).read_text(encoding='utf-8')
            if art.get('sha256') and hashlib.sha256(raw.encode()).hexdigest() != art['sha256']:
                raise ValueError('coached_runs_artifact_tampered')
            loaded = json.loads(raw)
            pkt_key = obj.get('game_key') or obj.get('event_id')
            if loaded.get('game_key') and pkt_key and (str(loaded['game_key']) != str(pkt_key)):
                raise ValueError('coached_runs_artifact_game_key_mismatch')
            return loaded
        if isinstance(mc, dict) and (mc.get('score_pairs') is not None or mc.get('player_runs') is not None):
            return {'layer': 'coached_mc', 'score_pairs': mc.get('score_pairs'), 'player_runs': mc.get('player_runs'), 'samples_coherent': mc.get('samples_coherent')}
        return None
    if obj.get('score_pairs') is not None or obj.get('player_runs') is not None:
        return {'layer': 'raw', 'score_pairs': obj.get('score_pairs'), 'player_runs': obj.get('player_runs'), 'samples_coherent': obj.get('samples_coherent'), 'score_pair_calibration': obj.get('score_pair_calibration')}
    folder = obj.get('dir') or obj.get('packet_dir')
    if folder and Path(folder, 'sim.json').is_file():
        return load_joint_samples(Path(folder) / 'sim.json', layer='raw')
    return None

# =============================================================================
# SECTION run_budget  (from run_budget.py)
# =============================================================================
"""Uncertainty and bounded run-budget diagnostics for rare joint events.

Zero hits is an uncertain upper bound, never impossibility. One hit is not
precision. This module does not launch live sims or coaching; extra-run
recommendations stay advisory unless a caller supplies an explicit bounded
extend function.
"""
import math
MAX_ADVISORY_N = 5000
DEFAULT_BATCH = 250
MIN_HITS_FOR_PRECISION = 5

def stream_seed(base, batch_id):
    """Deterministic unique stream per batch, independent of walk order inside a batch."""
    return (int(base or 0) + 10007 * (int(batch_id) + 1) + 17) % 2 ** 32

def wilson_interval(hits, n, z=1.96):
    if n <= 0:
        return (None, None)
    p = hits / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    err = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / denom
    return (max(0.0, center - err), min(1.0, center + err))

def zero_hit_upper(n, alpha=0.05):
    """Clopper-Pearson upper bound when hits == 0: 1 - alpha^(1/n). Not p = 0."""
    if n <= 0:
        return None
    return 1.0 - alpha ** (1.0 / n)

def interval(hits, n, level=0.95):
    hits = int(hits or 0)
    n = int(n or 0)
    if n <= 0:
        return {'low': None, 'high': None, 'method': 'undefined_empty_sample'}
    alpha = 1.0 - level
    if hits == 0:
        return {'low': 0.0, 'high': round(zero_hit_upper(n, alpha), 6), 'method': 'clopper_pearson_zero_hit_upper_not_impossibility'}
    lo, hi = wilson_interval(hits, n)
    return {'low': None if lo is None else round(lo, 6), 'high': None if hi is None else round(hi, 6), 'method': 'wilson_score'}

def diagnose(hits, n, min_hits=MIN_HITS_FOR_PRECISION):
    hits = int(hits or 0)
    n = int(n or 0)
    p_hat = hits / n if n else None
    se = math.sqrt(p_hat * (1.0 - p_hat) / n) if n and p_hat is not None else None
    bounds = interval(hits, n)
    out = {'hits': hits, 'n_valid': n, 'p_hat': None if p_hat is None else round(p_hat, 6), 'se': None if se is None else round(se, 6), 'interval': bounds, 'additional_runs_executed': 0, 'budget_policy': 'offline_existing_samples_only_no_live_extend'}
    if n <= 0:
        out['status'] = 'insufficient_evidence'
        out['reason'] = 'no_valid_runs'
        return out
    if hits == 0:
        out['status'] = 'uncertain_upper_bound'
        out['note'] = 'Zero hits is not impossibility; the reported high is an uncertain upper bound.'
        return out
    if hits == 1:
        out['status'] = 'insufficient_precision'
        out['note'] = 'One hit is not a precise probability.'
        return out
    if hits < min_hits:
        out['status'] = 'insufficient_evidence'
        out['note'] = f'Fewer than {min_hits} hits; do not treat p_hat as a confident value.'
        return out
    out['status'] = 'estimated'
    return out

def recommended_n(target_p=0.02, max_cv=0.35, cap=MAX_ADVISORY_N):
    """Advisory sample size for a rare event. Does not run anything."""
    try:
        p = float(target_p)
    except (TypeError, ValueError):
        return {'n': None, 'reason': 'invalid_target_p'}
    if p <= 0 or p >= 1:
        return {'n': cap, 'reason': 'unbounded_or_degenerate_p', 'capped': True}
    need = math.ceil((1.0 - p) / (p * max_cv * max_cv))
    capped = need > cap
    return {'n': min(need, cap), 'uncapped_n': need, 'capped': capped, 'target_p': p, 'max_cv': max_cv}

def batch_plan(current_n, recommended, batch=DEFAULT_BATCH, cpu_cap=0):
    """How many extra uncoached batches would be allowed. cpu_cap 0 means do not extend."""
    rec = (recommended or {}).get('n')
    extra_wanted = 0 if rec is None else max(0, int(rec) - int(current_n or 0))
    allowed = min(extra_wanted, int(cpu_cap or 0))
    batches = []
    remaining = allowed
    b = 0
    while remaining > 0:
        take = min(int(batch or DEFAULT_BATCH), remaining)
        batches.append({'batch_id': b, 'n': take, 'stream_seed_fn': 'run_budget.stream_seed'})
        remaining -= take
        b += 1
    return {'current_n': int(current_n or 0), 'recommended_n': rec, 'extra_wanted': extra_wanted, 'extra_allowed': allowed, 'batches': batches, 'will_execute': False, 'note': 'Default cpu_cap is 0 so proposal paths never launch extra live sims.'}

def maybe_extend(extend_fn, hits, n, cpu_cap=0, batch=DEFAULT_BATCH):
    """Call extend_fn only when cpu_cap > 0. Tests and production keep cpu_cap at 0."""
    rec = recommended_n(target_p=hits / n if n and hits else 0.02)
    plan = batch_plan(n, rec, batch=batch, cpu_cap=cpu_cap)
    if not cpu_cap or extend_fn is None or (not plan['batches']):
        return {'executed': 0, 'plan': plan, 'hits': hits, 'n': n, 'precision_increased': False, 'note': 'cpu_cap 0 or no extend_fn: adaptive precision is not increased.'}
    extra_hits = extra_n = 0
    plan = dict(plan)
    plan['will_execute'] = True
    for row in plan['batches']:
        added = extend_fn(row)
        extra_hits += int((added or {}).get('hits') or 0)
        extra_n += int((added or {}).get('n') or 0)
    return {'executed': extra_n, 'plan': plan, 'hits': hits + extra_hits, 'n': n + extra_n, 'precision_increased': extra_n > 0, 'note': 'Bounded offline top-up only; not used by default proposal paths.'}

# =============================================================================
# SECTION adoption  (from adoption.py)
# =============================================================================
"""Immutable adoption and proposal revisions for the locked premarket box.

Never invents player or team values. If the agent/user did not supply a final
box, callers must report missing rather than synthesize one from the proposal
or a renderer field.
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
SCHEMA = 'line-bookie-adopted-projection/v1'
PROPOSAL_SCHEMA = 'line-bookie-proposal-revision/v1'

def adoption__sha(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()

def missing(reason='not_supplied'):
    return {'status': 'missing', 'reason': reason, 'synthesized': False, 'note': 'Do not invent an agent final box. Raw MC, coached MC, and the single featured coached game remain available as separate layers.'}

def _folder(folder):
    if not folder:
        return None
    p = Path(folder)
    return p if str(p) else None

def list_revisions(folder, kind='adopted'):
    folder = _folder(folder)
    if folder is None or not folder.is_dir():
        return []
    prefix = 'adopted_projection_r' if kind == 'adopted' else 'proposal_revision_r'
    rows = []
    for path in sorted(folder.glob(prefix + '*.json')):
        try:
            rows.append(json.loads(path.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            continue
    rows.sort(key=lambda r: int(r.get('revision') or 0))
    return rows

def adoption_load(folder, kind='adopted'):
    rows = list_revisions(folder, kind=kind)
    if not rows:
        pointer = _folder(folder)
        if pointer is not None:
            name = 'adopted_projection.json' if kind == 'adopted' else 'proposal_revision.json'
            fp = pointer / name
            if fp.is_file():
                try:
                    doc = json.loads(fp.read_text(encoding='utf-8'))
                    if doc.get('status') == 'missing':
                        return doc
                    return doc
                except (OSError, ValueError):
                    pass
        return missing('not_supplied')
    return rows[-1]

def _write_revision(folder, payload, kind):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    digest = payload['sha256']
    n = payload['revision']
    prefix = 'adopted_projection' if kind == 'adopted' else 'proposal_revision'
    dest = folder / f'{prefix}_r{n}_{digest[:12]}.json'
    raw = json.dumps(payload, indent=1, sort_keys=True, default=str)
    if dest.exists():
        old = json.loads(dest.read_text(encoding='utf-8'))
        if old.get('sha256') != digest:
            raise ValueError(f'{kind}_revision_tampered')
        return old
    tmp = dest.with_suffix(dest.suffix + '.tmp')
    tmp.write_text(raw, encoding='utf-8')
    tmp.replace(dest)
    pointer = folder / f'{prefix}.json'
    pointer.write_text(json.dumps({'schema': payload.get('schema'), 'latest_revision': n, 'sha256': digest, 'path': str(dest), 'parent_sha256': payload.get('parent_sha256'), 'source': payload.get('source'), 'lock_sha256': payload.get('lock_sha256'), 'immutable_revisions': True}, indent=1), encoding='utf-8')
    return dict(payload, path=str(dest))

def adoption_persist(folder, adopted, *, source, note=None, lock_sha=None):
    """Store an explicit agent/user final premarket box as an immutable revision."""
    if not folder:
        raise ValueError('adoption_folder_required')
    if adopted is None:
        raise ValueError('missing_adopted_projection')
    if isinstance(adopted, dict) and adopted.get('status') == 'missing':
        raise ValueError('missing_adopted_projection')
    prior = [r for r in list_revisions(folder, 'adopted') if r.get('status') != 'missing']
    body = {'schema': SCHEMA, 'adopted': adopted, 'source': source, 'note': note, 'lock_sha256': lock_sha, 'synthesized': False}
    digest = adoption__sha({'adopted': adopted, 'source': source, 'note': note, 'lock_sha256': lock_sha})
    if prior and prior[-1].get('sha256') == digest:
        return prior[-1]
    payload = {**body, 'status': 'recorded', 'revision': (prior[-1].get('revision') if prior else 0) + 1, 'parent_sha256': prior[-1].get('sha256') if prior else None, 'sha256': digest, 'created_at': datetime.now(timezone.utc).isoformat(), 'immutable': True}
    return _write_revision(folder, payload, 'adopted')

def persist_proposal(folder, proposal, *, source='agent', lock_sha=None, note=None):
    """Store an adjusted pre-send proposal as an immutable revision. Does not invent legs."""
    if not folder:
        raise ValueError('proposal_folder_required')
    if proposal is None:
        raise ValueError('missing_proposal')
    prior = list_revisions(folder, 'proposal')
    digest = adoption__sha({'proposal': proposal, 'source': source, 'note': note, 'lock_sha256': lock_sha})
    if prior and prior[-1].get('sha256') == digest:
        return prior[-1]
    payload = {'schema': PROPOSAL_SCHEMA, 'status': 'recorded', 'proposal': proposal, 'source': source, 'note': note, 'lock_sha256': lock_sha, 'synthesized': False, 'revision': (prior[-1].get('revision') if prior else 0) + 1, 'parent_sha256': prior[-1].get('sha256') if prior else None, 'sha256': digest, 'created_at': datetime.now(timezone.utc).isoformat(), 'immutable': True}
    return _write_revision(folder, payload, 'proposal')

# =============================================================================
# SECTION autoreload  (from autoreload.py)
# =============================================================================
"""autoreload.py - Line Bookie live-reload (2026-10-28).

line_bookie.py --headless now starts a small SUPERVISOR that runs the real loop as a CHILD in the same window
(env LB_SUPERVISED=1). The child's cadence loop calls Watcher.check() BETWEEN ticks (no tick running, so no order
in flight) and also waits while comms\\orders has pending files. When any Line Bookie .py (this folder + every
loaded module under it) changes and stays unchanged for DEBOUNCE_S, the new code is checked first:
py_compile every changed file, then import the changed modules in a throwaway python process.
  - check fails -> keep running the old code, log the error once per bad version.
  - check passes -> stop the loop cleanly (updaters stopped, cadence.lock released), exit RELOAD_EXIT (75);
    the supervisor starts the new code in the same window. >5 reloads in 5 min -> supervisor stops (no loop).
Log: logs\\autoreload.log (one line per event). LB_NO_SUPERVISOR=1 opts out.
"""
import hashlib, os, subprocess, sys, time
from datetime import datetime
from pathlib import Path
autoreload_LOG = ROOT / 'logs' / 'autoreload.log'
RELOAD_EXIT = 75
_CON_COOKED = 0x0007  # ENABLE_PROCESSED_INPUT | ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT

def _console_k32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.GetStdHandle.restype = wintypes.HANDLE
    k.GetStdHandle.argtypes = [wintypes.DWORD]
    k.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    return (ctypes, wintypes, k)

def console_mode_get():
    """Windows console INPUT mode of this window, or None (not Windows / stdin is not a console)."""
    if os.name != 'nt':
        return None
    try:
        ctypes, wintypes, k = _console_k32()
        h = k.GetStdHandle(wintypes.DWORD(-10).value)
        m = wintypes.DWORD()
        return int(m.value) if k.GetConsoleMode(h, ctypes.byref(m)) else None
    except Exception:
        return None

def console_restore(mode=None):
    """2026-11-13 input-hang fix (owner: window took no input after a hot reload). msvcrt.getwch() puts the console
    in raw mode (input mode 0: no line input, no echo, no Ctrl+C signal) while it waits and only puts it back when it
    returns. The menu reload exits with os._exit while the main menu sits in getwch, so the old process died with the
    window still raw and the new code inherited it: typed prompts never saw Enter and Ctrl+C was just a character.
    This puts the window back to normal typed input. mode=None -> the supervisor's boot mode (LB_CONSOLE_MODE) if it
    is a sane cooked mode, else the current mode plus processed/line/echo. Safe no-op off Windows or without a console."""
    if os.name != 'nt':
        return None
    try:
        ctypes, wintypes, k = _console_k32()
        h = k.GetStdHandle(wintypes.DWORD(-10).value)
        m = wintypes.DWORD()
        if not k.GetConsoleMode(h, ctypes.byref(m)):
            return None
        want = mode
        if want is None:
            try:
                want = int(os.environ.get('LB_CONSOLE_MODE') or '')
            except ValueError:
                want = None
        if want is None or want & _CON_COOKED != _CON_COOKED:
            want = int(m.value) | _CON_COOKED
        if int(m.value) != want:
            k.SetConsoleMode(h, want)
        return want
    except Exception:
        return None
DEBOUNCE_S = 20
autoreload_SKIP = ('backups', '__pycache__', '_retired', 'archive', 'diag')

def autoreload_log(msg):
    try:
        autoreload_LOG.parent.mkdir(exist_ok=True)
        with open(autoreload_LOG, 'a', encoding='utf-8') as f:
            f.write(f'{datetime.now().astimezone().isoformat(timespec='seconds')} pid {os.getpid()} {msg}\n')
    except Exception:
        pass

def _files():
    fs = {p for p in ROOT.glob('*.py')}
    for m in list(sys.modules.values()):
        f = getattr(m, '__file__', None)
        if f:
            p = Path(f).resolve()
            if p.suffix == '.py' and ROOT in p.parents and (not any((s in p.parts for s in autoreload_SKIP))):
                fs.add(p)
    return fs

def _sig(fs):
    out = {}
    for p in fs:
        try:
            out[p] = p.stat().st_mtime
        except OSError:
            pass
    return out

def autoreload__h(p):
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()[:10]
    except OSError:
        return 'gone'

class Watcher:

    def __init__(self):
        self.base = _sig(_files())
        self.hash = {p: autoreload__h(p) for p in self.base}
        self.seen_at = None
        self.pending = None
        self.bad = None
        autoreload_log(f'watcher online: {len(self.base)} files')

    def _changed(self):
        now = _sig(_files())
        for p, m in now.items():
            if p not in self.base:
                self.base[p] = m
                self.hash[p] = autoreload__h(p)
        ch = [p for p, m in now.items() if self.base.get(p) != m and self.hash.get(p) != autoreload__h(p)]
        return (ch, now)

    def _check(self, ch):
        import py_compile
        for p in ch:
            try:
                py_compile.compile(str(p), doraise=True)
            except Exception as e:
                return f'compile {p.name}: {str(e).splitlines()[-1][:300]}'
        mods = [p.stem for p in ch if p.parent == ROOT and p.stem not in ('bookie',)]
        if mods:
            code = "import sys; sys.path.insert(0, r'%s'); " % ROOT + '; '.join((f'import {m}' for m in mods))
            try:
                r = subprocess.run([sys.executable, '-c', code], cwd=str(ROOT), capture_output=True, text=True, timeout=90)
                if r.returncode != 0:
                    return 'import: ' + (r.stderr.strip().splitlines() or ['?'])[-1][:300]
            except Exception as e:
                return f'import check: {type(e).__name__}: {e}'
        return None

    def check(self):
        """Call between ticks. True -> caller should stop cleanly and exit RELOAD_EXIT."""
        try:
            ch, now = self._changed()
            if not ch:
                self.pending = None
                return False
            key = tuple(sorted(((str(p), now.get(p)) for p in ch)))
            if key != self.pending:
                self.pending, self.seen_at = (key, time.time())
                return False
            if time.time() - self.seen_at < DEBOUNCE_S:
                return False
            if key == self.bad:
                return False
            if any((ROOT / 'comms' / 'orders').glob('*.json')):
                return False
            err = self._check(ch)
            names = ', '.join((p.name for p in ch))
            if err:
                self.bad = key
                autoreload_log(f'reload SKIPPED (new code failed check, still on old code): {names} -> {err}')
                return False
            autoreload_log(f'reload: {names} changed -> restarting loop on new code')
            return True
        except Exception as e:
            autoreload_log(f'watcher error: {type(e).__name__}: {e}')
            return False

def supervise(argv):
    """Run line_bookie.py --headless as a child; relaunch on RELOAD_EXIT. Ctrl+C stops."""
    env = dict(os.environ, LB_SUPERVISED='1')
    base = console_mode_get()
    if base is not None and base & _CON_COOKED == _CON_COOKED:
        env['LB_CONSOLE_MODE'] = str(base)
    else:
        base = None
    cmd = [sys.executable, str(ROOT / 'line_bookie.py')] + list(argv)
    reloads = []
    autoreload_log(f'supervisor start: {' '.join((Path(c).name for c in cmd))}')
    while True:
        child = subprocess.Popen(cmd, env=env, cwd=str(ROOT))
        autoreload_log(f'supervisor: loop child pid {child.pid}')
        stopping, rc = (False, None)
        while rc is None:
            try:
                rc = child.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                continue
            except KeyboardInterrupt:
                if stopping:
                    child.kill()
                stopping = True
        console_restore(base)
        if stopping:
            autoreload_log('supervisor: stopped by Ctrl+C')
            return 0
        if rc == RELOAD_EXIT:
            t = time.time()
            reloads = [x for x in reloads if t - x < 300] + [t]
            if len(reloads) > 5:
                autoreload_log('supervisor: 6 reloads in 5 min, stopping to avoid a reload loop')
                return 1
            print('[supervisor] code changed - starting the new Line Bookie code in this window', flush=True)
            continue
        autoreload_log(f'supervisor: child exited rc={rc}')
        if rc not in (0, None):
            lb_restart_failed(rc)
        return rc

# =============================================================================
# SECTION learnings  (from learnings.py)
# =============================================================================
"""learnings.py - per-team LEARNINGS.md for the agent (2026-10-26). Contract: AGENT_INTERFACE.md section 8.

Path:  <sport>\\data\\teams\\<team_slug>\\LEARNINGS.md (nba -> basketball, cbb/cfb -> college_*, mlb/nfl/nhl -> baseball/football/hockey),
       soccer\\data\\<league>\\<club>\\LEARNINGS.md, weather\\locations\\<ST>\\LEARNINGS.md (2026-10-31; old teams\\ archived)
ensure(league, slug, name)  creates it from TEMPLATE if missing (never overwrites) -> path
paths_for(g)                ensure + paths for both teams of a slate game -> {"home": path, "away": path}
settle(g, packet=None)      after the final: appends ONE results stub per game id (idempotent: the game id is
                            written into the stub and checked first). The bookie only appends stubs; the agent
                            fills in the blanks and adds its own notes. Nobody deletes or rewrites old entries."""
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
learnings_TEAMS = ROOT / 'teams'
TEAM_DIRS = {'nba': ROOT / 'basketball' / 'data' / 'teams', 'cbb': ROOT / 'college_basketball' / 'data' / 'teams', 'cfb': ROOT / 'college_football' / 'data' / 'teams', 'weather': ROOT / 'weather' / 'locations', 'mlb': ROOT / 'baseball' / 'data' / 'teams', 'nfl': ROOT / 'football' / 'data' / 'teams', 'nhl': ROOT / 'hockey' / 'data' / 'teams'}
learnings_SOCCER_LEAGUES = ('epl', 'la_liga', 'bundesliga', 'ligue_1', 'serie_a', 'mls')

def league_dir(league):
    """2026-10-31 owner: each league's notebooks sit in its sport folder (nba -> basketball\\data\\teams, soccer -> soccer\\data\\<league>)."""
    lg = learnings__slug(league)
    if lg in TEAM_DIRS:
        return TEAM_DIRS[lg]
    if lg in learnings_SOCCER_LEAGUES:
        return ROOT / 'soccer' / 'data' / lg
    return learnings_TEAMS / lg
learnings_SOCCER_SLUG = {'epl': 'eng.1', 'la_liga': 'esp.1', 'bundesliga': 'ger.1', 'ligue_1': 'fra.1', 'serie_a': 'ita.1', 'mls': 'usa.1'}
TEMPLATE = "# {name} - LEARNINGS ({league})\n\nAgent notebook for this team. The bookie creates this file and appends a results stub after every\nsettled game (`## Result <date> ...`). The agent fills the blanks and keeps the sections below current.\nAppend only: never delete old entries.\n\n## Recent results vs sim\n(one line per game: date, opponent, final, sim expectation, miss in points/goals)\n\n## Coach notes\n(what the married coach did and whether it held up: rotation, pace, levers)\n\n## Player trends\n(minutes, roles, injuries, hot/cold stat lines vs the sim's box)\n\n## Kalshi line tendencies\n(where Kalshi prices this team vs the sim: spreads, totals, props that keep landing one way)\n\n## Player tendencies\n(per player: form last 5-10, splits home/away, rest days, back-to-back, clutch, vs specific opponents/defenders)\n\n## Lineup / on-off pairings\n(player X with/without Y: usage, pts, reb, ast deltas. The bookie appends box-score with/without tables after\neach game from box_log.jsonl in this folder; play-by-play on-off is agent work where available)\n\n## Psychology / context\n(streaks, revenge games, contract/role changes, trade rumors, narrative, travel, emotional spots)\n\n## Hypotheses\n(one per line: H<n> | claim | evidence for/against count | status testing/confirmed/rejected | last game key)\n\n## Projection adjustments vs sim\n(what the agent changes from the sim and why: player, stat, +/- amount, linked hypothesis, still active y/n)\n\n## Bets: hit / missed and why\n(request id, bet, price, sim_p / joint_p, result, loss category: sim_wrong / late_news / price_chase / combo_leg_bust / variance)\n\n## Results log\n"

def learnings__slug(s):
    return re.sub('[^a-z0-9_]+', '_', str(s or '').lower()).strip('_') or 'unknown'

def path(league, slug):
    return league_dir(league) / learnings__slug(slug) / 'LEARNINGS.md'
SECTIONS = re.findall('^## .+$', TEMPLATE, re.M)

def _upgrade(p):
    """Append any template section an older file lacks (append only, never rewrites)."""
    txt = p.read_text(encoding='utf-8')
    miss = [h for h in SECTIONS if h not in txt]
    if miss:
        blocks = re.split('(?m)^(?=## )', TEMPLATE)
        add = ''.join((b for b in blocks if b.splitlines()[0] in miss))
        with open(p, 'a', encoding='utf-8') as f:
            f.write('\n<!-- template v2 sections added -->\n' + add)

def ensure(league, slug, name=None):
    p = path(league, slug)
    if p.exists():
        _upgrade(p)
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix('.tmp')
        tmp.write_text(TEMPLATE.format(name=name or slug, league=league), encoding='utf-8')
        if not p.exists():
            tmp.replace(p)
        else:
            tmp.unlink()
    return str(p)

def paths_for(g):
    lg = 'nba' if g['lane'] == 'nba' else g['league']
    return {'home': ensure(lg, g['home'], g.get('home_name')), 'away': ensure(lg, g['away'], g.get('away_name'))}

def final(g):
    """-> {"completed", "home", "away"} from ESPN's public summary (no key). Never raises."""
    try:
        import httpx
        if g['lane'] == 'nba':
            url = f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={g['event_id']}'
        else:
            url = f'https://site.api.espn.com/apis/site/v2/sports/soccer/{learnings_SOCCER_SLUG.get(g['league'], g['league'])}/summary?event={g['event_id']}'
        d = httpx.get(url, timeout=20).json()
        comp = ((d.get('header') or {}).get('competitions') or [{}])[0]
        st = (comp.get('status') or {}).get('type') or {}
        res = {'completed': bool(st.get('completed')), 'status': st.get('name')}
        for t in comp.get('competitors') or []:
            try:
                res[t.get('homeAway')] = int(t.get('score'))
            except (TypeError, ValueError):
                res[t.get('homeAway')] = None
        res['box'] = learnings__box(d, comp)
        return res
    except Exception as e:
        return {'completed': False, 'error': f'{type(e).__name__}: {e}'}

def learnings__num(v):
    try:
        m = re.match(r'^[+-]?(?:\d+(?:\.\d*)?|\.\d+)', str(v).strip())
        return float(m.group()) if m else None
    except (TypeError, ValueError):
        return None

def learnings__box(d, comp):
    """ESPN summary -> {"home"|"away": [{"name","id","starter","dnp","min","pts","reb","ast",...}]}. Never raises."""
    out = {}
    try:
        side = {str((t.get('team') or {}).get('id')): t.get('homeAway') for t in comp.get('competitors') or []}
        for tm in (d.get('boxscore') or {}).get('players') or []:
            ha = side.get(str((tm.get('team') or {}).get('id')))
            rows = []
            for st in tm.get('statistics') or []:
                keys = [str(k).lower() for k in st.get('labels') or st.get('keys') or []]
                for a in st.get('athletes') or []:
                    ath = a.get('athlete') or {}
                    r = {'name': ath.get('displayName'), 'id': str(ath.get('id')), 'starter': bool(a.get('starter')), 'dnp': bool(a.get('didNotPlay')) or not a.get('stats')}
                    for k, v in zip(keys, a.get('stats') or []):
                        k = {'minutes': 'min', 'points': 'pts', 'rebounds': 'reb', 'assists': 'ast', '+/-': 'pm', 'plusminus': 'pm', 'plus_minus': 'pm', 'g': 'goals', 'a': 'assists_s', 'sh': 'shots'}.get(k, k)
                        r[k] = learnings__num(v)
                    rows.append(r)
            if ha and rows:
                out[ha] = rows
        if not out:
            for tm in d.get('rosters') or []:
                ha = tm.get('homeAway')
                rows = [{'name': (a.get('athlete') or {}).get('displayName'), 'id': str((a.get('athlete') or {}).get('id')), 'starter': bool(a.get('starter')), 'dnp': not (a.get('starter') or a.get('subbedIn')), **{str(x.get('name') or x.get('abbreviation')).lower(): x.get('value') for x in a.get('stats') or []}} for a in tm.get('roster') or []]
                if ha and rows:
                    out[ha] = rows
    except Exception:
        pass
    return out
STATS = ('pts', 'reb', 'ast')

def _log_box(p, key, rows, ha, day):
    """box_log.jsonl beside LEARNINGS.md: one line per game (idempotent on key). -> all logged games."""
    f = Path(p).parent / 'box_log.jsonl'
    games = []
    if f.exists():
        for ln in f.read_text(encoding='utf-8').splitlines():
            try:
                games.append(json.loads(ln))
            except ValueError:
                pass
    if rows and (not any((x.get('key') == key for x in games))):
        rec = {'key': key, 'day': day, 'side': ha, 'players': rows}
        with open(f, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(rec) + '\n')
        games.append(rec)
    return games

def _with_without(games, rows, top=4, min_n=2):
    """Box-score with/without deltas for this game's top players vs everyone who was OUT tonight or in history."""
    if not rows or not games:
        return []
    stat = 'pts' if any(('pts' in r for r in rows)) else None
    if not stat:
        return []
    core = [r for r in sorted(rows, key=lambda r: -(r.get('min') or 0)) if not r['dnp']][:top]
    played = lambda g, pid: any((x['id'] == pid and (not x['dnp']) for x in g['players']))
    seen = {x['id']: x['name'] for g in games for x in g['players']}
    lines = []
    for x in core:
        for yid, yname in seen.items():
            if yid == x['id']:
                continue
            w = [g for g in games if played(g, x['id']) and played(g, yid)]
            wo = [g for g in games if played(g, x['id']) and (not played(g, yid))]
            if len(w) < min_n or len(wo) < min_n:
                continue

            def avg(gs, k):
                v = [next((p.get(k) for p in g['players'] if p['id'] == x['id'])) for g in gs]
                v = [a for a in v if a is not None]
                return sum(v) / len(v) if v else None
            d = {k: (avg(wo, k) or 0) - (avg(w, k) or 0) for k in STATS + ('min',)}
            lines.append(f'  - {x['name']} without {yname} (n={len(wo)} vs with n={len(w)}): ' + ', '.join((f'{k} {d[k]:+.1f}' for k in STATS + ('min',))))
    return lines[:12]

def _sim_box(packet, side):
    """Per-player sim means from the packet's sim (player_runs or box). -> {name: {stat: mean}}"""
    _, d = _full_packet(packet)
    if not d:
        return {}
    pr = d.get('player_runs') or (d.get('sim') or {}).get('player_runs') or {}
    out = {}
    bx = d.get('box_' + side)
    if not pr and isinstance(bx, list):
        return {r['name']: {k: r.get(k) for k in STATS + ('min',)} for r in bx if isinstance(r, dict) and r.get('name')}
    src = pr.get(side) if isinstance(pr, dict) and side in pr else pr
    if isinstance(src, dict):
        for name, v in src.items():
            if isinstance(v, dict):
                out[name] = {k: sum(x) / len(x) if isinstance(x, list) and x else x for k, x in v.items() if k in STATS + ('min',)}
    return out

def _auto(g, side, res, packet, p, day):
    """Bookie-filled facts for the stub: box vs sim, who was out, splits context, with/without from box_log."""
    rows = (res.get('box') or {}).get(side) or []
    lines = [f'- Split context: {('home' if side == 'home' else 'away')}' + (f', rest {g.get(side + '_rest')}d' if g.get(side + '_rest') is not None else '') + (', back-to-back' if g.get(side + '_b2b') else '')]
    if not rows:
        return lines + ['- Box score: (not available from ESPN)']
    sim = _sim_box(packet, side) if packet else {}
    out = [r['name'] for r in rows if r['dnp']]
    lines.append(f'- Did not play: {', '.join(out) or 'none'}')
    lines.append('- Box vs sim (actual / sim mean):')
    for r in sorted((r for r in rows if not r['dnp']), key=lambda r: -(r.get('min') or r.get('pts') or 0))[:9]:
        sm = sim.get(r['name'], {})
        parts = [f'{k} {r.get(k):g}' + (f'/{sm[k]:.1f}' if isinstance(sm.get(k), (int, float)) else '') for k in ('min',) + STATS if r.get(k) is not None]
        extra = [f'{k} {r[k]}' for k in ('goals', 'assists_s', 'shots', 'totalgoals', 'goalassists') if r.get(k)]
        lines.append(f'  - {r['name']}{(' (S)' if r['starter'] else '')}: {', '.join(parts + extra) or 'played'}')
    games = _log_box(p, g['key'], rows, side, day)
    ww = _with_without(games, rows)
    lines.append(f'- With/without (box_log, {len(games)} games logged): ' + ('' if ww else 'not enough games yet (need 2+ each way)'))
    return lines + ww

def _packet_path(packet):
    """Packet paths are recorded in comms\\inbox; the chair moves them to comms\\done\\packets (or done\\failed) before settle runs."""
    if not packet:
        return packet
    p = Path(packet)
    if p.exists():
        return p
    for sub in ('packets', 'failed', ''):
        q = ROOT / 'comms' / 'done' / sub / p.name if sub else ROOT / 'comms' / 'done' / p.name
        if q.exists():
            return q
    return p

def _full_packet(packet):
    """2026-10-30: a packet_update has no sim; follow new_packet / supersedes to the full game packet."""
    q = _packet_path(packet)
    for _ in range(3):
        try:
            d = json.loads(Path(q).read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            return (q, None)
        if d.get('kind') != 'packet_update':
            return (q, d)
        nxt = d.get('new_packet') or d.get('supersedes')
        if not nxt:
            return (q, d)
        q = _packet_path(nxt)
    return (q, None)

def _expect(packet):
    _, d = _full_packet(packet)
    if not d:
        return None
    e = d.get('expectation') or {}
    if 'home_score' in e:
        m = lambda v: v.get('mean') if isinstance(v, dict) else v
        return f'sim home {m(e.get('home_score'))} - away {m(e.get('away_score'))} (home win {e.get('win_prob_home')}, total {m(e.get('total'))})'
    return f'sim {json.dumps(e)[:160]}' if e else None

def settle(g, packet=None, res=None):
    """Append the results stub to both teams' files. Returns {"done": bool, "why", "paths"}."""
    res = res or final(g)
    if not res.get('completed'):
        return {'done': False, 'why': f'not final yet ({res.get('status') or res.get('error')})'}
    paths = paths_for(g)
    tag = f'<!-- game:{g['key']} -->'
    day = g['tip'].astimezone(ET).strftime('%Y-%m-%d') if g.get('tip') else datetime.now(ET).strftime('%Y-%m-%d')
    for side, p in paths.items():
        txt = Path(p).read_text(encoding='utf-8')
        if tag in txt:
            continue
        opp = g['away_name'] if side == 'home' else g['home_name']
        stub = f'\n## Result {day} {('vs' if side == 'home' else 'at')} {opp}  {tag}\n- Final: {g['away_name']} {res.get('away')} @ {g['home_name']} {res.get('home')}\n- Sim said: {_expect(packet) or '(no packet)'}\n- Packet: {packet or '-'}\n### Auto (bookie)\n' + '\n'.join(_auto(g, side, res, packet, p, day)) + '\n### Agent reasoning\n- Miss vs sim (agent): \n- Coach call held up? (agent): \n- Player tendencies / splits seen (agent): \n- On/off read (agent): \n- Psychology / context (agent): \n- Hypotheses touched: H# +1 for / -1 against, status (agent): \n- Projection adjustments to keep/drop (agent): \n- Kalshi tendency seen (agent): \n- Bets on this game, hit/missed and why (agent): \n'
        with open(p, 'a', encoding='utf-8') as f:
            f.write(stub)
    return {'done': True, 'paths': paths}

# =============================================================================
# SECTION prediction_lock  (from prediction_lock.py)
# =============================================================================
"""Immutable pretip prediction provenance. Does not read markets or execute."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
NBA_SCHEMA = 'line-bookie-prediction-lock/v2'
SOCCER_SCHEMA = 'line-bookie-soccer-prediction-lock/v2'
prediction_lock_CUTOFF_POLICY = 'pretip_inputs_must_not_postdate_tip_or_declared_as_of'

def prediction_lock__sha(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()

def prediction_lock__rows(xs):
    keys = ('name', 'min', 'pts', 'reb', 'ast', 'tpm', 'stl', 'blk', 'tov', 'fgm', 'fga', 'ftm', 'fta', 'oreb', 'dreb', 'fl', 'pf', 'pm')
    return [{k: v for k, v in x.items() if k in keys} for x in xs or []]

def _freshness(sim):
    block = dict(sim.get('data_freshness') or {})
    if not block and sim.get('stale'):
        block = {'ok': False, 'stale': ['unspecified'], 'ages_h': {'unspecified': None}}
    try:
        pass
        return annotate_freshness(block)
    except ImportError:
        return _annotate_freshness_local(block)

def _annotate_freshness_local(block):
    fresh = dict(block or {})
    stale = list(fresh.get('stale') or [])
    ages = fresh.get('ages_h') or {}
    statuses = {}
    for job, age in ages.items():
        if age is None and job not in stale:
            statuses[job] = 'unknown'
        elif job in stale:
            statuses[job] = 'missing' if age is None else 'stale'
        else:
            statuses[job] = 'current'
    if not statuses and (not stale):
        as_of_status = 'unknown'
    elif stale:
        as_of_status = 'stale'
    else:
        as_of_status = 'current'
    fresh['statuses'] = statuses
    fresh['as_of_status'] = as_of_status
    if as_of_status == 'unknown':
        fresh['as_of_honesty'] = 'legacy_or_unchecked'
        fresh['readiness'] = 'unknown_as_of'
    elif as_of_status == 'current' and fresh.get('ok'):
        fresh['readiness'] = 'ready'
    elif as_of_status == 'stale':
        fresh['readiness'] = 'stale_inputs'
    else:
        fresh['readiness'] = 'not_current'
    fresh['coverage_allowed'] = True
    fresh['cutoff_policy'] = prediction_lock_CUTOFF_POLICY
    return fresh

def _input_manifest(sim, schema=None):
    try:
        pass
        content = source_content(sim)
    except ImportError:
        content = {'files': [], 'configs': [], 'reproducibility': 'summary_only', 'note': 'forecast_provenance unavailable in this isolated copy; sha256 is a summary hash only.'}
    material = {'game': {k: sim.get(k) for k in ('event_id', 'date', 'tip', 'home', 'away', 'league', 'kickoff_et', 'event')}, 'options': sim.get('options'), 'injuries_out': sim.get('injuries_out'), 'overrides': sim.get('overrides'), 'role_changes': sim.get('role_changes'), 'readiness_sources': sim.get('readiness_sources'), 'seed': (sim.get('options') or {}).get('seed', sim.get('seed')), 'sims': sim.get('sims')}
    return {'sha256': prediction_lock__sha(material), 'fields': sorted(material.keys()), 'reproducibility': content.get('reproducibility'), 'content': content, 'tip': sim.get('tip') or sim.get('kickoff_et'), 'as_of': (sim.get('data_freshness') or {}).get('checked_at') or sim.get('made_at') or sim.get('as_of'), 'versions': {'lock_schema': schema or NBA_SCHEMA, 'cutoff_policy': prediction_lock_CUTOFF_POLICY}, 'note': 'sha256 hashes selected summary fields. It does not by itself reproduce the sim unless content files were also hashed.'}

def _sample_manifest(sim, coached=None):
    mc = (coached or {}).get('mc') or {}
    raw_pairs = sim.get('score_pairs')
    raw_pr = sim.get('player_runs')
    art = mc.get('runs_artifact') if isinstance(mc, dict) else None
    return {'raw_score_pairs_n': len(raw_pairs or []), 'raw_score_pairs_sha256': prediction_lock__sha(raw_pairs) if raw_pairs is not None else None, 'raw_player_runs_sha256': prediction_lock__sha(raw_pr) if raw_pr is not None else None, 'raw_samples_coherent': sim.get('samples_coherent'), 'score_pair_calibration': sim.get('score_pair_calibration'), 'score_eff_mu': sim.get('score_eff_mu'), 'coached_runs_artifact': art, 'coached_samples_sha256': (art or {}).get('sha256') if isinstance(art, dict) else None}

def payload(sim, coached=None):
    co = coached or {}
    mc = co.get('mc') or {}
    fresh = _freshness(sim)
    market = sim.get('market_prior')
    return {'readiness_sources': sim.get('readiness_sources'), 'schema': NBA_SCHEMA, 'game': {k: sim.get(k) for k in ('event_id', 'date', 'tip', 'home', 'away')}, 'sims': sim.get('sims'), 'seed': (sim.get('options') or {}).get('seed', sim.get('seed')), 'options': sim.get('options'), 'model_config': {'sims': sim.get('sims'), 'seed': (sim.get('options') or {}).get('seed', sim.get('seed')), 'mode': (sim.get('options') or {}).get('mode'), 'rotation': (sim.get('options') or {}).get('rotation'), 'injuries': (sim.get('options') or {}).get('injuries'), 'neutral': (sim.get('options') or {}).get('neutral'), 'total_sd_scale': sim.get('total_sd_scale'), 'score_eff_mu': sim.get('score_eff_mu'), 'samples_coherent': sim.get('samples_coherent')}, 'box_home': prediction_lock__rows(sim.get('box_home')), 'box_away': prediction_lock__rows(sim.get('box_away')), 'home_score': sim.get('home_score') or sim.get('home_pts'), 'away_score': sim.get('away_score') or sim.get('away_pts'), 'coached_game': {k: prediction_lock__rows(co.get(k)) for k in ('lines_home', 'lines_away')}, 'coached_mc': {k: prediction_lock__rows(mc.get(k)) for k in ('box_home', 'box_away')}, 'coached_mc_scores': {'home': mc.get('home_score') or mc.get('home'), 'away': mc.get('away_score') or mc.get('away')}, 'coached_game_scores': {'home': co.get('home_score'), 'away': co.get('away_score')}, 'freshness': fresh, 'stale': sim.get('stale'), 'as_of': fresh.get('checked_at') or sim.get('made_at') or 'unknown', 'input_manifest': _input_manifest(sim), 'sample_manifest': _sample_manifest(sim, co), 'cutoff': {'policy': prediction_lock_CUTOFF_POLICY, 'tip': sim.get('tip'), 'date': sim.get('date')}, 'provenance': {'forecast_kind': 'legacy_market_informed' if market else 'independent', 'independent': not bool(market), 'legacy_market_prior_warning': bool(market)}, 'market_prior': market, 'legacy_market_prior_warning': bool(market)}

def prediction_lock_persist(sim, coached=None):
    p = payload(sim, coached)
    raw = json.dumps(p, sort_keys=True, separators=(',', ':'))
    digest = hashlib.sha256(raw.encode()).hexdigest()
    dest = Path(sim['dir']) / ('prediction_lock_' + digest[:20] + '.json')
    result = {'sha256': digest, 'prediction': p, 'locked_at': datetime.now(timezone.utc).isoformat(), 'phase': 'before_send_to_agent_market_lookup'}
    try:
        with dest.open('x', encoding='utf-8') as f:
            json.dump(result, f, sort_keys=True)
    except FileExistsError:
        old = json.loads(dest.read_text(encoding='utf-8'))
        if old.get('sha256') != digest or old.get('prediction') != p:
            raise ValueError('prediction_lock_tampered')
        result = old
    return dict(result, path=str(dest))

def persist_soccer(sim, coached=None):
    co = coached or {}
    model = sim.get('sim') or {}
    market = model.get('market_prior') if isinstance(model, dict) else None
    market = market or sim.get('market_prior')
    fresh = _freshness(sim)
    p = {'readiness_sources': sim.get('readiness_sources'), 'schema': SOCCER_SCHEMA, 'game': {k: sim.get(k) for k in ('league', 'event', 'date', 'kickoff_et', 'home', 'away')}, 'sim': model, 'coached_sim': co.get('coached_sim'), 'one_coached_match': co.get('match'), 'freshness': fresh, 'as_of': fresh.get('checked_at') or sim.get('made_at') or sim.get('created') or 'unknown', 'input_manifest': _input_manifest(sim, schema=SOCCER_SCHEMA), 'sample_manifest': {'score_dist_sha256': prediction_lock__sha(model.get('score_dist')) if isinstance(model, dict) and model.get('score_dist') is not None else None, 'runs_present': bool(isinstance(model, dict) and model.get('_runs')), 'runs_n': len((model or {}).get('_runs') or [])}, 'cutoff': {'policy': prediction_lock_CUTOFF_POLICY, 'tip': sim.get('kickoff_et'), 'date': sim.get('date')}, 'provenance': {'forecast_kind': 'legacy_market_informed' if market else 'independent', 'independent': not bool(market), 'legacy_market_prior_warning': bool(market)}, 'legacy_market_prior_warning': bool(market), 'seed': sim.get('seed') or (sim.get('options') or {}).get('seed')}
    raw = json.dumps(p, sort_keys=True, separators=(',', ':'), default=str)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    dest = Path(sim['dir']) / ('prediction_lock_' + digest[:20] + '.json')
    result = {'sha256': digest, 'prediction': json.loads(raw), 'locked_at': datetime.now(timezone.utc).isoformat(), 'phase': 'before_soccer_market_lookup'}
    try:
        with dest.open('x', encoding='utf-8') as f:
            json.dump(result, f, sort_keys=True)
    except FileExistsError:
        old = json.loads(dest.read_text(encoding='utf-8'))
        if old.get('sha256') != digest or old.get('prediction') != result['prediction']:
            raise ValueError('soccer_prediction_lock_tampered')
        result = old
    return dict(result, path=str(dest))

# =============================================================================
# SECTION projection_sheet  (from projection_sheet.py)
# =============================================================================
"""Exact projected box-score sheet behind a proposal or a real receipt.

Never regenerates a simulation and never treats a missing receipt as a fill.
Telegram/email sending is out of scope; callers format text and use existing
notification routes themselves.
"""
import json
from pathlib import Path
SHEET_SCHEMA = 'line-bookie-projection-sheet/v1'
ONE_COACHED = 'Single featured coached game: illustrative only, NOT the mean.'

def _lock_ref(packet):
    lock = (packet or {}).get('prediction_lock') or {}
    pred = lock.get('prediction') if isinstance(lock, dict) else {}
    return {'sha256': lock.get('sha256'), 'path': lock.get('path'), 'locked_at': lock.get('locked_at'), 'phase': lock.get('phase'), 'schema': (pred or {}).get('schema') if isinstance(pred, dict) else None}

def projection_sheet__rows(xs):
    out = []
    for row in xs or []:
        if not isinstance(row, dict):
            continue
        out.append({k: row.get(k) for k in ('name', 'min', 'pts', 'reb', 'ast', 'tpm', 'stl', 'blk', 'tov', 'pm', 'g', 'a', 'sh', 'sot', 'xg', 'tkl', 'int', 'offs') if k in row or row.get(k) is not None})
    return out

def _team_score(packet, side):
    key = 'home_score' if side == 'home' else 'away_score'
    raw = packet.get(key) or (packet.get('expectation') or {}).get(key)
    mc = (packet.get('coached_mc') or {}).get(key)
    game = packet.get('coached_game') or packet.get('coached_match') or {}
    one = game.get('home_score') if side == 'home' else game.get('away_score')
    if one is None and side == 'home':
        one = game.get('final')[0] if isinstance(game.get('final'), (list, tuple)) and game.get('final') else None
    if one is None and side == 'away':
        one = game.get('final')[1] if isinstance(game.get('final'), (list, tuple)) and len(game.get('final') or []) > 1 else None
    if one is None and isinstance(game.get('final'), dict):
        one = game['final'].get('home' if side == 'home' else 'away')
    soccer = (packet.get('sim') or {}).get('mean') or {}
    if raw is None and soccer:
        raw = soccer.get('home_goals' if side == 'home' else 'away_goals')
    return {'raw_mc': raw, 'coached_mc': mc, 'one_coached_game': one}

def _has_projection(packet):
    return bool(packet.get('box_home') or packet.get('box_away') or packet.get('sim') or (packet.get('expectation') or {}).get('home_score') or ((packet.get('prediction_lock') or {}).get('prediction') or {}).get('box_home'))

def _layers(packet):
    game = packet.get('coached_game') or {}
    mc = packet.get('coached_mc') or {}
    soccer_game = packet.get('coached_match') or packet.get('one_coached_match') or {}
    adopted = packet.get('adopted_projection')
    layers = {'raw_mc': {'label': 'Raw uncoached Monte Carlo average (distribution mean, not one game)', 'home': projection_sheet__rows(packet.get('box_home')), 'away': projection_sheet__rows(packet.get('box_away')), 'team_score': {'home': _team_score(packet, 'home')['raw_mc'], 'away': _team_score(packet, 'away')['raw_mc']}}, 'coached_mc': {'label': 'Coached Monte Carlo average (distribution mean, not one game)', 'home': projection_sheet__rows(mc.get('box_home')), 'away': projection_sheet__rows(mc.get('box_away')), 'team_score': {'home': _team_score(packet, 'home')['coached_mc'], 'away': _team_score(packet, 'away')['coached_mc']}}, 'one_coached_game': {'label': ONE_COACHED, 'not_the_mean': True, 'home': projection_sheet__rows(game.get('lines_home') or (soccer_game.get('stats') or {}).get('home')), 'away': projection_sheet__rows(game.get('lines_away') or (soccer_game.get('stats') or {}).get('away')), 'team_score': {'home': _team_score(packet, 'home')['one_coached_game'], 'away': _team_score(packet, 'away')['one_coached_game']}}}
    if isinstance(adopted, dict) and adopted.get('status') not in (None, 'missing'):
        box = adopted.get('adopted') if 'adopted' in adopted else adopted
        if isinstance(box, dict):
            layers['final_agent_adopted'] = {'label': 'Agent-adopted final premarket box (explicit ingestion, not synthesized)', 'home': projection_sheet__rows(box.get('home') or box.get('box_home') or (box.get('box') or {}).get('home')), 'away': projection_sheet__rows(box.get('away') or box.get('box_away') or (box.get('box') or {}).get('away')), 'source': adopted.get('source') or box.get('source'), 'revision': adopted.get('revision')}
    else:
        layers['final_agent_adopted'] = adopted if isinstance(adopted, dict) else {'status': 'missing', 'reason': 'not_supplied', 'synthesized': False}
    return layers

def _iter_legs(proposal):
    proposal = proposal or {}
    for row in proposal.get('candidates') or []:
        yield row
    for parlay in proposal.get('parlays') or []:
        for leg in parlay.get('legs') or []:
            yield dict(leg, parlay_kind=parlay.get('kind'), parlay_size=parlay.get('size'))

def _highlight(layers, proposal):
    marks = []
    for leg in _iter_legs(proposal):
        player = leg.get('player')
        if not player:
            continue
        stat = leg.get('stat')
        side = leg.get('team_side')
        found = {}
        for name, layer in layers.items():
            if not isinstance(layer, dict):
                continue
            rows = (layer.get(side) if side in ('home', 'away') else None) or []
            if not rows:
                rows = list(layer.get('home') or []) + list(layer.get('away') or [])
            hit = next((r for r in rows if r.get('name') == player), None)
            if hit is not None:
                found[name] = hit.get(stat) if stat else hit
        marks.append({'player': player, 'team_side': side, 'stat': stat, 'threshold': leg.get('desired_threshold', leg.get('threshold')), 'layer_values': found, 'parlay_kind': leg.get('parlay_kind')})
    return marks

def packet_from_lock(lock):
    """Rebuild a packet-like view from an immutable lock. Never resims."""
    if not isinstance(lock, dict):
        return {}
    pred = lock.get('prediction') if isinstance(lock.get('prediction'), dict) else {}
    game = pred.get('game') if isinstance(pred.get('game'), dict) else {}
    mc = pred.get('coached_mc') if isinstance(pred.get('coached_mc'), dict) else {}
    packet = dict(game)
    packet.update({k: pred.get(k) for k in ('box_home', 'box_away', 'home_score', 'away_score', 'sim', 'expectation', 'coached_game', 'coached_match', 'one_coached_match', 'adopted_projection') if pred.get(k) is not None})
    if mc:
        packet['coached_mc'] = mc if mc.get('box_home') is not None or mc.get('box_away') is not None else {'box_home': mc.get('box_home'), 'box_away': mc.get('box_away')}
    if pred.get('coached_game') and (not packet.get('coached_game')):
        packet['coached_game'] = pred.get('coached_game')
    packet['prediction_lock'] = lock
    return packet

def projection_sheet__load_json(path):
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None

def resolve_locked_packet(request, receipt=None):
    """Find the locked projection. Ignores updated/resim fields. Never simulates."""
    request = request or {}
    receipt = receipt or {}
    for banned in ('updated_projection', 'resim', 'resimulated', 'new_forecast', 'post_odds_sheet'):
        request = {k: v for k, v in request.items() if k != banned} if isinstance(request, dict) else {}

    def from_obj(obj):
        if not isinstance(obj, dict):
            return None
        if obj.get('box_home') or obj.get('box_away') or obj.get('sim') or obj.get('prediction_lock'):
            if obj.get('prediction_lock') and (not (obj.get('box_home') or obj.get('sim'))):
                rebuilt = packet_from_lock(obj['prediction_lock'] if isinstance(obj['prediction_lock'], dict) else {})
                if _has_projection(rebuilt):
                    return rebuilt
            return obj
        if obj.get('prediction') and obj.get('sha256'):
            return packet_from_lock(obj)
        return None
    for candidate in (request.get('packet'), request.get('prediction_lock') if isinstance(request.get('prediction_lock'), dict) else None, receipt.get('packet')):
        got = from_obj(candidate)
        if got:
            return got
    lock = request.get('prediction_lock')
    if isinstance(lock, str):
        loaded = projection_sheet__load_json(lock)
        got = from_obj(loaded)
        if got:
            if loaded and (not got.get('prediction_lock', {}).get('path')):
                got.setdefault('prediction_lock', loaded).setdefault('path', lock)
            return got
    for key in ('packet_dir', 'packet_path', 'dir'):
        raw = request.get(key) or (receipt.get('received') or {}).get(key)
        if not raw:
            continue
        path = Path(raw)
        if path.is_dir():
            for name in ('packet.json', 'sim.json', 'game_package.json'):
                loaded = projection_sheet__load_json(path / name)
                got = from_obj(loaded)
                if got:
                    got.setdefault('packet_dir', str(path))
                    return got
            locks = sorted(path.glob('prediction_lock_*.json'))
            if locks:
                loaded = projection_sheet__load_json(locks[-1])
                got = from_obj(loaded)
                if got:
                    got.setdefault('packet_dir', str(path))
                    return got
        elif path.is_file():
            loaded = projection_sheet__load_json(path)
            got = from_obj(loaded)
            if got:
                return got
    existing = request.get('projection_sheet') or receipt.get('projection_sheet')
    if isinstance(existing, dict) and existing.get('layers') and (existing.get('regenerate_after_odds') is False):
        layers = existing.get('layers') or {}
        raw = layers.get('raw_mc') or {}
        mc = layers.get('coached_mc') or {}
        one = layers.get('one_coached_game') or {}
        return {'box_home': raw.get('home'), 'box_away': raw.get('away'), 'coached_mc': {'box_home': mc.get('home'), 'box_away': mc.get('away'), 'home_score': (mc.get('team_score') or {}).get('home'), 'away_score': (mc.get('team_score') or {}).get('away')}, 'coached_game': {'lines_home': one.get('home'), 'lines_away': one.get('away'), 'home_score': (one.get('team_score') or {}).get('home'), 'away_score': (one.get('team_score') or {}).get('away')}, 'home_score': (raw.get('team_score') or {}).get('home'), 'away_score': (raw.get('team_score') or {}).get('away'), 'prediction_lock': existing.get('prediction_lock') or {}, 'adopted_projection': layers.get('final_agent_adopted') if isinstance(layers.get('final_agent_adopted'), dict) else None}
    return {}

def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

def classify_receipt(receipt):
    """Map a real receipt to placed / partial / accepted_unfilled / rejected.

    Distinguishes filled exposure from mere order acceptance.
    """
    if not receipt:
        return {'status': 'no_receipt', 'warning': 'No real receipt. Do not treat this as confirmed.', 'accepted': False, 'fill_exposure': {'filled_count': None, 'requested_count': None, 'remaining_count': None, 'filled': False}}
    st = str(receipt.get('status') or '').lower()
    requested = _as_int(receipt.get('requested_count', receipt.get('count')))
    filled = _as_int(receipt.get('filled_count'))
    remaining = _as_int(receipt.get('remaining_count'))
    order = (receipt.get('result') or {}).get('order') or {}
    if remaining is None:
        remaining = _as_int(order.get('remaining_count'))
    if filled is None and requested is not None and (remaining is not None):
        filled = max(0, requested - remaining)
    if filled is None and (st == 'filled' or order.get('status') == 'executed'):
        filled = requested
    if filled is None and st in ('resting', 'accepted'):
        filled = 0
    if remaining is None and requested is not None and (filled is not None):
        remaining = max(0, requested - filled)
    accepted = bool((receipt.get('result') or {}).get('ok')) or st in ('filled', 'resting', 'accepted', 'partial', 'partially_filled')
    if st in ('error', 'rejected', 'refused'):
        accepted = False
        status, warning = ('rejected', receipt.get('reason') or receipt.get('error') or 'Receipt rejected or refused.')
    elif st == 'validated' and receipt.get('dry_run'):
        accepted = False
        status, warning = ('validated_not_sent', 'Dry-run validation is not order acceptance or filled exposure.')
    elif filled is not None and requested not in (None, 0) and (0 < filled < requested):
        status, warning = ('partial', 'Receipt shows a partial fill. Not a full confirmation.')
    elif st == 'filled' or (filled is not None and requested not in (None, 0) and (filled >= requested)):
        status, warning = ('placed', None)
    elif accepted and filled in (0, None) and (st in ('resting', 'accepted')):
        status, warning = ('accepted_unfilled', 'Order was accepted but has no filled exposure yet.')
    else:
        status, warning = ('unconfirmed_receipt_status', 'Receipt status is not a fill confirmation.')
    return {'status': status, 'warning': warning, 'accepted': accepted, 'fill_exposure': {'filled_count': filled, 'requested_count': requested, 'remaining_count': remaining, 'filled': bool(filled) and (requested in (None, 0) or filled >= requested), 'partial': bool(filled) and requested not in (None, 0) and (filled < requested)}, 'acceptance': {'accepted': accepted, 'order_status': st or order.get('status'), 'note': 'Acceptance is not filled exposure.'}}

def build_proposal_sheet(packet, proposal=None):
    packet = packet or {}
    lock = _lock_ref(packet)
    card = packet.get('readiness_card') or readiness_card(packet)
    if not _has_projection(packet):
        return {'readiness_card': card, 'schema': SHEET_SCHEMA, 'mode': 'proposal', 'status': 'missing_projection', 'warning': 'No locked or packet projection is attached. Do not invent or regenerate a sim after seeing odds.', 'prediction_lock': lock, 'regenerate_after_odds': False}
    layers = _layers(packet)
    return {'readiness_card': card, 'schema': SHEET_SCHEMA, 'mode': 'proposal', 'status': 'proposal', 'note': 'Adjustable proposal attached to the locked projection. This is not a filled bet.', 'prediction_lock': lock, 'regenerate_after_odds': False, 'game': {k: packet.get(k) for k in ('event_id', 'date', 'tip', 'home', 'away', 'league', 'kickoff_et') if packet.get(k) is not None}, 'layers': layers, 'selected_legs': _highlight(layers, proposal), 'one_coached_game_disclaimer': ONE_COACHED}

def build_receipt_sheet(packet, receipt, proposal=None):
    sheet = build_proposal_sheet(packet, proposal)
    info = classify_receipt(receipt)
    if sheet.get('status') != 'missing_projection':
        sheet['status'] = info['status']
    if info.get('warning') and sheet.get('status') != 'missing_projection':
        sheet['warning'] = info['warning']
    elif info.get('warning') and sheet.get('status') == 'missing_projection':
        sheet['warning'] = sheet.get('warning')
    sheet['mode'] = 'receipt'
    sheet['note'] = 'Confirmed only from the real receipt; the locked projection was not regenerated.'
    sheet['receipt'] = None if not receipt else {'status': receipt.get('status'), 'id': receipt.get('id') or receipt.get('order_id'), 'ticker': receipt.get('combo_ticker') or receipt.get('ticker'), 'filled_count': info['fill_exposure']['filled_count'], 'requested_count': info['fill_exposure']['requested_count'], 'remaining_count': info['fill_exposure']['remaining_count'], 'reason': receipt.get('reason') or receipt.get('error')}
    sheet['fill_exposure'] = info['fill_exposure']
    sheet['acceptance'] = info.get('acceptance') or {'accepted': info.get('accepted'), 'note': 'Acceptance is not filled exposure.'}
    sheet['prediction_lock'] = _lock_ref(packet)
    sheet['regenerate_after_odds'] = False
    return sheet

def attach_locked_sheet(rc, request=None):
    """Attach the exact locked sheet to a receipt object before persist/notify."""
    rc = rc if isinstance(rc, dict) else {}
    request = request if isinstance(request, dict) else rc.get('received') or {}
    existing = None
    for cand in (request.get('projection_sheet'), rc.get('projection_sheet')):
        if isinstance(cand, dict) and cand.get('layers') and (cand.get('regenerate_after_odds') is False):
            existing = cand
            break
    packet = resolve_locked_packet(request, rc)
    proposal = request.get('proposal') or request.get('sports_proposals')
    if existing and existing.get('layers'):
        sheet = dict(existing)
        info = classify_receipt(rc)
        sheet['mode'] = 'receipt'
        if sheet.get('status') != 'missing_projection':
            sheet['status'] = info['status']
        if info.get('warning') and sheet.get('status') != 'missing_projection':
            sheet['warning'] = info['warning']
        sheet['fill_exposure'] = info['fill_exposure']
        sheet['acceptance'] = info.get('acceptance')
        sheet['receipt'] = {'status': rc.get('status'), 'id': rc.get('id'), 'ticker': rc.get('combo_ticker') or rc.get('ticker'), 'filled_count': info['fill_exposure']['filled_count'], 'requested_count': info['fill_exposure']['requested_count'], 'remaining_count': info['fill_exposure']['remaining_count'], 'reason': rc.get('reason')}
        sheet['regenerate_after_odds'] = False
        sheet['note'] = 'Confirmed only from the real receipt; the locked projection was not regenerated.'
    else:
        sheet = build_receipt_sheet(packet, rc, proposal)
    rc['readiness_card'] = sheet.get('readiness_card') or readiness_card(packet)
    sheet['readiness_card'] = rc['readiness_card']
    rc['projection_sheet'] = sheet
    rc['fill_exposure'] = sheet.get('fill_exposure')
    rc['acceptance'] = sheet.get('acceptance')
    folder = request.get('packet_dir') or request.get('dir') or packet.get('packet_dir') or packet.get('dir')
    if folder and proposal:
        try:
            pass
            persist_proposal(folder, proposal, source=request.get('proposal_source') or 'agent', lock_sha=(sheet.get('prediction_lock') or {}).get('sha256'))
        except Exception:
            pass
    return rc

def format_text(sheet, include_readiness=True):
    """Plain-text addon for chat or an existing Telegram formatter. Does not send."""
    sheet = sheet or {}
    lines = ([readiness_text(sheet.get('readiness_card'))] if include_readiness else []) + [f'Projection sheet ({sheet.get('mode')}/{sheet.get('status')})']
    lock = sheet.get('prediction_lock') or {}
    if lock.get('sha256'):
        lines.append(f'Locked prediction {lock.get('sha256')[:20]} phase={lock.get('phase')}')
    if sheet.get('warning'):
        lines.append('WARNING: ' + str(sheet['warning']))
    acc = sheet.get('acceptance') or {}
    fe = sheet.get('fill_exposure') or {}
    if fe or acc:
        lines.append(f'Acceptance={acc.get('accepted')} filled_exposure={fe.get('filled_count')}/{fe.get('requested_count')} remaining={fe.get('remaining_count')}')
    if sheet.get('one_coached_game_disclaimer'):
        lines.append(sheet['one_coached_game_disclaimer'])
    for mark in sheet.get('selected_legs') or []:
        lines.append(f'Leg {mark.get('player')} {mark.get('stat')} {mark.get('threshold')} raw={(mark.get('layer_values') or {}).get('raw_mc')} coached_mc={(mark.get('layer_values') or {}).get('coached_mc')}')
    lines.append('Do not regenerate the projection after odds.')
    return '\n'.join(lines)

# =============================================================================
# SECTION layer_eval  (from layer_eval.py)
# =============================================================================
"""Controlled comparison of forecast layers across games.

Compares raw MC, coached MC, coaching/timeout rules, and the final agent-adopted
projection against later actuals. Dixon-Coles is an independent benchmark, not a
rules layer. The single featured coached game is kept as an illustration, not a
probability forecast. Paired comparisons require the same full input fingerprint.

No coaching spend. Games are grouped; future leakage is excluded via the
forward-grading classifier when available. Insufficient truth is reported
honestly rather than filled in.
"""
from collections import defaultdict
try:
    pass
except ImportError:
    FG = None
FORECAST_LAYERS = ('raw_mc', 'coached_mc', 'rules', 'final_agent')
ILLUSTRATION = 'one_coached_game'
MIN_GROUP_N = 5

def layer_eval__num(v):
    if isinstance(v, dict) and 'mean' in v:
        v = v.get('mean')
    try:
        val = float(v)
    except (TypeError, ValueError):
        return None
    if val != val:
        return None
    return val

def _team_pair(obj):
    if not isinstance(obj, dict):
        return (None, None)
    if 'team_score' in obj and isinstance(obj['team_score'], dict):
        ts = obj['team_score']
        return (layer_eval__num(ts.get('home')), layer_eval__num(ts.get('away')))
    home = layer_eval__num(obj.get('home_score') if 'home_score' in obj else obj.get('home'))
    away = layer_eval__num(obj.get('away_score') if 'away_score' in obj else obj.get('away'))
    if home is None and isinstance(obj.get('expected_goals'), dict):
        home = layer_eval__num(obj['expected_goals'].get('home'))
        away = layer_eval__num(obj['expected_goals'].get('away'))
    return (home, away)

def _margin(home, away):
    if home is None or away is None:
        return None
    return home - away

def extract_rules(packet):
    """Coaching/timeout rules layer only. Dixon-Coles is not a rules layer."""
    packet = packet or {}
    cg = packet.get('coached_game') or packet.get('coached_match') or {}
    effect = cg.get('rules_effect') or packet.get('rules_effect')
    if isinstance(effect, dict) and int(effect.get('games') or 0) > 0 and (effect.get('margin_home_with_rules') is not None):
        return {'status': 'present', 'kind': 'timeout_rules_paired_margin', 'label': 'Paired timeout-rules margin estimate', 'not_full_box': True, 'not_probability_forecast': True, 'not_dixon_coles': True, 'margin': layer_eval__num(effect.get('margin_home_with_rules')), 'margin_without': layer_eval__num(effect.get('margin_home_without')), 'delta_home': layer_eval__num(effect.get('delta_home')), 'games': effect.get('games'), 'home': None, 'away': None}
    explicit = packet.get('rules_forecast')
    if isinstance(explicit, dict) and explicit.get('status') != 'missing':
        kind = explicit.get('kind') or 'explicit_rules_forecast'
        if 'dixon' in str(kind).lower() or 'dixon' in str(explicit.get('label') or '').lower():
            return {'status': 'missing', 'reason': 'dixon_coles_is_independent_benchmark_not_rules', 'home': None, 'away': None}
        h, a = _team_pair(explicit)
        return {'status': 'present', 'kind': kind, 'label': explicit.get('label') or 'Explicit timeout/coaching rules forecast', 'not_dixon_coles': True, 'home': h, 'away': a, 'margin': _margin(h, a) if h is not None else layer_eval__num(explicit.get('margin'))}
    return {'status': 'missing', 'reason': 'no_timeout_or_coaching_rules_layer', 'home': None, 'away': None}

def extract_benchmark(packet):
    """Independent labeled benchmark (Dixon-Coles). Not coaching rules and not ensembled here."""
    packet = packet or {}
    cg = packet.get('coached_game') or packet.get('coached_match') or {}
    bench = None
    for src in (packet.get('sim'), packet.get('expectation'), packet, cg.get('mc'), packet.get('coached_mc')):
        if isinstance(src, dict):
            b = (src.get('benchmarks') or {}).get('dixon_coles')
            if isinstance(b, dict) and b.get('status') in ('ok', 'fitted'):
                bench = b
                break
    if not bench:
        explicit = packet.get('independent_forecast') or packet.get('independent_benchmark')
        if isinstance(explicit, dict) and explicit.get('status') != 'missing':
            h, a = _team_pair(explicit)
            return {'status': 'present', 'kind': explicit.get('kind') or 'independent_benchmark', 'label': explicit.get('label') or 'Independent benchmark (not coaching rules)', 'not_coaching_rules': True, 'home': h, 'away': a, 'margin': _margin(h, a) if h is not None else layer_eval__num(explicit.get('margin'))}
        return {'status': 'missing', 'reason': 'no_independent_benchmark_layer', 'not_coaching_rules': True, 'home': None, 'away': None}
    return {'status': 'present', 'kind': 'dixon_coles_goals_timedecay', 'label': 'Independent Dixon-Coles goals benchmark (not coaching rules, not ensembled)', 'not_full_box': True, 'not_coaching_rules': True, 'not_ensembled': True, 'probs': {'home': layer_eval__num(bench.get('p_home')), 'draw': layer_eval__num(bench.get('p_draw')), 'away': layer_eval__num(bench.get('p_away'))}, 'home': layer_eval__num(bench.get('lambda_home')), 'away': layer_eval__num(bench.get('lambda_away')), 'as_of': bench.get('as_of'), 'target': bench.get('target') or 'goals_not_xg'}

def extract_adopted(adopted):
    if not isinstance(adopted, dict) or adopted.get('status') == 'missing' or adopted.get('synthesized'):
        return {'status': 'missing', 'reason': (adopted or {}).get('reason') or 'not_supplied', 'home': None, 'away': None}
    body = adopted.get('adopted') if isinstance(adopted.get('adopted'), dict) else adopted
    h, a = _team_pair(body)
    if h is None and a is None:
        h, a = _team_pair(body.get('team_score') or {})
    if h is None:
        h = layer_eval__num(body.get('home_score'))
        a = layer_eval__num(body.get('away_score'))
    return {'status': 'present', 'kind': 'final_agent_adopted', 'home': h, 'away': a, 'margin': _margin(h, a), 'source': adopted.get('source')}

def extract_illustration(packet):
    game = (packet or {}).get('coached_game') or (packet or {}).get('coached_match') or {}
    h = layer_eval__num(game.get('home_score') if 'home_score' in game else game.get('home'))
    a = layer_eval__num(game.get('away_score') if 'away_score' in game else game.get('away'))
    return {'status': 'present' if h is not None and a is not None else 'missing', 'kind': ILLUSTRATION, 'label': 'Single featured coached game: illustration, not a probability forecast', 'not_probability_forecast': True, 'not_the_mean': True, 'home': h, 'away': a, 'margin': _margin(h, a)}

def extract_layers(packet, actual=None, adopted=None):
    packet = packet or {}
    try:
        pass
        cmp_ = autopsy_layers_build(packet, actual, adopted=adopted)
        layers = (cmp_ or {}).get('layers') or {}
    except Exception:
        layers = {}
        cmp_ = None
    raw = layers.get('raw_mc') or {}
    coached = layers.get('coached_mc') or {}
    raw_h, raw_a = _team_pair(raw)
    if raw_h is None:
        raw_h, raw_a = _team_pair({'home': (packet.get('home_score') or packet.get('expectation') or {}).get('home') if False else packet.get('home_score'), 'away': packet.get('away_score')})
        exp = packet.get('expectation') or {}
        if raw_h is None:
            raw_h, raw_a = (layer_eval__num(exp.get('home_score') or exp.get('home')), layer_eval__num(exp.get('away_score') or exp.get('away')))
            if raw_h is None:
                raw_h = layer_eval__num(packet.get('home_score'))
                raw_a = layer_eval__num(packet.get('away_score'))
    c_h, c_a = _team_pair(coached)
    if c_h is None:
        mc = packet.get('coached_mc') or {}
        c_h = layer_eval__num(mc.get('home_score') if 'home_score' in mc else (mc.get('home') or {}).get('mean') if isinstance(mc.get('home'), dict) else mc.get('home'))
        c_a = layer_eval__num(mc.get('away_score') if 'away_score' in mc else (mc.get('away') or {}).get('mean') if isinstance(mc.get('away'), dict) else mc.get('away'))
    act = actual or {}
    if isinstance(act.get('score'), dict):
        ah, aa = (layer_eval__num(act['score'].get('home')), layer_eval__num(act['score'].get('away')))
    else:
        ah = layer_eval__num(act.get('home') if not isinstance(act.get('home'), list) else None)
        aa = layer_eval__num(act.get('away') if not isinstance(act.get('away'), list) else None)
        if ah is None and isinstance(act.get('final'), dict):
            ah, aa = (layer_eval__num(act['final'].get('home')), layer_eval__num(act['final'].get('away')))
    truth = 'present' if ah is not None and aa is not None else 'missing'
    out = {'raw_mc': {'status': 'present' if raw_h is not None else 'missing', 'kind': 'raw_mc', 'home': raw_h, 'away': raw_a, 'margin': _margin(raw_h, raw_a)}, 'coached_mc': {'status': 'present' if c_h is not None else 'missing', 'kind': 'coached_mc', 'home': c_h, 'away': c_a, 'margin': _margin(c_h, c_a)}, 'rules': extract_rules(packet), 'independent_benchmark': extract_benchmark(packet), 'final_agent': extract_adopted(adopted if adopted is not None else packet.get('adopted_projection')), ILLUSTRATION: extract_illustration(packet), 'actual': {'home': ah, 'away': aa, 'margin': _margin(ah, aa), 'truth': truth}}
    return out

def _input_fingerprint(packet):
    packet = packet or {}
    lock = packet.get('prediction_lock') or {}
    pred = lock.get('prediction') if isinstance(lock.get('prediction'), dict) else {}
    return lock.get('sha256') or pred.get('lock_sha256') or packet.get('input_fingerprint') or packet.get('seed_fingerprint')

def layer_eval__classify(packet, actual):
    if True is None:
        return {'status': 'eligible', 'truth': 'present' if actual and actual.get('truth') == 'present' else 'unknown'}
    lock = (packet or {}).get('prediction_lock') or {}
    pred = lock.get('prediction') if isinstance(lock.get('prediction'), dict) else {}
    fresh = pred.get('freshness') or (packet or {}).get('data_freshness') or {}
    cutoff = pred.get('cutoff') if isinstance(pred.get('cutoff'), dict) else {}
    return classify_example({'tip': cutoff.get('tip') or packet.get('tip') or packet.get('kickoff_et'), 'date': cutoff.get('date') or packet.get('date') or packet.get('game_date'), 'as_of': pred.get('as_of') or lock.get('locked_at') or fresh.get('checked_at'), 'source_as_of': fresh.get('checked_at') or pred.get('as_of'), 'forecast_kind': (pred.get('provenance') or {}).get('forecast_kind'), 'constructed_from_current_files': bool(pred.get('constructed_from_current_files')), 'locked_at': lock.get('locked_at')}, actual=actual)

def _abs_err(pred, actual):
    if pred is None or actual is None:
        return None
    return abs(actual - pred)

def evaluate_game(packet, actual=None, adopted=None):
    layers = extract_layers(packet, actual=actual, adopted=adopted)
    clf = layer_eval__classify(packet or {}, layers.get('actual'))
    truth = layers['actual'].get('truth')
    if clf.get('status') == getattr(True, 'UNUSABLE', 'unusable_retrospective'):
        status = 'excluded_leakage_or_retrospective'
    elif truth != 'present':
        status = 'insufficient_truth'
    elif clf.get('status') == getattr(True, 'LEGACY', 'legacy_as_of_unknown'):
        status = 'legacy_as_of_unknown'
    else:
        status = 'comparable'
    act = layers['actual']
    errors = {}
    for name in FORECAST_LAYERS:
        layer = layers[name]
        if layer.get('status') != 'present':
            errors[name] = {'status': layer.get('status'), 'reason': layer.get('reason')}
            continue
        row = {'status': 'ok', 'kind': layer.get('kind')}
        if layer.get('home') is not None:
            row['abs_home'] = _abs_err(layer.get('home'), act.get('home'))
            row['abs_away'] = _abs_err(layer.get('away'), act.get('away'))
            row['abs_total'] = _abs_err((layer.get('home') or 0) + (layer.get('away') or 0), None if act.get('home') is None else act['home'] + act['away'])
        if layer.get('margin') is not None:
            row['abs_margin'] = _abs_err(layer.get('margin'), act.get('margin'))
        if layer.get('probs') and act.get('home') is not None and (act.get('away') is not None):
            outcome = 'home' if act['home'] > act['away'] else 'away' if act['away'] > act['home'] else 'draw'
            row['outcome'] = outcome
            row['brier_three_way'] = sum(((layer['probs'].get(k, 0.0) - (1.0 if k == outcome else 0.0)) ** 2 for k in ('home', 'draw', 'away')))
        errors[name] = row
    featured = layers[ILLUSTRATION]
    featured_err = None
    if featured.get('status') == 'present' and truth == 'present':
        featured_err = {'abs_home': _abs_err(featured.get('home'), act.get('home')), 'abs_away': _abs_err(featured.get('away'), act.get('away')), 'abs_margin': _abs_err(featured.get('margin'), act.get('margin')), 'note': 'Illustration only; not entered as a probability forecast.'}
    return {'status': status, 'classification': clf, 'game_key': (packet or {}).get('game_key') or (packet or {}).get('event_id') or (packet or {}).get('event'), 'input_fingerprint': _input_fingerprint(packet), 'layers': layers, 'errors': errors, 'featured_illustration': {'layer': featured, 'errors': featured_err}, 'independent_benchmark': layers.get('independent_benchmark'), 'paired_ready': bool(_input_fingerprint(packet)), 'causal_claim': False, 'claim': None}

def _mean(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None
    return round(sum(xs) / len(xs), 4)

def evaluate_collection(records, as_of=None):
    """Group games and score forecast layers. records: [{packet, actual, adopted}, ...]."""
    games = []
    skipped = []
    by_key = defaultdict(list)
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        packet = rec.get('packet') or rec
        ev = evaluate_game(packet, actual=rec.get('actual'), adopted=rec.get('adopted'))
        if ev['status'] == 'excluded_leakage_or_retrospective':
            skipped.append({'game_key': ev.get('game_key'), 'reason': ev['status']})
            continue
        games.append(ev)
        if ev.get('game_key'):
            by_key[ev['game_key']].append(ev)
    grouped = {k: len(v) for k, v in by_key.items()}
    layer_stats = {}
    for name in FORECAST_LAYERS:
        rows = [g['errors'].get(name) or {} for g in games if g['status'] == 'comparable']
        present = [r for r in rows if r.get('status') == 'ok']
        layer_stats[name] = {'n_comparable': len(present), 'n_missing_layer': sum((1 for r in rows if r.get('status') != 'ok')), 'mae_home': _mean([r.get('abs_home') for r in present]), 'mae_away': _mean([r.get('abs_away') for r in present]), 'mae_margin': _mean([r.get('abs_margin') for r in present]), 'mae_total': _mean([r.get('abs_total') for r in present]), 'mean_brier_three_way': _mean([r.get('brier_three_way') for r in present])}
        if len(present) < MIN_GROUP_N:
            layer_stats[name]['evidence'] = 'insufficient_group_n'
            layer_stats[name]['note'] = f'Only {len(present)} comparable games; do not treat MAE as a stable ranking.'
        else:
            layer_stats[name]['evidence'] = 'grouped'
    paired = []
    by_fp = defaultdict(list)
    for g in games:
        fp = g.get('input_fingerprint')
        if fp:
            by_fp[fp].append(g)
    for fp, rows in by_fp.items():
        if len(rows) >= 1:
            g = rows[0]
            if g['status'] != 'comparable':
                continue
            errs = {name: (g['errors'].get(name) or {}).get('abs_margin') for name in FORECAST_LAYERS if (g['errors'].get(name) or {}).get('status') == 'ok'}
            if len(errs) >= 2:
                paired.append({'input_fingerprint': fp, 'game_key': g.get('game_key'), 'abs_margin': errs})
    n_truth = sum((1 for g in games if (g.get('layers') or {}).get('actual', {}).get('truth') == 'present'))
    return {'n_records': len(records or []), 'n_grouped_games': len(by_key) or len(games), 'n_evaluated': len(games), 'n_comparable': sum((1 for g in games if g['status'] == 'comparable')), 'n_insufficient_truth': sum((1 for g in games if g['status'] == 'insufficient_truth')), 'n_legacy': sum((1 for g in games if g['status'] == 'legacy_as_of_unknown')), 'n_excluded_leakage': len(skipped), 'n_with_truth': n_truth, 'games_per_key': grouped, 'layer_stats': layer_stats, 'paired_same_input': {'n': len(paired), 'rows': paired[:50], 'note': 'Paired rows require the same full input fingerprint. Descriptive only; no causal claim.', 'causal_claim': False}, 'featured_illustration': {'used_as_probability_forecast': False, 'note': 'The single featured coached game is displayed per game but excluded from layer rankings.'}, 'skipped': skipped[:20], 'as_of': as_of, 'no_coaching_spend': True, 'claim': None, 'caveats': ['MAE differences are descriptive, not a license to retune live models.', 'Insufficient truth is reported; missing actuals are not imputed.', 'Do not read a single featured coached box as a probability.']}

def layer_eval_evaluate_from_autopsy(packet, actual=None, graded=None, adopted=None, prior=None):
    """Per-game hook plus optional cross-game summary from prior autopsy rows."""
    this_game = evaluate_game(packet, actual=actual, adopted=adopted)
    prior = list(prior or [])
    records = prior + [{'packet': packet, 'actual': actual, 'adopted': adopted}]
    summary = evaluate_collection(records)
    return {'this_game': this_game, 'across_games': summary, 'tickets_noted': len(graded or []), 'note': 'Featured coached game is illustration-only. No coaching is invoked here.'}

# =============================================================================
# SECTION forward_grading  (from forward_grading.py)
# =============================================================================
"""Forward-only grading of locked predictions against later outcomes.

A present-day roster or stats file is not a pretip snapshot of a past game.
Examples without a declared as-of are kept as legacy (honest unknown) rather
than counted as clean forward tests. This module does not fetch, write
production logs, or invent accuracy claims when eligible rows are insufficient.
"""
import math
from datetime import datetime, timezone
ELIGIBLE = 'eligible'
LEGACY = 'legacy_as_of_unknown'
UNUSABLE = 'unusable_retrospective'
MIN_FORWARD_N = 30

def _parse_dt(value):
    if value in (None, '', 'unknown'):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text.replace(' ET', '').strip())
    except ValueError:
        try:
            dt = datetime.strptime(text[:10], '%Y-%m-%d')
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

def _date_key(value):
    dt = _parse_dt(value)
    if dt is None and value not in (None, ''):
        text = str(value)[:10]
        return text if len(text) == 10 and text[4] == '-' else None
    return dt.date().isoformat() if dt else None

def classify_example(pred, actual=None):
    """Classify one prediction, optionally with a later actual result.

    pred uses: tip/kickoff_et, date/game_date, as_of/locked_at, source_as_of,
    forecast_kind, constructed_from_current_files.
    """
    pred = pred or {}
    reasons = []
    tip = _parse_dt(pred.get('tip') or pred.get('kickoff_et'))
    game_date = _date_key(pred.get('game_date') or pred.get('date'))
    as_of = _parse_dt(pred.get('as_of') or pred.get('locked_at'))
    source_as_of = _parse_dt(pred.get('source_as_of'))
    source_key = _date_key(pred.get('source_as_of'))
    as_of_raw = pred.get('as_of')
    if pred.get('forecast_kind') == 'legacy_market_informed':
        reasons.append('market_informed_legacy_benchmark')
    if pred.get('constructed_from_current_files') and game_date:
        return {'status': UNUSABLE, 'reasons': reasons + ['present_day_files_used_to_replay_past_game'], 'game_date': game_date, 'truth': 'present' if actual is not None else 'missing'}
    if source_key and game_date and (source_key > game_date):
        return {'status': UNUSABLE, 'reasons': reasons + ['source_file_as_of_after_game_date'], 'game_date': game_date, 'source_as_of': source_key, 'truth': 'present' if actual is not None else 'missing'}
    if tip and as_of and (as_of > tip):
        return {'status': UNUSABLE, 'reasons': reasons + ['prediction_as_of_after_tip'], 'tip': tip.isoformat(), 'as_of': as_of.isoformat(), 'truth': 'present' if actual is not None else 'missing'}
    if as_of is None and as_of_raw in (None, '', 'unknown'):
        return {'status': LEGACY, 'reasons': reasons + ['as_of_unknown_honest'], 'game_date': game_date, 'truth': 'present' if actual is not None else 'missing'}
    out = {'status': ELIGIBLE, 'reasons': reasons or ['pretip_as_of_ok'], 'game_date': game_date, 'truth': 'present' if actual is not None else 'missing'}
    if source_as_of:
        out['source_as_of'] = source_as_of.isoformat()
    if as_of:
        out['as_of'] = as_of.isoformat()
    if tip:
        out['tip'] = tip.isoformat()
    return out

def classify_soccer_fixture(doc, fixture, as_of=None):
    """Classify one completed fixture from a team.json-like document."""
    doc = doc or {}
    fixture = fixture or {}
    file_as_of = (doc.get('schedule_window') or {}).get('as_of') or doc.get('roster_last_synced') or doc.get('schedule_last_synced')
    game_date = fixture.get('date') or fixture.get('when')
    pred = {'date': game_date, 'source_as_of': file_as_of, 'as_of': as_of if as_of is not None else file_as_of, 'tip': fixture.get('kickoff') or fixture.get('kickoff_et') or game_date, 'constructed_from_current_files': False}
    if as_of and game_date and _date_key(game_date) and _date_key(as_of) and (_date_key(game_date) > _date_key(as_of)):
        return {'status': UNUSABLE, 'reasons': ['fixture_date_after_requested_as_of'], 'game_date': _date_key(game_date), 'as_of': _date_key(as_of), 'fixture': fixture, 'club': doc.get('club') or doc.get('name')}
    row = classify_example(pred, actual=fixture if fixture.get('completed') or fixture.get('score') else None)
    row['fixture'] = {k: fixture.get(k) for k in ('date', 'home', 'away', 'completed', 'score', 'event') if k in fixture or fixture.get(k) is not None}
    row['club'] = doc.get('club') or doc.get('name')
    return row

def iter_soccer_completed(docs, as_of=None, max_game_date=None):
    """Walk already-loaded team documents. No filesystem or network access."""
    rows = []
    for doc in docs or []:
        for fx in doc.get('schedule') or []:
            if not fx.get('completed') and fx.get('score') in (None, '', []):
                continue
            game_date = _date_key(fx.get('date') or fx.get('when'))
            if max_game_date and game_date and (game_date > _date_key(max_game_date)):
                continue
            rows.append(classify_soccer_fixture(doc, fx, as_of=as_of))
    return rows

def _safe_prob(p):
    try:
        x = float(p)
    except (TypeError, ValueError):
        return None
    if math.isnan(x):
        return None
    return min(1.0 - 1e-12, max(1e-12, x))

def _brier_binary(pairs):
    if not pairs:
        return None
    return sum(((p - y) ** 2 for p, y in pairs)) / len(pairs)

def _logloss_binary(pairs):
    if not pairs:
        return None
    return -sum((y * math.log(p) + (1.0 - y) * math.log(1.0 - p) for p, y in pairs)) / len(pairs)

def _reliability(pairs, bins=10):
    if not pairs:
        return []
    out = []
    for i in range(bins):
        lo, hi = (i / bins, (i + 1) / bins)
        chunk = [(p, y) for p, y in pairs if lo <= p < hi or (i == bins - 1 and p == hi)]
        if not chunk:
            continue
        out.append({'lo': lo, 'hi': hi, 'n': len(chunk), 'avg_pred': sum((p for p, _ in chunk)) / len(chunk), 'avg_obs': sum((y for _, y in chunk)) / len(chunk)})
    return out

def metrics(examples, min_n=MIN_FORWARD_N):
    """Compute forward metrics from classified examples that include truth.

    Each eligible example may include:
      actual_binary + prob, or actual_three_way + probs {home,draw,away},
      interval {low, high, actual},
      player_hits [{hit}],
      joint {predicted, hit}.
    Missing pieces are omitted, not invented.
    """
    eligible = [e for e in examples or [] if e.get('status') == ELIGIBLE and e.get('truth') == 'present']
    report = {'n_eligible_with_truth': len(eligible), 'min_n': min_n, 'status': 'ok' if len(eligible) >= min_n else 'insufficient_eligible_forward_examples'}
    binary = []
    three = []
    intervals = []
    player_hits = []
    joint_hits = []
    for e in eligible:
        if e.get('prob') is not None and e.get('actual_binary') is not None:
            p = _safe_prob(e['prob'])
            if p is not None:
                binary.append((p, 1.0 if e['actual_binary'] else 0.0))
        probs = e.get('probs') or {}
        outcome = e.get('actual_three_way')
        if outcome in ('home', 'draw', 'away') and all((k in probs for k in ('home', 'draw', 'away'))):
            ph, pd, pa = (_safe_prob(probs['home']), _safe_prob(probs['draw']), _safe_prob(probs['away']))
            if None not in (ph, pd, pa):
                yh, yd, ya = (1.0 if outcome == k else 0.0 for k in ('home', 'draw', 'away'))
                three.append((ph - yh) ** 2 + (pd - yd) ** 2 + (pa - ya) ** 2)
        iv = e.get('interval') or {}
        if iv.get('low') is not None and iv.get('high') is not None and (iv.get('actual') is not None):
            try:
                intervals.append(float(iv['low']) <= float(iv['actual']) <= float(iv['high']))
            except (TypeError, ValueError):
                pass
        for hit in e.get('player_hits') or []:
            if isinstance(hit, dict) and 'hit' in hit:
                player_hits.append(bool(hit['hit']))
            elif isinstance(hit, bool):
                player_hits.append(hit)
        joint = e.get('joint')
        if isinstance(joint, dict) and 'hit' in joint:
            joint_hits.append(bool(joint['hit']))
    if binary:
        report['brier'] = round(_brier_binary(binary), 6)
        report['logloss'] = round(_logloss_binary(binary), 6)
        report['reliability'] = _reliability(binary)
        report['n_binary'] = len(binary)
    if three:
        report['brier_three_way'] = round(sum(three) / len(three), 6)
        report['n_three_way'] = len(three)
    if intervals:
        report['interval_coverage'] = round(sum(intervals) / len(intervals), 6)
        report['n_interval'] = len(intervals)
    if player_hits:
        report['player_hit_rate'] = round(sum(player_hits) / len(player_hits), 6)
        report['n_player_hits'] = len(player_hits)
    if joint_hits:
        report['joint_hit_rate'] = round(sum(joint_hits) / len(joint_hits), 6)
        report['n_joint'] = len(joint_hits)
    return report

def forward_grading_evaluate(examples, min_n=MIN_FORWARD_N):
    """Summarize a list of classify_example / classify_soccer_fixture rows."""
    grouped = {ELIGIBLE: [], LEGACY: [], UNUSABLE: []}
    for e in examples or []:
        grouped.setdefault(e.get('status') or UNUSABLE, []).append(e)
    return {'eligible': len(grouped.get(ELIGIBLE) or []), 'legacy': len(grouped.get(LEGACY) or []), 'unusable': len(grouped.get(UNUSABLE) or []), 'counts': {k: len(v) for k, v in grouped.items()}, 'metrics': metrics(examples, min_n=min_n), 'examples': examples}

def forward_grading_evaluate_from_autopsy(packet, actual=None, tickets=None, prior_examples=None):
    """Classify this game for the normal autopsy report. Does not write files."""
    packet = packet or {}
    lock = packet.get('prediction_lock') or {}
    pred = lock.get('prediction') if isinstance(lock.get('prediction'), dict) else {}
    fresh = pred.get('freshness') or packet.get('data_freshness') or {}
    cutoff = pred.get('cutoff') if isinstance(pred.get('cutoff'), dict) else {}
    example = classify_example({'tip': cutoff.get('tip') or packet.get('tip') or packet.get('kickoff_et'), 'date': cutoff.get('date') or packet.get('date') or packet.get('game_date'), 'as_of': pred.get('as_of') or lock.get('locked_at') or fresh.get('checked_at'), 'source_as_of': fresh.get('checked_at') or pred.get('as_of'), 'forecast_kind': (pred.get('provenance') or {}).get('forecast_kind'), 'constructed_from_current_files': bool(pred.get('constructed_from_current_files')), 'locked_at': lock.get('locked_at')}, actual=actual)
    example['lock_sha256'] = lock.get('sha256')
    example['freshness_readiness'] = (fresh or {}).get('readiness')
    example['as_of_status'] = (fresh or {}).get('as_of_status')
    examples = list(prior_examples or []) + [example]
    layer = None
    try:
        pass
        layer = layer_eval_evaluate_from_autopsy(packet, actual)
    except Exception as ex:
        layer = {'error': f'{type(ex).__name__}: {ex}', 'status': 'unavailable'}
    return {'this_game': example, 'summary': forward_grading_evaluate(examples), 'layer_eval': layer, 'note': 'Eligible forward metrics require pretip as-of and later truth; this hook does not invent them.'}

# =============================================================================
# SECTION autopsy_layers  (from autopsy_layers.py)
# =============================================================================
def _rules_layer(packet):
    try:
        pass
        return extract_rules(packet)
    except Exception as ex:
        return {'status': 'unavailable', 'reason': f'{type(ex).__name__}: {ex}'}

def _benchmark_layer(packet):
    try:
        pass
        return extract_benchmark(packet)
    except Exception as ex:
        return {'status': 'unavailable', 'reason': f'{type(ex).__name__}: {ex}'}
'Aligned autopsy comparison across every forecast layer.\n\nPreserves raw MC, coached MC, the separately labeled single coached game,\nthe final agent-adopted projection, bets, and the actual box. Distinguishes\nmeasured error from hypothesized cause. Does not write files or send alerts.\n'

def _name(row):
    return (row or {}).get('name')

def autopsy_layers__index(rows):
    return {_name(r): r for r in rows or [] if _name(r)}

def autopsy_layers__num(v):
    if isinstance(v, dict) and 'mean' in v:
        v = v.get('mean')
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def _player_errors(pred_rows, actual_rows, stats=('pts', 'min', 'reb', 'ast', 'pm', 'g', 'a', 'sh')):
    actual = autopsy_layers__index(actual_rows)
    out = []
    for row in pred_rows or []:
        act = actual.get(_name(row))
        if not act:
            continue
        err = {'name': _name(row), 'measured': {}}
        for st in stats:
            p, a = (autopsy_layers__num(row.get(st)), autopsy_layers__num(act.get(st)))
            if p is not None and a is not None:
                err['measured'][st] = {'predicted': p, 'actual': a, 'error': round(a - p, 3)}
        if err['measured']:
            out.append(err)
    return out

def _hypotheses(player_errors):
    hyps = []
    min_errs = [e['measured']['min']['error'] for e in player_errors if 'min' in e.get('measured', {})]
    pts_errs = [e['measured']['pts']['error'] for e in player_errors if 'pts' in e.get('measured', {})]
    if min_errs and sum((abs(x) for x in min_errs)) / len(min_errs) >= 5:
        hyps.append({'area': 'minutes', 'measured': f'mean absolute minutes error {sum((abs(x) for x in min_errs)) / len(min_errs):.2f}', 'possible_cause': 'Opportunity/minutes were mis-estimated; scoring-rate error may be secondary.', 'confidence': 'hypothesis_not_causal_proof'})
    if pts_errs and (not min_errs or sum((abs(x) for x in min_errs)) / len(min_errs) < 3):
        if sum((abs(x) for x in pts_errs)) / len(pts_errs) >= 3:
            hyps.append({'area': 'usage_or_efficiency', 'measured': f'mean absolute points error {sum((abs(x) for x in pts_errs)) / len(pts_errs):.2f} with small minutes error', 'possible_cause': 'Usage or shooting efficiency may be off, not just minutes.', 'confidence': 'hypothesis_not_causal_proof'})
    return hyps

def autopsy_layers_build(packet, actual=None, tickets=None, adopted=None):
    packet = packet or {}
    actual = actual or {}
    game = packet.get('coached_game') or packet.get('coached_match') or {}
    mc = packet.get('coached_mc') or {}
    raw_home, raw_away = (projection_sheet__rows(packet.get('box_home')), projection_sheet__rows(packet.get('box_away')))
    mc_home, mc_away = (projection_sheet__rows(mc.get('box_home')), projection_sheet__rows(mc.get('box_away')))
    one_home = projection_sheet__rows(game.get('lines_home'))
    one_away = projection_sheet__rows(game.get('lines_away'))

    def _side_rows(side):
        rows = actual.get(side)
        if isinstance(rows, list):
            return rows
        box = actual.get('box') or {}
        if isinstance(box, dict) and isinstance(box.get(side), list):
            return box.get(side)
        return []
    act_home, act_away = (_side_rows('home'), _side_rows('away'))
    adopted_proj = adopted if adopted is not None else packet.get('adopted_projection')
    if adopted_proj is None:
        try:
            pass
            adopted_proj = adoption_load(packet.get('dir') or packet.get('packet_dir'))
        except Exception:
            adopted_proj = {'status': 'missing', 'reason': 'not_supplied', 'synthesized': False}
    if not adopted_proj:
        adopted_proj = {'status': 'missing', 'reason': 'not_supplied', 'synthesized': False}
    raw_err = _player_errors(raw_home, act_home) + _player_errors(raw_away, act_away)
    hypotheses = _hypotheses(raw_err)
    if tickets:
        lost = [t for t in tickets if t.get('won') is False]
        rejected = [t for t in tickets if str(t.get('status') or '').lower() in ('rejected', 'refused', 'error')]
        if rejected:
            hypotheses.append({'area': 'execution', 'measured': f'{len(rejected)} ticket(s) rejected or refused', 'possible_cause': 'Fill/risk/acceptance failed; this is not automatically a sim error.', 'confidence': 'hypothesis_not_causal_proof'})
        if lost:
            hypotheses.append({'area': 'selection', 'measured': f'{len(lost)} graded ticket(s) lost', 'possible_cause': 'Leg selection or thresholds may have missed even if team totals were close.', 'confidence': 'hypothesis_not_causal_proof'})
    priorities = []
    for area in ('data', 'minutes', 'usage_or_efficiency', 'context', 'selection', 'execution'):
        hits = [h for h in hypotheses if h['area'] == area or (area == 'usage_or_efficiency' and h['area'] in ('usage', 'efficiency', 'usage_or_efficiency'))]
        if hits:
            priorities.append({'area': area, 'why': hits[0]['measured'], 'kind': 'hypothesis_supported_by_measured_error'})
    return {'layers': {'raw_mc': {'label': 'Raw uncoached Monte Carlo average', 'home': raw_home, 'away': raw_away, 'team_score': {'home': _team_score(packet, 'home')['raw_mc'], 'away': _team_score(packet, 'away')['raw_mc']}}, 'coached_mc': {'label': 'Coached Monte Carlo average', 'home': mc_home, 'away': mc_away, 'team_score': {'home': _team_score(packet, 'home')['coached_mc'], 'away': _team_score(packet, 'away')['coached_mc']}}, 'one_coached_game': {'label': ONE_COACHED, 'not_the_mean': True, 'home': one_home, 'away': one_away, 'team_score': {'home': _team_score(packet, 'home')['one_coached_game'], 'away': _team_score(packet, 'away')['one_coached_game']}}, 'final_agent_adopted': adopted_proj, 'rules': _rules_layer(packet), 'independent_benchmark': _benchmark_layer(packet), 'bets': tickets or [], 'actual': {'home': act_home, 'away': act_away, 'team_score': actual.get('score') or {'home': actual.get('home') if not isinstance(actual.get('home'), list) else None, 'away': actual.get('away') if not isinstance(actual.get('away'), list) else None}}}, 'measured': {'raw_mc_player_errors': raw_err}, 'hypotheses': hypotheses, 'diagnostic_priorities': priorities, 'caveats': ['Measured errors are calculated differences, not proven causes.', 'Player pm is lineup/team-margin supporting context, not proof of individual impact.', 'Hypotheses are investigation prompts, not exact causal diagnosis.', 'Do not apply automatic unvalidated tuning from this report.']}

# =============================================================================
# SECTION joint_eval  (from joint_eval.py)
# =============================================================================
"""Joint and marginal threshold probabilities from aligned Monte Carlo runs.

Counts hits inside one layer (raw or coached). Does not multiply marginals
and does not zip raw[i] with coached[i]: the same seed is not the same game
across engines. Market odds never enter these calculations.
"""
import math
import os
try:
    pass
except ImportError:
    RB = None

def _finite(x):
    return not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(x)

def joint_eval__norm(name):
    return str(name or '').casefold().strip()

def _cmp(value, op, target):
    if not _finite(value) or not _finite(target):
        return None
    op = str(op or 'at_least').lower()
    if op in ('at_least', 'over', '>=', 'gte'):
        return value >= target
    if op in ('at_most', 'under', '<=', 'lte'):
        return value <= target
    if op in ('equals', '==', 'eq'):
        return value == target
    if op in ('>', 'gt'):
        return value > target
    if op in ('<', 'lt'):
        return value < target
    return None

def normalize_samples(raw, layer='raw'):
    if raw is None:
        return None
    if isinstance(raw, dict) and (raw.get('score_pairs') is not None or raw.get('player_runs') is not None):
        return {'layer': raw.get('layer') or layer, 'score_pairs': raw.get('score_pairs') or [], 'player_runs': raw.get('player_runs') or {}, 'samples_coherent': raw.get('samples_coherent')}
    if isinstance(raw, list) and raw and isinstance(raw[0], (list, tuple)):
        pairs, players = ([], {'keys': ['g', 'sh', 'sot', 'a'], 'home': {}, 'away': {}})
        for row in raw:
            if len(row) < 2:
                continue
            pairs.append([row[0], row[1]])
            boxes = row[5] if len(row) > 5 and isinstance(row[5], dict) else {}
            for side in ('home', 'away'):
                for name, stats in (boxes.get(side) or {}).items():
                    players[side].setdefault(name, []).append(list(stats) if isinstance(stats, (list, tuple)) else [])
        return {'layer': layer, 'score_pairs': pairs, 'player_runs': players, 'samples_coherent': True}
    return None

def load_samples(packet, layer='raw'):
    try:
        pass
        loaded = load_joint_samples(packet, layer=layer)
        norm = normalize_samples(loaded, layer=layer)
        if norm:
            return norm
    except Exception:
        pass
    packet = packet or {}
    if layer in ('raw', 'uncoached', 'sim'):
        if packet.get('score_pairs') is not None or packet.get('player_runs') is not None:
            return normalize_samples(packet, layer='raw')
        runs = (packet.get('sim') or {}).get('_runs')
        if runs:
            return normalize_samples(runs, layer='raw')
    if layer in ('coached', 'coached_mc'):
        mc = packet.get('coached_mc') or {}
        if mc.get('score_pairs') is not None or mc.get('player_runs') is not None:
            return normalize_samples(mc, layer='coached_mc')
        runs = ((packet.get('coached_match') or {}).get('coached_sim') or {}).get('_runs')
        if runs:
            return normalize_samples(runs, layer='coached_mc')
    return None

def _lookup_player(runs, side, name):
    block = (runs or {}).get(side) or {}
    if name in block:
        return block[name]
    key = joint_eval__norm(name)
    for nm, series in block.items():
        if joint_eval__norm(nm) == key:
            return series
    return None

def _player_value(samples, side, name, stat, i):
    runs = (samples or {}).get('player_runs') or {}
    keys = list(runs.get('keys') or [])
    series = _lookup_player(runs, side, name)
    if series is None or i >= len(series):
        return None
    row = series[i]
    if isinstance(row, dict):
        return row.get(stat)
    if stat in keys:
        idx = keys.index(stat)
        if isinstance(row, (list, tuple)) and idx < len(row):
            return row[idx]
    return None

def _team_value(samples, side, stat, i):
    pairs = (samples or {}).get('score_pairs') or []
    if i >= len(pairs):
        return None
    h, a = (pairs[i][0], pairs[i][1])
    stat = str(stat or '').lower()
    if stat in ('pts', 'score', 'goals', 'team_score'):
        return h if side == 'home' else a if side == 'away' else None
    if stat in ('total', 'totals', 'combined'):
        return h + a
    if stat in ('margin', 'spread'):
        return h - a if side in (None, '', 'home', 'match') else a - h
    if stat in ('btts',):
        return 1 if h > 0 and a > 0 else 0
    if stat in ('result',):
        return 'home' if h > a else 'away' if a > h else 'draw'
    return None

def _leg_side(leg, packet=None):
    side = leg.get('team_side') or leg.get('side') or leg.get('scope')
    if side in ('home', 'away'):
        return side
    return None

def _game_key(leg, packet=None):
    return leg.get('game_key') or (packet or {}).get('game_key')

def _target(leg):
    for key in ('desired_threshold', 'threshold', 'desired_outcome', 'line', 'target'):
        if leg.get(key) is not None:
            return leg.get(key)
    return None

def leg_hit(leg, samples, i, packet=None):
    """True/False if this run can settle the leg, else None (missing)."""
    if not samples:
        return None
    stat = leg.get('stat')
    op = leg.get('comparison') or ('equals' if stat in ('result', 'btts') else 'at_least')
    target = _target(leg)
    side = _leg_side(leg, packet)
    player = leg.get('player')
    if player:
        if side not in ('home', 'away'):
            hv = _player_value(samples, 'home', player, stat, i)
            av = _player_value(samples, 'away', player, stat, i)
            if hv is not None and av is not None:
                return None
            value = hv if hv is not None else av
        else:
            value = _player_value(samples, side, player, stat, i)
        if value is None:
            return None
        return _cmp(value, op, target)
    value = _team_value(samples, side or 'match', stat, i)
    if stat == 'result' and isinstance(target, str):
        return value == target
    if stat == 'btts':
        want = target if isinstance(target, bool) else bool(target)
        return bool(value) == want
    if value is None:
        return None
    return _cmp(value, op, target)

def flag_legs(legs):
    """Reject contradictory or redundant filler legs. Does not invent replacements."""
    problems = []
    groups = {}
    for i, leg in enumerate(legs or []):
        key = (joint_eval__norm(leg.get('player') or ''), _leg_side(leg), str(leg.get('stat') or ''), _game_key(leg))
        groups.setdefault(key, []).append((i, leg))
    for key, rows in groups.items():
        if len(rows) < 2:
            continue
        ats = [(i, _target(leg), str(leg.get('comparison') or 'at_least')) for i, leg in rows]
        atleast = [x for x in ats if x[2] in ('at_least', 'over', '>=', 'gte', '>')]
        atmost = [x for x in ats if x[2] in ('at_most', 'under', '<=', 'lte', '<')]
        if atleast and atmost:
            try:
                if max((x[1] for x in atleast)) > min((x[1] for x in atmost)):
                    problems.append({'kind': 'contradictory', 'player': key[0], 'stat': key[2], 'reason': 'at_least_threshold_exceeds_at_most_threshold'})
            except TypeError:
                problems.append({'kind': 'contradictory', 'player': key[0], 'stat': key[2], 'reason': 'incompatible_thresholds'})
        if len(atleast) > 1:
            problems.append({'kind': 'redundant_filler', 'player': key[0], 'stat': key[2], 'reason': 'multiple_at_least_thresholds_same_player_stat'})
        if len(atmost) > 1:
            problems.append({'kind': 'redundant_filler', 'player': key[0], 'stat': key[2], 'reason': 'multiple_at_most_thresholds_same_player_stat'})
    return problems

def evaluate_legs(legs, samples, layer='raw', settlement='regulation', packet=None):
    legs = list(legs or [])
    flags = flag_legs(legs)
    games = {_game_key(leg, packet) for leg in legs}
    games.discard(None)
    packet_game = (packet or {}).get('game_key')
    if packet_game:
        games.add(packet_game)
    if len({g for g in games if g}) > 1:
        return {'status': 'unavailable', 'reason': 'multi_game_runs_not_matched', 'layer': layer, 'settlement': settlement, 'flags': flags, 'method': 'aligned_run_count_not_multiplied_marginals', 'note': 'Same seed across games is not a matched joint sample.'}
    if any((f.get('kind') == 'contradictory' for f in flags)):
        return {'status': 'rejected', 'reason': 'contradictory_legs', 'layer': layer, 'flags': flags, 'method': 'aligned_run_count_not_multiplied_marginals'}
    if any((f.get('kind') == 'redundant_filler' for f in flags)):
        return {'status': 'rejected', 'reason': 'redundant_filler_legs', 'layer': layer, 'flags': flags, 'method': 'aligned_run_count_not_multiplied_marginals'}
    samples = normalize_samples(samples, layer=layer) if not (isinstance(samples, dict) and 'score_pairs' in (samples or {})) else samples
    if not samples:
        return {'status': 'unavailable', 'reason': 'no_aligned_runs', 'layer': layer, 'settlement': settlement, 'flags': flags, 'method': 'aligned_run_count_not_multiplied_marginals'}
    n = len(samples.get('score_pairs') or [])
    hits = valid = missing = 0
    for i in range(n):
        results = [leg_hit(leg, samples, i, packet=packet) for leg in legs]
        if any((r is None for r in results)):
            missing += 1
            continue
        valid += 1
        if results and all(results):
            hits += 1
    unc = diagnose(hits, valid) if True is not None else {'status': 'unavailable', 'reason': 'run_budget_missing'}
    rec = recommended_n(target_p=hits / valid if valid and hits else 0.02) if True is not None else None
    plan = batch_plan(valid, rec, cpu_cap=0) if True is not None else None
    p = hits / valid if valid else None
    status = unc.get('status') if isinstance(unc, dict) else 'estimated'
    if valid == 0:
        status = 'insufficient_evidence'
    top_up = None
    if True is not None:
        top_up = maybe_extend(None, hits, valid, cpu_cap=0)
    out = {'status': status, 'layer': layer, 'settlement': settlement, 'hits': hits, 'n_valid': valid, 'n_missing': missing, 'n_total': n, 'p': None if p is None else round(p, 6), 'uncertainty': unc, 'recommended_budget': rec, 'budget_plan': plan, 'budget_top_up': top_up, 'adaptive_precision_increased': bool(top_up and top_up.get('precision_increased')), 'flags': flags, 'method': 'aligned_run_count_not_multiplied_marginals', 'market_used': False}
    if top_up and (not top_up.get('executed')):
        out['adaptive_precision_note'] = 'cpu_cap 0 (default): no extra runs; precision not increased'
    return out

def evaluate_marginals(legs, samples, layer='raw', settlement='regulation', packet=None):
    out = []
    for leg in legs or []:
        row = evaluate_legs([leg], samples, layer=layer, settlement=settlement, packet=packet)
        out.append({'intent_id': leg.get('intent_id'), 'player': leg.get('player'), 'stat': leg.get('stat'), 'threshold': _target(leg), **row})
    return out

def resolve_cpu_cap(packet=None, explicit=None):
    if explicit is not None:
        try:
            return max(0, int(explicit))
        except (TypeError, ValueError):
            return 0
    if packet is not None and packet.get('run_budget_cpu_cap') is not None:
        try:
            return max(0, int(packet.get('run_budget_cpu_cap')))
        except (TypeError, ValueError):
            return 0
    raw = os.environ.get('LB_RUN_BUDGET_CPU_CAP', '0').strip()
    try:
        return max(0, int(raw or 0))
    except ValueError:
        return 0

def _merge_sample_bundle(base, extra):
    if not extra or base is None:
        return (base, 0)
    pairs = extra.get('score_pairs') or []
    base = dict(base)
    if pairs:
        base['score_pairs'] = list(base.get('score_pairs') or []) + list(pairs)
    pr = extra.get('player_runs') or {}
    dest = dict(base.get('player_runs') or {})
    for side in ('home', 'away'):
        side_d = dict(dest.get(side) or {})
        for nm, vecs in (pr.get(side) or {}).items():
            side_d[nm] = list(side_d.get(nm) or []) + list(vecs)
        dest[side] = side_d
    if pr.get('keys') and (not dest.get('keys')):
        dest['keys'] = pr['keys']
    base['player_runs'] = dest
    return (base, len(pairs))

def top_up_samples(samples, packet, layer, cpu_cap=0):
    """Grow aligned samples through an engine callback and unique stream seeds."""
    trace = {'layer': layer, 'cpu_cap': int(cpu_cap or 0), 'extend_fn_present': False, 'executed': 0, 'stream_seeds': [], 'n_before': len((samples or {}).get('score_pairs') or []) if samples else 0, 'n_after': len((samples or {}).get('score_pairs') or []) if samples else 0, 'default_disabled': int(cpu_cap or 0) <= 0, 'status': 'disabled_default' if int(cpu_cap or 0) <= 0 else 'pending', 'note': 'LB_RUN_BUDGET_CPU_CAP default 0: adaptive top-up is disabled in normal production.'}
    if int(cpu_cap or 0) <= 0:
        return (samples, trace)
    extend_fn = (packet or {}).get('run_budget_extend')
    if not callable(extend_fn):
        trace['status'] = 'not_complete'
        trace['reason'] = 'cpu_cap_positive_but_no_engine_callback'
        trace['note'] = 'Do not treat these joints as adaptively increased production precision.'
        return (samples, trace)
    trace['extend_fn_present'] = True
    if not samples:
        trace['status'] = 'not_complete'
        trace['reason'] = 'no_base_samples'
        trace['note'] = 'Top-up cannot invent a base Monte Carlo; engine callback was not run.'
        return (samples, trace)
    n0 = len(samples.get('score_pairs') or [])
    rec = recommended_n(target_p=0.02) if True is not None else {'n': n0 + int(cpu_cap)}
    plan = batch_plan(n0, rec, cpu_cap=cpu_cap) if True is not None else {'batches': [{'batch_id': 0, 'n': int(cpu_cap)}]}
    added = 0
    base_seed = (packet or {}).get('seed') or 0
    layer_off = 0 if str(layer).startswith('raw') else 7919
    for row in plan.get('batches') or []:
        seed = stream_seed(int(base_seed) + layer_off, row['batch_id']) if True is not None else int(row['batch_id']) + 1 + layer_off
        payload = dict(row)
        payload['stream_seed'] = seed
        payload['layer'] = layer
        extra = extend_fn(payload) or {}
        samples, n_add = _merge_sample_bundle(samples, extra)
        added += n_add or int(extra.get('n') or 0)
        trace['stream_seeds'].append(seed)
    trace['executed'] = added
    trace['n_before'] = n0
    trace['n_after'] = len((samples or {}).get('score_pairs') or [])
    if added > 0:
        trace['status'] = 'completed'
        trace['precision_increased'] = True
        trace['note'] = 'Offline bounded top-up merged extra unique-seed samples and joints were rebuilt.'
    else:
        trace['status'] = 'not_complete'
        trace['precision_increased'] = False
        trace['reason'] = 'engine_callback_returned_no_extra_samples'
        trace['note'] = 'Do not treat these joints as adaptively increased production precision.'
    return (samples, trace)

def annotate_proposal(proposal, packet, settlement='regulation'):
    """Attach raw and coached run probabilities. Does not change premarket targets."""
    proposal = dict(proposal or {})
    raw = load_samples(packet, 'raw')
    coached = load_samples(packet, 'coached_mc')
    cap = resolve_cpu_cap(packet)
    raw, raw_top = top_up_samples(raw, packet, 'raw', cap)
    coached, coached_top = top_up_samples(coached, packet, 'coached_mc', cap)
    proposal['adaptive_top_up'] = {'cpu_cap': cap, 'default_disabled': cap <= 0, 'path': 'annotate_proposal', 'invoked_from': 'sim_proposals_or_soccer_proposals', 'raw': raw_top, 'coached_mc': coached_top, 'note': 'Adaptive top-up is disabled unless LB_RUN_BUDGET_CPU_CAP or packet run_budget_cpu_cap is a positive offline bound and an engine callback is supplied.'}
    proposal['joint_eval_layers'] = {'raw_available': bool(raw), 'coached_available': bool(coached), 'note': 'Layers are scored separately. Same seed does not mean the same game.', 'n_raw': len((raw or {}).get('score_pairs') or []), 'n_coached': len((coached or {}).get('score_pairs') or [])}
    candidates = []
    for leg in proposal.get('candidates') or []:
        item = dict(leg)
        item['run_probability'] = {'raw': evaluate_legs([leg], raw, 'raw', settlement, packet) if raw else {'status': 'unavailable', 'reason': 'no_aligned_runs', 'layer': 'raw'}, 'coached_mc': evaluate_legs([leg], coached, 'coached_mc', settlement, packet) if coached else {'status': 'unavailable', 'reason': 'no_aligned_runs', 'layer': 'coached_mc'}}
        raw_p = (item['run_probability']['raw'] or {}).get('p')
        if raw_p is not None and item.get('probability') is None:
            item['probability'] = raw_p
            item['probability_source'] = 'raw_aligned_runs'
        candidates.append(item)
    if candidates:
        proposal['candidates'] = candidates
    parlays = []
    for parlay in proposal.get('parlays') or []:
        row = dict(parlay)
        raw_j = evaluate_legs(row.get('legs'), raw, 'raw', settlement, packet) if raw else {'status': 'unavailable', 'reason': 'no_aligned_runs', 'layer': 'raw'}
        coached_j = evaluate_legs(row.get('legs'), coached, 'coached_mc', settlement, packet) if coached else {'status': 'unavailable', 'reason': 'no_aligned_runs', 'layer': 'coached_mc'}
        row['joint_from_runs'] = {'raw': raw_j, 'coached_mc': coached_j}
        if row.get('joint_probability') is None:
            row['joint_probability'] = raw_j.get('p') if raw_j.get('status') not in ('rejected',) else None
            row['joint_source'] = 'raw_aligned_runs' if row['joint_probability'] is not None else row.get('joint_source')
        if raw_j.get('status') == 'rejected':
            row['status'] = 'rejected'
            row['reject_reason'] = raw_j.get('reason')
        parlays.append(row)
    if parlays:
        proposal['parlays'] = parlays
        if any((p.get('status') == 'rejected' for p in parlays)):
            proposal['parlays'] = [p for p in parlays if p.get('status') != 'rejected']
            proposal.setdefault('limitations', []).append({'reason': 'rejected_contradictory_or_redundant_filler_legs'})
            if not proposal['parlays'] and (not proposal.get('candidates')):
                proposal['status'] = 'INSUFFICIENT_EVIDENCE'
    proposal['method'] = (proposal.get('method') or '') + '+aligned_run_joints_when_samples_exist'
    return proposal

def apply_bounded_top_up(eval_row, extend_fn, cpu_cap=0, batch=None):
    """Exercise adaptive top-up. Default cpu_cap 0 does nothing."""
    try:
        pass
    except ImportError:
        eval_row = dict(eval_row or {})
        eval_row['budget_top_up'] = {'executed': 0, 'precision_increased': False, 'reason': 'run_budget_missing'}
        return eval_row
    eval_row = dict(eval_row or {})
    kwargs = {'extend_fn': extend_fn, 'hits': eval_row.get('hits') or 0, 'n': eval_row.get('n_valid') or 0, 'cpu_cap': cpu_cap}
    if batch is not None:
        kwargs['batch'] = batch
    ext = maybe_extend(**kwargs)
    eval_row['budget_top_up'] = ext
    eval_row['adaptive_precision_increased'] = bool(ext.get('precision_increased'))
    if ext.get('executed'):
        eval_row['hits'] = ext.get('hits')
        eval_row['n_valid'] = ext.get('n')
        n = eval_row['n_valid'] or 0
        eval_row['p'] = None if not n else round((eval_row['hits'] or 0) / n, 6)
        eval_row['uncertainty'] = diagnose(eval_row['hits'], n)
    else:
        eval_row['adaptive_precision_note'] = 'cpu_cap 0 (default): no extra runs; precision not increased'
    return eval_row

# =============================================================================
# SECTION forward_corpus  (from forward_corpus.py)
# =============================================================================
"""Enumerate genuine archived locks/as-of/truth for forward grading.

Does not invent pretip as-of, does not promote current-run retro forecasts as
historical examples, and does not place bets or fetch markets.
"""
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
SEARCH_RELATIVE = ('comms/done/packets', 'comms/done', 'logs', 'basketball/logs/autopsy/games', 'basketball/logs/autopsy', 'soccer/logs/predictions', 'state')
SKIP_PARTS = {'backups', '__pycache__', '.git', '_public', 'verify'}

def forward_corpus__load_json(path):
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None

def _iter_jsonl(path):
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue
    except OSError:
        return

def _maybe_parse_embedded(doc):
    if not isinstance(doc, dict):
        return doc
    raw = doc.get('packet')
    if isinstance(raw, str) and raw.lstrip()[:1] in '{[':
        try:
            parsed = json.loads(raw)
        except ValueError:
            return doc
        if isinstance(parsed, dict):
            out = dict(doc)
            out['packet'] = parsed
            return out
    return doc

def _nested_packet(doc):
    if not isinstance(doc, dict):
        return {}
    for key in ('packet', 'proposal', 'payload'):
        inner = doc.get(key)
        if isinstance(inner, dict):
            return inner
    return {}

def _prediction_lock(doc):
    if not isinstance(doc, dict):
        return None
    lock = doc.get('prediction_lock')
    if isinstance(lock, dict):
        return lock
    inner = _nested_packet(doc)
    lock = inner.get('prediction_lock')
    return lock if isinstance(lock, dict) else None

def _truth(doc):
    """Sports-game truth only. Kalshi order `outcome` is not a box score."""
    if not isinstance(doc, dict):
        return None
    for key in ('truth', 'actual', 'actuals'):
        if doc.get(key) not in (None, '', {}, []):
            return doc.get(key)
    if doc.get('score') not in (None, ''):
        return {'score': doc.get('score'), 'outcome': doc.get('outcome')}
    sva = doc.get('sim_vs_actual')
    if isinstance(sva, dict):
        for key in ('actual', 'actual_box', 'actual_f'):
            if sva.get(key) not in (None, '', {}, []):
                return sva.get(key)
    inner = _nested_packet(doc)
    for key in ('truth', 'actual', 'actuals'):
        if inner.get(key) not in (None, '', {}, []):
            return inner.get(key)
    inner_sva = inner.get('sim_vs_actual') if isinstance(inner.get('sim_vs_actual'), dict) else {}
    for key in ('actual', 'actual_box', 'actual_f'):
        if inner_sva.get(key) not in (None, '', {}, []):
            return inner_sva.get(key)
    return None

def _looks_like_sports_archive(doc):
    if not isinstance(doc, dict):
        return False
    if doc.get('sim_vs_actual') or doc.get('players_sim_vs_actual'):
        return True
    if doc.get('kind') in {'autopsy', 'game_package', 'packet_update'}:
        return True
    if doc.get('score') not in (None, '') and doc.get('p') is not None:
        return True
    if doc.get('actual') not in (None, '', {}, []) and (doc.get('sims') is not None or doc.get('coached') is not None or doc.get('event_id')):
        return True
    return False

def _normalize_et(value):
    if value in (None, ''):
        return None
    text = str(value).strip()
    if text.endswith(' ET'):
        text = text[:-3].strip()
        dt = None
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            for fmt in ('%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
                try:
                    dt = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
        if dt is None:
            return str(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ET)
        return dt.isoformat()
    return text

def _soccer_forward_example(doc):
    """Extract existing prematch timestamps; do not invent an as-of."""
    if not isinstance(doc, dict):
        return None
    p = doc.get('p')
    if not (isinstance(p, (list, tuple)) and len(p) == 3):
        return None
    rows = doc.get('rows') if isinstance(doc.get('rows'), list) else []
    kickoff = doc.get('kickoff_et') or doc.get('kickoff')
    if not kickoff and (not rows):
        return None
    as_of = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = str(row.get('kind') or '')
        if kind.startswith('prematch') and row.get('ts'):
            as_of = row.get('ts')
    score = doc.get('score')
    if score in (None, ''):
        return None
    if as_of is None and doc.get('ts'):
        as_of = doc.get('ts')
    example = classify_example({'as_of': as_of, 'locked_at': as_of, 'tip': _normalize_et(kickoff), 'date': str(kickoff)[:10] if kickoff else str(as_of)[:10] if as_of else None, 'kickoff_et': _normalize_et(kickoff)}, actual=score)
    example['independent'] = bool(as_of)
    example['source'] = 'soccer_prematch_archive'
    outcome = str(doc.get('outcome') or '').upper()
    mapping = {'H': 'home', 'D': 'draw', 'A': 'away', 'HOME': 'home', 'DRAW': 'draw', 'AWAY': 'away'}
    if outcome in mapping:
        example['actual_three_way'] = mapping[outcome]
    try:
        example['probs'] = {'home': float(p[0]), 'draw': float(p[1]), 'away': float(p[2])}
    except (TypeError, ValueError):
        pass
    return example

def _is_current_run_retro(doc, path):
    """Current verification synthetics and post-game reconstructions are not archives."""
    name = path.name.lower()
    parts = {p.lower() for p in path.parts}
    if 'verify' in parts or name.startswith('verify_'):
        return True
    if name.startswith('retro') or 'retro_prematch' in name:
        return True
    if str(doc.get('kind') or '').upper().startswith('RETRO'):
        return True
    if doc.get('retro') is True or doc.get('forecast_kind') == 'current_run_retro':
        return True
    if doc.get('retroactive') is True or doc.get('built_after_tip') is True:
        return True
    return False

def classify_document(doc, path):
    if not isinstance(doc, dict):
        return None
    doc = _maybe_parse_embedded(doc)
    if _is_current_run_retro(doc, path):
        if _truth(doc) is None and _prediction_lock(doc) is None and (doc.get('score') in (None, '')):
            return None
        return {'status': UNUSABLE, 'reasons': ['current_run_retro_or_verification_synthetic'], 'path': str(path), 'truth': 'present' if _truth(doc) is not None else 'missing', 'independent': False}
    lock = _prediction_lock(doc)
    actual = _truth(doc)
    if lock:
        packet = dict(_nested_packet(doc) or {})
        for key, value in doc.items():
            packet.setdefault(key, value)
        packet['prediction_lock'] = lock
        example = forward_grading_evaluate_from_autopsy(packet, actual).get('this_game') or {}
        example['path'] = str(path)
        example['independent'] = True
        if example.get('truth') is None:
            example['truth'] = 'present' if actual is not None else 'missing'
        return example
    soccer = _soccer_forward_example(doc)
    if soccer is not None:
        soccer['path'] = str(path)
        return soccer
    if doc.get('actual') not in (None, '', {}, []) and doc.get('date') and doc.get('made_at') and (doc.get('sims') is not None or doc.get('coached') is not None or doc.get('event_id')):
        example = classify_example({'date': doc.get('date'), 'source_as_of': doc.get('made_at'), 'as_of': None}, actual=doc.get('actual'))
        example['path'] = str(path)
        example['independent'] = False
        example['source'] = 'basketball_autopsy_game_file'
        return example
    if actual is not None and _looks_like_sports_archive(doc):
        return {'status': LEGACY, 'reasons': ['truth_without_prediction_lock'], 'path': str(path), 'truth': 'present', 'independent': False, 'source': 'autopsy_or_packet_without_lock'}
    return None

def enumerate_corpus(root=None, max_files=5000):
    root = Path(root or Path(__file__).resolve().parent)
    examples = []
    scanned = 0
    skipped = 0
    stopped_early = False
    for rel in SEARCH_RELATIVE:
        base = root / rel
        if not base.exists():
            continue
        if base.is_file():
            paths = [base]
        else:
            paths = [p for p in base.rglob('*') if p.is_file() and p.suffix.lower() in ('.json', '.jsonl')]
        for path in paths:
            if any((part in SKIP_PARTS for part in path.parts)):
                continue
            scanned += 1
            if scanned > max_files:
                stopped_early = True
                break
            if path.suffix.lower() == '.jsonl':
                for doc in _iter_jsonl(path):
                    row = classify_document(doc, path)
                    if row:
                        examples.append(row)
                    else:
                        skipped += 1
                continue
            doc = forward_corpus__load_json(path)
            if not isinstance(doc, dict):
                skipped += 1
                continue
            row = classify_document(doc, path)
            if row:
                examples.append(row)
            else:
                skipped += 1
    summary = forward_grading_evaluate(examples)
    summary.update({'n_scanned_files_or_rows': scanned, 'n_unclassified': skipped, 'n_examples': len(examples), 'min_forward_n': MIN_FORWARD_N, 'unmet_minimum': summary['metrics']['n_eligible_with_truth'] < MIN_FORWARD_N, 'current_run_retro_promoted': False, 'stopped_early_at_max_files': stopped_early, 'sources': {}})
    for example in examples:
        key = example.get('source') or example.get('status')
        summary['sources'][key] = summary['sources'].get(key, 0) + 1
    return (summary, examples)

# =============================================================================
# SECTION soccer_proposals  (from soccer_proposals.py)
# =============================================================================
"""Soccer score/outcome intents from genuine model score distribution, never invented player markets."""
import math
from itertools import combinations

def soccer_proposals_build(packet, ranges):
    ex = packet.get('expectation') or {}
    co = packet.get('coached_match') or {}
    cm = co.get('coached_sim') or {}
    raw = packet.get('sim_score_dist') or {}
    scores = []
    for key, w in raw.items():
        try:
            h, a = map(int, key.split('-'))
            if h >= 0 and a >= 0 and isinstance(w, (int, float)) and math.isfinite(w) and (w > 0):
                scores.append((h, a, w))
        except (ValueError, TypeError):
            continue
    total = sum((w for h, a, w in scores))
    missing = []
    if not co:
        missing.append('coached_match')
    if not cm:
        missing.append('coached_match.coached_sim')
    candidates = []
    target_notes = []

    def add(id, scope, stat, op, target, predicate, model_p=None):
        supports = {i for i, (h, a, w) in enumerate(scores) if predicate(h, a)}
        probability = sum((scores[i][2] for i in supports)) / total if total else model_p
        if not isinstance(probability, (int, float)) or not math.isfinite(probability) or (not 0 < probability < 1):
            return
        evidence = {'sim_expectation': ex, 'score_distribution_samples': total or None, 'coached_mc': cm or None, 'one_coached_result': co.get('final'), 'note': 'one coached result is a scenario, not confidence; empirical p only when score distribution exists'}
        candidates.append({'intent_id': id, 'scope': scope, 'stat': stat, 'comparison': op, 'desired_outcome': target, 'stage': 'PROPOSED_STAT_TARGET', 'model_probability': probability, 'evidence': evidence, 'target_adjustments': list(target_notes), 'market_ticker': None, 'price': None, 'edge': None, '_support': supports, 'reason': 'score/outcome model evidence before market lookup; not a listed-market or profitability claim'})
    probs = {'home': ex.get('home_win'), 'draw': ex.get('draw'), 'away': ex.get('away_win')}
    valid = {k: v for k, v in probs.items() if isinstance(v, (int, float)) and math.isfinite(v) and (0 < v < 1)}
    if valid:

        def rank(k):
            v = cm.get({'home': 'home_win', 'draw': 'draw', 'away': 'away_win'}[k])
            return (valid[k] + v) / 2 if isinstance(v, (int, float)) and math.isfinite(v) and (0 <= v <= 1) else valid[k]
        winner = max(valid, key=rank)
        add('match_result', 'match', 'result', 'equals', winner, lambda h, a: h > a if winner == 'home' else h < a if winner == 'away' else h == a, valid[winner])
    if scores:
        acc = 0
        upper = None
        for n in sorted({h + a for h, a, w in scores}):
            acc = sum((w for h, a, w in scores if h + a <= n)) / total
            if acc >= 0.85:
                upper = n
                break
        if upper is not None:
            means = cm.get('mean') or {}
            hg = means.get('home_goals')
            ag = means.get('away_goals')
            if all((isinstance(v, (int, float)) and math.isfinite(v) and (v >= 0) for v in (hg, ag))):
                coach_upper = math.ceil(hg + ag + 1)
                if coach_upper > upper:
                    upper = coach_upper
                    target_notes.append('coached_MC_higher_total_widens_conservative_upper_target')
            final = co.get('final') or {}
            fh = final.get('home')
            fa = final.get('away')
            if all((isinstance(v, (int, float)) and math.isfinite(v) and (v >= 0) for v in (fh, fa))) and fh + fa > upper:
                upper += 1
                target_notes.append('one_coached_high_total_modest_one_goal_buffer_not_confidence')
        if upper is not None:
            add('match_total', 'match', 'goals', 'at_most', upper, lambda h, a: h + a <= upper)
        for side in ('home', 'away'):
            mean = (ex.get('goals') or {}).get(side)
            if isinstance(mean, (int, float)) and mean >= 0.7:
                add(side + '_team_goals', side, 'goals', 'at_least', 1, lambda h, a, s=side: (h if s == 'home' else a) >= 1)
        b = sum((w for h, a, w in scores if h > 0 and a > 0)) / total
        yes = b >= 0.5
        add('btts', 'match', 'btts', 'equals', yes, lambda h, a: (h > 0 and a > 0) == yes)
    elif isinstance(ex.get('btts'), (int, float)):
        yes = ex['btts'] >= 0.5
        add('btts', 'match', 'btts', 'equals', yes, lambda h, a: False, ex['btts'] if yes else 1 - ex['btts'])
    parlays = []
    limitations = []
    for kind, (lo, hi) in ranges.items():
        if not 2 <= lo <= hi <= 30:
            limitations.append({'kind': kind, 'reason': 'invalid_range'})
            continue
        for size in range(lo, hi + 1):
            found = None
            for legs in combinations(candidates, size):
                if not scores:
                    break
                support = set(range(len(scores)))
                ok = True
                for leg in sorted(legs, key=lambda x: len(x['_support']), reverse=True):
                    new = support & leg['_support']
                    if not new or new == support:
                        ok = False
                        break
                    support = new
                if ok:
                    for omitted in range(len(legs)):
                        without = set(range(len(scores)))
                        for j, leg in enumerate(legs):
                            if j != omitted:
                                without &= leg['_support']
                        if without == support:
                            ok = False
                            break
                if ok:
                    found = (legs, support)
                    break
            if not found:
                limitations.append({'kind': kind, 'requested_legs': size, 'reason': 'insufficient_nonredundant_compatible_score_evidence'})
                continue
            legs, support = found
            parlays.append({'kind': kind, 'size': size, 'stage': 'PROPOSED', 'legs': [{k: v for k, v in x.items() if k != '_support'} for x in legs], 'joint_probability': sum((scores[i][2] for i in support)) / total, 'joint_source': 'same_model_score_distribution_exact_intersection_not_product', 'market_mapping': 'UNRESOLVED', 'execution_readiness': 'UNRESOLVED'})
    clean = [{k: v for k, v in x.items() if k != '_support'} for x in candidates]
    out = {'status': 'PROPOSED' if clean else 'INSUFFICIENT_EVIDENCE', 'game_key': packet.get('game_key'), 'configured_ranges': {k: list(v) for k, v in ranges.items()}, 'candidates': clean, 'singles': clean, 'parlays': parlays, 'limitations': limitations, 'missing_layers': missing, 'method': 'soccer_model_score_distribution_and_real_coached_layers', 'order_authorized': False}
    try:
        pass
        out = annotate_proposal(out, packet)
    except Exception as ex:
        out['joint_eval'] = {'status': 'unavailable', 'reason': str(ex)[:160]}
    return out

# =============================================================================
# SECTION sim_proposals  (from sim_proposals.py)
# =============================================================================
"""Sim-first stat-target intents. No markets, prices, account reads or orders."""
import math
from collections import Counter

def finite(x):
    return not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(x)

def sim_proposals_build(packet, tunables=None):
    t = tunables or {}

    def val(k, d):
        x = t.get(k, d)
        return int(x.get('value', d) if isinstance(x, dict) else x)
    ranges = {'regular': (val('regular_combo_min_legs', 2), val('regular_combo_max_legs', 6)), 'lottery': (val('lottery_combo_min_legs', 10), val('lottery_combo_max_legs', 15))}
    game = str(packet.get('game_key') or '')
    if not game.startswith(('nba:', 'soccer:')):
        return {'status': 'not_sports', 'parlays': []}
    if game.startswith('soccer:'):
        pass
        return soccer_proposals_build(packet, ranges)
    candidates = []
    excluded = []
    missing = []
    cg = packet.get('coached_game') or {}
    mc = packet.get('coached_mc') or {}
    blocked = set()
    for row in packet.get('injury_prone') or []:
        if isinstance(row, dict) and (row.get('blocked') or row.get('block')):
            blocked.add(str(row.get('name') or row.get('player') or '').casefold())
    for rows in ((packet.get('bb_hard_filter') or {}).get('bet_tags') or {}).values():
        for row in rows or []:
            if isinstance(row, dict) and str(row.get('tag')).lower() == 'skip':
                blocked.add(str(row.get('name') or row.get('player') or '').casefold())
    for rows in (packet.get('injuries_out') or (packet.get('expectation') or {}).get('injuries_out') or {}).values():
        for row in rows or []:
            blocked.add(str(row.get('name') or row.get('player') or '').casefold() if isinstance(row, dict) else str(row).casefold())
    for side in ('home', 'away'):
        rows = packet.get('box_' + side) or []
        coached = {str(x.get('name', '')).casefold(): x for x in cg.get('lines_' + side) or []}
        monte = {str(x.get('name', '')).casefold(): x for x in mc.get('box_' + side) or []}
        if not coached:
            missing.append('coached_game.lines_' + side)
        if not monte and cg.get('layer') != 'COACHED_GAME':
            missing.append('coached_mc.box_' + side)
        for row in rows:
            name = str(row.get('name') or '')
            key = name.casefold()
            one = coached.get(key, {})
            cm = monte.get(key, {})
            if not name:
                continue
            if key in blocked or any((str(x.get('injury_status') or x.get('status') or '').lower() == 'out' for x in [row, one, cm])):
                excluded.append({'player': name, 'team_side': side, 'reason': 'OUT_or_explicit_hard_player_block'})
                continue
            minutes = [x.get('min') for x in [row, cm] if finite(x.get('min'))]
            if not minutes or min(minutes) < 12:
                excluded.append({'player': name, 'team_side': side, 'reason': 'insufficient_projected_minutes'})
                continue
            for stat, minimum, step in (('pts', 8, 5), ('tpm', 1.4, 1), ('ast', 2, 1), ('reb', 3, 1)):
                avg = row.get(stat)
                if not finite(avg) or avg < minimum:
                    continue
                evidence = {'sim_average': {'path': 'box_' + side, 'value': avg, 'minutes': row.get('min')}}
                baseline = avg
                notes = []
                if finite(cm.get(stat)):
                    baseline = min(baseline, cm[stat])
                    evidence['coached_mc_average'] = {'path': 'coached_mc.box_' + side, 'value': cm[stat], 'minutes': cm.get('min')}
                else:
                    notes.append('coached_MC_missing_no_probability_inferred')
                factor = 0.65 if stat == 'reb' else 0.7
                if min(minutes) < 20:
                    factor *= 0.8
                    notes.append('rotation_or_low_minutes_lower_target')
                if finite(one.get(stat)):
                    evidence['one_coached_game'] = {'path': 'coached_game.lines_' + side, 'value': one[stat], 'minutes': one.get('min')}
                    if one[stat] < baseline * 0.7:
                        factor *= 0.9
                        notes.append('single_coached_outcome_disagrees_modest_target_haircut_not_confidence')
                else:
                    notes.append('one_coached_game_missing')
                target = math.floor(baseline * factor / step) * step
                if target < step:
                    continue
                candidates.append({'intent_id': side + ':' + key + ':' + stat, 'player': name, 'team_side': side, 'stat': stat, 'desired_threshold': target, 'comparison': 'at_least', 'stage': 'PROPOSED_STAT_TARGET', 'market_ticker': None, 'price': None, 'probability': None, 'edge': None, 'evidence': evidence, 'reason': 'Conservative heuristic target below available average layers; not an estimated hit probability or listed line.', 'adjustments': notes, 'same_game_correlation': 'UNRESOLVED_do_not_multiply_marginals'})
    ordered = []
    pool = list(candidates)
    pc = Counter()
    tc = Counter()
    priority = {'pts': 0, 'tpm': 1, 'ast': 2, 'reb': 3}
    while pool:
        pool.sort(key=lambda x: (pc[x['team_side'], x['player']], tc[x['team_side']], priority[x['stat']], -x['desired_threshold']))
        x = pool.pop(0)
        ordered.append(x)
        pc[x['team_side'], x['player']] += 1
        tc[x['team_side']] += 1
    parlays = []
    limits = []
    for kind, (lo, hi) in ranges.items():
        if not 2 <= lo <= hi <= 30:
            limits.append({'kind': kind, 'reason': 'invalid_configured_range', 'range': [lo, hi]})
            continue
        for size in range(lo, hi + 1):
            chosen = []
            used = set()
            count = Counter()
            for leg in ordered:
                pk = (leg['team_side'], leg['player'])
                if leg['intent_id'] in used or count[pk] >= (2 if kind == 'regular' else 3):
                    continue
                chosen.append(leg)
                used.add(leg['intent_id'])
                count[pk] += 1
                if len(chosen) == size:
                    break
            if len(chosen) < size:
                limits.append({'kind': kind, 'requested_legs': size, 'supported_legs': len(chosen), 'reason': 'insufficient_distinct_supported_leg_evidence'})
                continue
            parlays.append({'kind': kind, 'size': size, 'legs': chosen, 'stage': 'PROPOSED', 'joint_probability': None, 'market_mapping': 'UNRESOLVED', 'execution_readiness': 'UNRESOLVED', 'correlation': 'SAME_GAME_correlated_player_and_team_outcomes_require_joint_samples_after_market_mapping'})
    out = {'status': 'PROPOSED' if parlays else 'INSUFFICIENT_EVIDENCE', 'game_key': game, 'configured_ranges': {k: list(v) for k, v in ranges.items()}, 'candidates': ordered, 'parlays': parlays, 'limitations': limits, 'missing_layers': missing, 'excluded': excluded, 'method': 'heuristic_conservative_stat_targets_v1_no_probability_or_edge_claim', 'order_authorized': False}
    try:
        pass
        out = annotate_proposal(out, packet)
    except Exception as ex:
        out['joint_eval'] = {'status': 'unavailable', 'reason': str(ex)[:160]}
    return out

# =============================================================================
# SECTION adaptive_edge  (from adaptive_edge.py)
# =============================================================================
"""adaptive_edge.py - dynamic, adaptive minimum edge for Line Bookie (2026-10-30). Replaces the static 8/10-pt bar.

need = clamp(floor_pts, ceiling_pts, price_base + sim_track + disagreement + line_move + bet_type + feedback + combo_legs)
  price_base   smooth price scale: mid_pts + low_price_bonus_pts / (1 + (price/low_price_scale_c)^2)  (~8 at 50c, ~9.2 at 15c, 10 at 10c)
  history_cap  sim_track + bet_type + feedback together are held within +-history_cap_pts (start near today's level)
  sim_track    graded passes (needs sim_track_min_n of them) in the same sport within +-20c of this price: if the sim's sim_p ran above how often those
               bets actually won (overconfident), raise the bar by the gap; if it ran below, lower it (shrunk toward 0 for small n)
  disagreement the bigger the sim-vs-market gap past disagree_free_pts, the more the bar rises (books usually win ties);
               +all_books_against_pts when the order says sim_vs_all_books: true
  line_move    order field line_move_c = cents our side's price moved since the packet (+ = market moved our way -> lower bar)
  bet_type     REAL settled Kalshi record for this bet type (moneyline/spread/total/prop/weather/combo): losing ROI raises, winning lowers
  feedback     pass-grade loop per sport: if positive-edge passes would have made money, lower; if they'd have lost, raise.
               Moves at most feedback_step_per_night pts per night (nightly() at night close)
  learned_from_owner  learn.py: once >= learn_mode.min_graded graded the owner bets of this type, (The owner ROI - bot ROI) loosens/tightens (+-edge_max_pts, inside history_cap)
  combo_legs   +combo_leg_pts per leg past combo_free_legs (until the combo record earns it back through bet_type)
Knobs: config\\risk_limits.json -> min_edge.adaptive (hot reload). State: state\\adaptive_edge.json. Nightly log: logs\\adaptive_edge_nightly.jsonl.
Read-only on Kalshi (settlements read at night close only). Never places anything.
  python adaptive_edge.py show <price_c> [type] [edge_pts] [sim_p] [sport]   threshold + components (use it to log PASS decisions)
  python adaptive_edge.py nightly [--no-account] [--dry]                      rebuild state (tg_notify night close does this)
"""
import json, os, sys
from datetime import datetime, timedelta
from pathlib import Path
sys.path.insert(0, str(ROOT))
adaptive_edge_CFG = ROOT / 'config' / 'risk_limits.json'
adaptive_edge_STATE = Path(os.environ.get('LB_ADAPTIVE_STATE') or ROOT / 'state' / 'adaptive_edge.json')
NLOG = Path(os.environ.get('LB_ADAPTIVE_LOG') or ROOT / 'logs' / 'adaptive_edge_nightly.jsonl')
PASSES = ROOT / 'logs' / 'pass_grades.jsonl'
WX = ('KXHIGH', 'KXLOW', 'KXRAIN', 'KXSNOW', 'KXTEMP')
adaptive_edge_DEF = {'floor_pts': 5.0, 'ceiling_pts': 20.0, 'mid_pts': 8.0, 'low_price_bonus_pts': 4.0, 'low_price_scale_c': 10.0, 'similar_price_window_c': 20, 'sim_track_prior_n': 15, 'sim_track_min_n': 8, 'history_cap_pts': 5.0, 'sim_track_max_pts': 4.0, 'sim_track_min_pts': -2.0, 'disagree_free_pts': 15.0, 'disagree_slope': 0.15, 'disagree_max_pts': 4.0, 'all_books_against_pts': 2.0, 'line_move_slope': 0.25, 'line_move_max_pts': 3.0, 'type_prior_n': 10, 'type_scale': 8.0, 'type_max_pts': 3.0, 'type_window_days': 30, 'feedback_prior_n': 20, 'feedback_scale': 6.0, 'feedback_max_pts': 3.0, 'feedback_step_per_night': 1.0, 'feedback_window_days': 14, 'combo_leg_pts': 0.5, 'combo_free_legs': 2, 'combo_leg_max_pts': 3.0}

def adaptive_edge_cfg():
    try:
        me = json.loads(adaptive_edge_CFG.read_text(encoding='utf-8-sig')).get('min_edge') or {}
    except (OSError, ValueError):
        me = {}
    ad = me.get('adaptive') or {}
    a = dict(adaptive_edge_DEF)
    a.update({k: v for k, v in ad.items() if k in adaptive_edge_DEF})
    a['enabled'] = bool(ad.get('enabled', False))
    return a

def adaptive_edge__clamp(x, lo, hi):
    return max(lo, min(hi, x))

def bet_type(tickers, combo=False):
    tks = [str(t or '').upper() for t in tickers]
    if combo or len(tks) > 1 or any((t.startswith('KXMVE') for t in tks)):
        return 'combo'
    t = tks[0] if tks else ''
    if t.startswith(WX):
        return 'weather'
    if 'SPREAD' in t:
        return 'spread'
    if 'TOTAL' in t:
        return 'total'
    if 'GAME' in t:
        return 'moneyline'
    return 'prop'

def sport_of(tickers):
    t = str((tickers or [''])[0] or '').upper()
    if t.startswith(WX):
        return 'weather'
    if t.startswith('KXNBA') or t.startswith('KXMVE'):
        return 'nba'
    return 'soccer'

def price_base(p, a):
    return a['mid_pts'] + a['low_price_bonus_pts'] / (1 + (float(p) / a['low_price_scale_c']) ** 2)

def _passes():
    try:
        return [json.loads(l) for l in open(PASSES, encoding='utf-8') if l.strip()]
    except (OSError, ValueError):
        return []

def _days_ago(ts, d):
    try:
        t = datetime.fromisoformat(str(ts).replace('Z', '+00:00'))
        return t.replace(tzinfo=None) >= datetime.now() - timedelta(days=d) if t.tzinfo is None else t >= datetime.now().astimezone() - timedelta(days=d)
    except (TypeError, ValueError):
        return False

def sim_track(sport, p, a, rows=None):
    rows = _passes() if rows is None else rows
    w = float(a['similar_price_window_c'])
    sim = [r for r in rows if r.get('status') == 'graded' and r.get('sport') == sport and (r.get('sim_p') is not None) and (r.get('ask_c') is not None) and (abs(float(r['ask_c']) - p) <= w) and (r.get('won') is not None)]
    n = len(sim)
    if n < a['sim_track_min_n']:
        return (0.0, {'n': n, 'note': 'under sim_track_min_n similar graded bets, no adjustment'})
    won = sum((1 for r in sim if r['won'])) / n
    sp = sum((float(r['sim_p']) for r in sim)) / n
    gap = (sp - won) * 100
    sh = n / (n + a['sim_track_prior_n'])
    adj = adaptive_edge__clamp(gap * sh, a['sim_track_min_pts'], a['sim_track_max_pts'])
    return (round(adj, 2), {'n': n, 'sim_p_avg': round(sp, 3), 'won_rate': round(won, 3), 'gap_pts': round(gap, 1), 'shrink': round(sh, 2)})

def _state():
    try:
        return json.loads(adaptive_edge_STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}

def compute(r, p, tickers, e=None, combo=False, a=None, rows=None, state=None):
    """Threshold + components for one order. r = the order request (dict)."""
    a = a or adaptive_edge_cfg()
    st = _state() if state is None else state
    typ = bet_type(tickers, combo)
    sport = sport_of(tickers)
    comp = {}
    comp['price_base'] = round(price_base(p, a), 2)
    comp['sim_track'], trk = sim_track(sport, p, a, rows)
    dis = 0.0
    if e is not None:
        dis = adaptive_edge__clamp(a['disagree_slope'] * max(0.0, float(e) - a['disagree_free_pts']), 0, a['disagree_max_pts'])
    if r.get('sim_vs_all_books') or r.get('books_against'):
        dis += a['all_books_against_pts']
    comp['disagreement'] = round(dis, 2)
    mv = r.get('line_move_c')
    try:
        comp['line_move'] = round(adaptive_edge__clamp(-a['line_move_slope'] * float(mv), -a['line_move_max_pts'], a['line_move_max_pts']), 2) if mv is not None else 0.0
    except (TypeError, ValueError):
        comp['line_move'] = 0.0
    ts = (st.get('types') or {}).get(typ) or {}
    comp['bet_type'] = float(ts.get('adj_pts') or 0.0)
    fb = (st.get('feedback') or {}).get(sport) or {}
    comp['feedback'] = float(fb.get('offset_pts') or 0.0)
    nl = len(tickers) if combo or len(tickers) > 1 else 0
    comp['combo_legs'] = round(adaptive_edge__clamp(a['combo_leg_pts'] * max(0, nl - a['combo_free_legs']), 0, a['combo_leg_max_pts']), 2) if nl else 0.0
    try:
        pass
        comp['learned_from_owner'], lrn = learned_adj(typ)
    except Exception as ex:
        comp['learned_from_owner'], lrn = (0.0, {'error': type(ex).__name__})
    hist = comp['sim_track'] + comp['bet_type'] + comp['feedback'] + comp['learned_from_owner']
    hc = a['history_cap_pts']
    if abs(hist) > hc:
        comp['history_cap'] = round(adaptive_edge__clamp(hist, -hc, hc) - hist, 2)
    raw = sum(comp.values())
    need = round(adaptive_edge__clamp(raw, a['floor_pts'], a['ceiling_pts']), 2)
    parts = ', '.join((f'{k} {v:+.1f}' for k, v in comp.items() if k != 'price_base' and abs(v) >= 0.05))
    return {'mode': 'adaptive', 'need_pts': need, 'raw_pts': round(raw, 2), 'floor_pts': a['floor_pts'], 'ceiling_pts': a['ceiling_pts'], 'bet_type': typ, 'sport': sport, 'components': comp, 'sim_track': trk, 'learned_from_owner': lrn, 'type_record': {k: ts.get(k) for k in ('n', 'won', 'lost', 'roi')} if ts else None, 'state_day': st.get('day'), 'summary': f'base {comp['price_base']:.1f} at {p}c' + (f', {parts}' if parts else '') + f' = {need:g}'}

def _settled_real(a):
    from kalshi_client import account
    out = []
    for s in account.settlements(500):
        if not _days_ago(s.get('settled_time'), a['type_window_days']):
            continue
        cost = float(s.get('yes_total_cost_dollars') or 0) + float(s.get('no_total_cost_dollars') or 0)
        if cost <= 0:
            continue
        rev = float(s.get('revenue') or 0) / 100
        fee = float(s.get('fee_cost') or s.get('fee_cost_dollars') or 0)
        out.append({'ticker': s.get('ticker'), 'cost': cost, 'pnl': rev - cost - fee, 'won': rev > cost + 1e-09})
    return out

def nightly(account_read=True, write=True, day=None):
    a = adaptive_edge_cfg()
    prev = _state()
    day = day or (datetime.now() - timedelta(hours=6)).strftime('%Y-%m-%d')
    new = {'day': day, 'built_at': datetime.now().isoformat(timespec='seconds'), 'types': dict(prev.get('types') or {}), 'feedback': {}}
    if account_read:
        try:
            real = _settled_real(a)
            agg = {}
            for x in real:
                t = bet_type([x['ticker']])
                g = agg.setdefault(t, {'n': 0, 'won': 0, 'lost': 0, 'stake': 0.0, 'pnl': 0.0})
                g['n'] += 1
                g['won' if x['won'] else 'lost'] += 1
                g['stake'] += x['cost']
                g['pnl'] += x['pnl']
            types = {}
            for t, g in agg.items():
                roi = g['pnl'] / g['stake'] if g['stake'] else 0.0
                sh = g['n'] / (g['n'] + a['type_prior_n'])
                types[t] = dict(g, stake=round(g['stake'], 2), pnl=round(g['pnl'], 2), roi=round(roi, 3), shrink=round(sh, 2), adj_pts=round(adaptive_edge__clamp(-roi * a['type_scale'] * sh, -a['type_max_pts'], a['type_max_pts']), 2))
            new['types'] = types
            new['types_src'] = f'kalshi settlements, last {a['type_window_days']}d'
        except Exception as ex:
            new['types_src'] = f'kept previous ({type(ex).__name__})'
    else:
        new['types_src'] = 'kept previous (no account read)'
    rows = [r for r in _passes() if r.get('status') == 'graded' and (r.get('edge_after_fee_c') or 0) > 0 and (r.get('shadow_pnl_usd') is not None) and _days_ago(r.get('decided'), a['feedback_window_days'])]
    pf = prev.get('feedback') or {}
    for sp in ('nba', 'soccer', 'weather'):
        rs = [r for r in rows if r.get('sport') == sp]
        n = len(rs)
        roi = sum((float(r['shadow_pnl_usd']) for r in rs)) / n if n else 0.0
        sh = n / (n + a['feedback_prior_n'])
        target = round(adaptive_edge__clamp(-roi * a['feedback_scale'] * sh, -a['feedback_max_pts'], a['feedback_max_pts']), 2)
        old = float((pf.get(sp) or {}).get('offset_pts') or 0.0)
        if prev.get('day') == day:
            old = float((pf.get(sp) or {}).get('prev_offset_pts', old))
        step = a['feedback_step_per_night']
        off = round(old + adaptive_edge__clamp(target - old, -step, step), 2)
        new['feedback'][sp] = {'n': n, 'won': sum((1 for r in rs if r.get('won'))), 'shadow_roi': round(roi, 3), 'shrink': round(sh, 2), 'target_pts': target, 'prev_offset_pts': old, 'offset_pts': off}
    ex = []
    for p, t, sp in ((50, 'moneyline', 'nba'), (85, 'weather', 'weather'), (30, 'combo', 'nba')):
        ex.append(f'{t} {p}c: {compute({}, p, ['KXMVE-X', 'Y'] if t == 'combo' else ['KXLOWTX-1'] if t == 'weather' else ['KXNBAGAME-X'], None, t == 'combo', a, None, new)['need_pts']:g}')
    new['line'] = 'Min edge tonight ' + '; '.join(ex) + ' pts (' + ', '.join((f'{k} fb {v['offset_pts']:+.1f}' for k, v in new['feedback'].items())) + ')'
    if write:
        adaptive_edge_STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = adaptive_edge_STATE.with_suffix('.tmp')
        tmp.write_text(json.dumps(new, indent=1), encoding='utf-8')
        os.replace(tmp, adaptive_edge_STATE)
        NLOG.parent.mkdir(parents=True, exist_ok=True)
        with open(NLOG, 'a', encoding='utf-8') as f:
            f.write(json.dumps(new) + '\n')
    return new

def adaptive_edge_cli():
    a = sys.argv[1:]
    if a[:1] == ['nightly']:
        print(json.dumps(nightly(account_read='--no-account' not in a, write='--dry' not in a), indent=1))
    elif a[:1] == ['show'] and len(a) >= 2:
        p = float(a[1])
        typ = a[2] if len(a) > 2 else 'moneyline'
        e = float(a[3]) if len(a) > 3 else None
        named = [x.lower() for x in a[2:] if x.lower() in ('nba', 'soccer', 'weather')]
        sp = named[-1] if named else a[5] if len(a) > 5 else 'weather' if typ == 'weather' else 'nba'
        tk = {'weather': ['KXLOWTX-1'], 'combo': ['KXMVE-X', 'Y']}.get(typ, [{'nba': 'KXNBAGAME-X', 'soccer': 'KXEPLGAME-X'}.get(sp, 'KXNBAGAME-X')])
        tk = [t.replace('GAME', {'spread': 'SPREAD', 'total': 'TOTAL', 'prop': 'PTS'}.get(typ, 'GAME')) for t in tk]
        print(json.dumps(compute({}, p, tk, e, typ == 'combo'), indent=1))
    else:
        print(__doc__)

# =============================================================================
# SECTION learn  (from learn.py)
# =============================================================================
"""learn.py - Line Bookie LEARN MODE (2026-10-30). Records the owner's OWN bets + reasoning, grades them, distills his
approach into weighted rules the chair applies to its own picks. Never places, cancels or changes orders.

Goal stays winning the payout: his approach informs judgment, never overrides evidence (sim edge, adaptive bar, risk limits).
Every rule is outcome-weighted: weight = clamp(w_min, w_max, 1 + roi * n/(n+prior)) from graded results; losing rules fade,
winning rules gain. Rules under min_n graded results are 'probation' (weight 1, advisory only).

Toggle: config\\risk_limits.json -> learn_mode {enabled, min_graded, edge_max_pts, ...} (default on, hot read every call).
Files:
  state\\owner_bets.jsonl          one row per the owner bet (manual Kalshi fill or teach note), with context snapshot + bot verdict + grade
  state\\owner_rules.json          rules: {id, text, applies{bet_type,price_lo,price_hi,sport,legs_max}, source, n, won, roi, weight}
  state\\owner_approach.json/.md   distilled profile + weighted rules (chair reads the .md every packet)
  logs\\owner_influenced.jsonl     chair picks/passes influenced by a rule (graded per rule)
  comms\\teach\\*.json|*.txt       drop files -> ingested as teach notes ({ticker, why, stake_usd, side, price_c, rules:[...]})
CLI:
  python learn.py scan                      detect manual (non-bot) Kalshi fills -> owner_bets (read-only)
  python learn.py note --ticker T --why ".." [--side yes|no] [--price 45] [--stake 2] [--legs T1,T2] [--when ".."]
  python learn.py rule --id ID --text ".." [--type moneyline] [--lo 20] [--hi 60] [--sport nba] [--legs-max 3]
  python learn.py tag --ticker T --rules ID1,ID2 --action bet|pass [--side yes] [--price 40]   log a pick influenced by his approach
  python learn.py brief [ticker] [price_c]  approach + matching weighted rules for one packet (paste in review)
  python learn.py grade                      grade settled the owner bets + influenced picks, rebuild profile/rules/approach
  python learn.py line                       one-line summary for the Telegram night close
"""
import json, os, sys, glob, time, uuid
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(ROOT))
learn_D = Path(os.environ.get('LB_LEARN_DIR') or ROOT)
BETS = learn_D / 'state' / 'owner_bets.jsonl'
RULES = learn_D / 'state' / 'owner_rules.json'
APPJ = learn_D / 'state' / 'owner_approach.json'
APPM = learn_D / 'state' / 'owner_approach.md'
INFL = learn_D / 'logs' / 'owner_influenced.jsonl'
learn_SEEN = learn_D / 'state' / 'owner_learn_seen.json'
TEACH = learn_D / 'comms' / 'teach'
learn_CFG = ROOT / 'config' / 'risk_limits.json'
BOT_LOGS = [ROOT / 'logs' / 'kalshi' / n for n in ('order_echo.jsonl', 'orders.jsonl', 'agent_exec.jsonl', 'combos.jsonl')]
learn_DEF = {'enabled': True, 'min_graded': 5, 'prior_n': 10, 'w_min': 0.25, 'w_max': 1.75, 'edge_max_pts': 2.0, 'edge_scale': 6.0, 'scan_lookback_h': 48}

def learn_cfg():
    try:
        lm = json.loads(learn_CFG.read_text(encoding='utf-8-sig')).get('learn_mode') or {}
    except (OSError, ValueError):
        lm = {}
    a = dict(learn_DEF)
    a.update({k: v for k, v in lm.items() if k in learn_DEF})
    return a

def learn_now():
    return datetime.now().astimezone().isoformat(timespec='seconds')

def learn__clamp(x, lo, hi):
    return max(lo, min(hi, x))

def learn__rows(p):
    try:
        return [json.loads(l) for l in open(p, encoding='utf-8') if l.strip()]
    except (OSError, ValueError):
        return []

def _write_rows(p, rows):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    tmp.write_text(''.join((json.dumps(r) + '\n' for r in rows)), encoding='utf-8')
    os.replace(tmp, p)

def learn__wj(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj, indent=1) if not isinstance(obj, str) else obj, encoding='utf-8')
    os.replace(tmp, p)

def _rj(p, d):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return d

def _append(p, row):
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row) + '\n')

def learn__packet_for(tk):
    """Newest packet (last 3 days) that mentions this ticker or its event."""
    ev = tk.rsplit('-', 1)[0] if tk.count('-') >= 2 else tk
    files = []
    for sub in ('basketball', 'soccer', 'weather'):
        files += glob.glob(str(ROOT / sub / 'packets' / '**' / '*.json'), recursive=True)
    files += glob.glob(str(ROOT / 'comms' / '*' / '*.json'))
    cut = time.time() - 3 * 86400
    files = sorted((f for f in files if os.path.getmtime(f) >= cut), key=os.path.getmtime, reverse=True)
    for f in files[:400]:
        try:
            txt = open(f, encoding='utf-8').read()
        except OSError:
            continue
        if tk in txt or ev in txt:
            try:
                return (f, json.loads(txt))
            except ValueError:
                return (f, None)
    return (None, None)

def learn__find(obj, keys, depth=0):
    if depth > 4 or obj is None:
        return None
    if isinstance(obj, dict):
        for k in keys:
            if obj.get(k) not in (None, '', [], {}):
                return obj[k]
        for v in obj.values():
            if isinstance(v, (dict, list)):
                r = learn__find(v, keys, depth + 1)
                if r not in (None, '', [], {}):
                    return r
    elif isinstance(obj, list):
        for v in obj[:20]:
            r = learn__find(v, keys, depth + 1)
            if r not in (None, '', [], {}):
                return r
    return None

def snapshot(tk, price_c=None, legs=None, side='yes'):
    pass
    tks = legs or [tk]
    combo = len(tks) > 1
    f, pkt = learn__packet_for(tk)
    sim_p = None
    if pkt:
        for k in ('sim_p', 'p_model', 'sim_prob'):
            v = learn__find(pkt, [k])
            if isinstance(v, (int, float)):
                sim_p = float(v)
                break
    edge = None
    if sim_p is not None and price_c is not None:
        p = sim_p if side == 'yes' else 1 - sim_p
        edge = round(p * 100 - float(price_c) - 7 * (price_c / 100) * (1 - price_c / 100), 2)
    snap = {'packet': os.path.basename(f) if f else None, 'sim_p': sim_p, 'price_c': price_c, 'edge_after_fee_pts': edge, 'line_move_c': learn__find(pkt, ['line_move_c']) if pkt else None, 'injuries_news': str(learn__find(pkt, ['injuries', 'news', 'notes']) or '')[:300] if pkt else None, 'start_time': learn__find(pkt, ['tip', 'tipoff', 'kickoff', 'start_time', 'commence_time']) if pkt else None, 'bet_type': bet_type(tks, combo), 'sport': sport_of(tks), 'legs': tks if combo else None}
    try:
        st = snap['start_time']
        if st:
            snap['mins_to_start'] = round((datetime.fromisoformat(str(st).replace('Z', '+00:00')) - datetime.now().astimezone()).total_seconds() / 60)
    except (TypeError, ValueError):
        pass
    bar = None
    if price_c is not None:
        try:
            bar = compute({'line_move_c': snap['line_move_c']}, float(price_c), tks, edge, combo)
            snap['edge_bar'] = {'need_pts': bar['need_pts'], 'components': bar['components'], 'summary': bar['summary']}
        except Exception as ex:
            snap['edge_bar'] = {'error': type(ex).__name__}
    if edge is None or bar is None:
        bot = {'action': 'pass', 'why': 'no sim price for this market in packets' if sim_p is None else 'no price'}
    elif edge >= bar['need_pts']:
        bot = {'action': 'bet', 'why': f'edge {edge:+.1f} >= bar {bar['need_pts']}'}
    else:
        bot = {'action': 'pass', 'why': f'edge {edge:+.1f} < bar {bar['need_pts']}'}
    snap['bot_would'] = bot
    return snap

def _bot_order_ids():
    ids = set()
    for p in BOT_LOGS:
        for r in learn__rows(p):
            for k in ('order_id', 'client_order_id'):
                v = r.get(k) or (r.get('order') or {}).get(k) if isinstance(r, dict) else None
                if v:
                    ids.add(str(v))
    return ids

def _bot_tickers():
    """FIX 2026-10-30 (chair): RFQ-accepted combo fills carry an order_id the bot never logs (combos.jsonl has
    rfq_id/quote_id only), so scan() misread the bot's own SGP fills as the owner manual bets. Collect the bot's combo
    market tickers (combos.jsonl 'combo', parlay_ledger 'ticker' on combo rows) and skip fills on them."""
    t = set()
    for r in learn__rows(ROOT / 'logs' / 'kalshi' / 'combos.jsonl'):
        if isinstance(r, dict) and r.get('combo'):
            t.add(str(r['combo']))
    for r in learn__rows(ROOT / 'logs' / 'parlay_ledger.jsonl'):
        if isinstance(r, dict) and r.get('combo') and r.get('ticker'):
            t.add(str(r['ticker']))
    return t

def _fills():
    fake = os.environ.get('LB_LEARN_FILLS')
    if fake:
        return _rj(fake, [])
    from kalshi_client import client
    since = int(time.time() - learn_cfg()['scan_lookback_h'] * 3600)
    return (client.get('/portfolio/fills', {'min_ts': since, 'limit': 200}) or {}).get('fills') or []

def learn__fp(f):
    side = 'yes' if (f.get('side') or '').lower() == 'yes' else 'no'
    v = f.get(f'{side}_price')
    if v is None and f.get(f'{side}_price_dollars') is not None:
        v = round(float(f[f'{side}_price_dollars']) * 100)
    return (side, v)

def scan():
    if not learn_cfg()['enabled']:
        return {'enabled': False}
    seen = set(_rj(learn_SEEN, []))
    bot = _bot_order_ids()
    bot_tk = _bot_tickers()
    agg = {}
    for f in _fills():
        oid = f.get('order_id')
        if not oid or oid in seen or oid in bot or ((f.get('action') or 'buy') != 'buy'):
            continue
        if (f.get('ticker') or f.get('market_ticker')) in bot_tk:
            continue
        side, p = learn__fp(f)
        a = agg.setdefault(oid, {'ticker': f.get('ticker') or f.get('market_ticker'), 'side': side, 'price_c': p, 'count': 0.0, 'ts': f.get('created_time')})
        a['count'] += float(f.get('count') or f.get('count_fp') or 0)
    new = []
    for oid, a in agg.items():
        row = {'id': oid, 'src': 'manual_fill', 'at': learn_now(), 'fill_time': a['ts'], 'ticker': a['ticker'], 'side': a['side'], 'price_c': a['price_c'], 'count': a['count'], 'stake_usd': round((a['price_c'] or 0) * a['count'] / 100, 2), 'why': None, 'status': 'open', 'ctx': snapshot(a['ticker'], a['price_c'], side=a['side'])}
        _append(BETS, row)
        new.append(row)
        seen.add(oid)
    learn__wj(learn_SEEN, sorted(seen))
    return {'new_manual_bets': len(new), 'rows': new}

def note(tk, why, side=None, price=None, stake=None, legs=None, when=None, rules=None):
    rows = learn__rows(BETS)
    for r in reversed(rows):
        if r.get('ticker') == tk and (not r.get('why')) and (r.get('status') == 'open'):
            r['why'] = why
            r['when_note'] = when
            r['noted_at'] = learn_now()
            _write_rows(BETS, rows)
            _rules_from_note(r, rules)
            return {'attached_to': r['id']}
    p = float(price) if price is not None else None
    row = {'id': 'teach-' + uuid.uuid4().hex[:8], 'src': 'teach_note', 'at': learn_now(), 'ticker': tk, 'side': side or 'yes', 'price_c': p, 'stake_usd': stake, 'why': why, 'when_note': when, 'status': 'open' if p is not None else 'note_only', 'ctx': snapshot(tk, p, legs, side or 'yes')}
    _append(BETS, row)
    _rules_from_note(row, rules)
    return {'logged': row['id']}

def _rules_from_note(row, rule_ids):
    if not rule_ids:
        return
    rows = learn__rows(BETS)
    for r in rows:
        if r['id'] == row['id']:
            r['rules'] = list(rule_ids)
    _write_rows(BETS, rows)

def ingest_teach():
    out = []
    for f in sorted(glob.glob(str(TEACH / '*.json')) + glob.glob(str(TEACH / '*.txt'))):
        try:
            txt = open(f, encoding='utf-8').read()
            d = json.loads(txt) if f.endswith('.json') else {'why': txt.strip(), 'ticker': Path(f).stem.split('__')[0]}
            out.append(note(d['ticker'], d.get('why', ''), d.get('side'), d.get('price_c'), d.get('stake_usd'), d.get('legs'), d.get('when'), d.get('rules')))
            done = TEACH / 'done'
            done.mkdir(parents=True, exist_ok=True)
            os.replace(f, done / (datetime.now().strftime('%Y%m%d_%H%M%S_') + Path(f).name))
        except (OSError, ValueError, KeyError) as ex:
            out.append({'file': Path(f).name, 'error': type(ex).__name__})
    return out

def add_rule(rid, text, applies, source='owner_said'):
    rs = _rj(RULES, {})
    old = rs.get(rid) or {}
    rs[rid] = dict(old, id=rid, text=text, applies={k: v for k, v in applies.items() if v not in (None, '')}, source=source, added=old.get('added') or learn_now())
    learn__wj(RULES, rs)
    return rs[rid]

def tag(tk, rule_ids, action, side=None, price=None):
    row = {'at': learn_now(), 'ticker': tk, 'rules': rule_ids, 'action': action, 'side': side, 'price_c': price, 'status': 'open'}
    _append(INFL, row)
    return row

def _result(tk):
    fake = os.environ.get('LB_LEARN_RESULTS')
    if fake:
        return _rj(fake, {}).get(tk)
    from kalshi_client import client
    m = (client.get(f'/markets/{tk}') or {}).get('market') or {}
    r = (m.get('result') or '').lower()
    return r if r in ('yes', 'no') else None

def _grade_row(r):
    if r.get('status') != 'open' or r.get('price_c') is None:
        return False
    tks = (r.get('ctx') or {}).get('legs') or [r['ticker']]
    res = [_result(t) for t in tks]
    if any((x is None for x in res)):
        return False
    side = r.get('side') or 'yes'
    won = all((x == side for x in res)) if len(tks) > 1 else res[0] == side
    P = float(r['price_c']) / 100
    r['won'] = won
    r['status'] = 'graded'
    r['graded_at'] = learn_now()
    r['roi_per_1'] = round(((1 - P) / P if won else -1.0) - 0.07 * (1 - P), 3)
    bw = ((r.get('ctx') or {}).get('bot_would') or {}).get('action')
    r['bot_roi_per_1'] = r['roi_per_1'] if bw == 'bet' else 0.0
    return True

def _bucket(p):
    if p is None:
        return '?'
    return '<15c' if p < 15 else '15-35c' if p < 35 else '35-65c' if p < 65 else '65c+'

def _matches(rule, ctx, price):
    ap = rule.get('applies') or {}
    if ap.get('bet_type') and ap['bet_type'] != ctx.get('bet_type'):
        return False
    if ap.get('sport') and ap['sport'] != ctx.get('sport'):
        return False
    if price is not None:
        if ap.get('price_lo') is not None and price < float(ap['price_lo']):
            return False
        if ap.get('price_hi') is not None and price > float(ap['price_hi']):
            return False
    if ap.get('legs_max') is not None and len(ctx.get('legs') or [1]) > int(ap['legs_max']):
        return False
    return True

def _rec(rows):
    g = [r for r in rows if r.get('status') == 'graded']
    n = len(g)
    won = sum((1 for r in g if r.get('won')))
    roi = sum((r.get('roi_per_1', 0) for r in g)) / n if n else 0.0
    return {'n': n, 'won': won, 'lost': n - won, 'roi': round(roi, 3)}

def learn_grade():
    a = learn_cfg()
    ingest_teach()
    bets = learn__rows(BETS)
    ch = sum((_grade_row(r) for r in bets))
    if ch:
        _write_rows(BETS, bets)
    infl = learn__rows(INFL)
    for r in infl:
        if r.get('status') == 'open' and r.get('action') == 'bet' and (r.get('price_c') is not None):
            res = _result(r['ticker'])
            if res:
                P = float(r['price_c']) / 100
                r['won'] = res == (r.get('side') or 'yes')
                r['status'] = 'graded'
                r['roi_per_1'] = round(((1 - P) / P if r['won'] else -1.0) - 0.07 * (1 - P), 3)
    _write_rows(INFL, infl) if infl else None
    owner = [r for r in bets if r.get('price_c') is not None]
    rs = _rj(RULES, {})
    cnt = {}
    for r in owner:
        c = r.get('ctx') or {}
        cnt.setdefault((c.get('bet_type'), _bucket(r['price_c'])), []).append(r)
    for (bt, bk), rr in cnt.items():
        if bt and len(rr) >= 2:
            rid = f'auto_{bt}_{bk}'.replace('<', 'lt').replace('+', 'plus').replace('-', '_')
            lo, hi = {'<15c': (0, 14), '15-35c': (15, 34), '35-65c': (35, 64), '65c+': (65, 99)}.get(bk, (None, None))
            if rid not in rs:
                rs[rid] = {'id': rid, 'text': f'The owner takes {bt} at {bk}', 'applies': {'bet_type': bt, 'price_lo': lo, 'price_hi': hi}, 'source': 'auto_from_his_bets', 'added': learn_now()}
    for rid, rule in rs.items():
        mine = [r for r in owner if rid in (r.get('rules') or []) or (rule.get('source') == 'auto_from_his_bets' and _matches(rule, r.get('ctx') or {}, r['price_c']))]
        tagged = [r for r in infl if rid in (r.get('rules') or [])]
        rec = _rec(mine + tagged)
        sh = rec['n'] / (rec['n'] + a['prior_n'])
        rule.update(rec, shrink=round(sh, 2), owner_n=len(mine), chair_n=len(tagged), weight=round(learn__clamp(1 + rec['roi'] * sh, a['w_min'], a['w_max']), 2) if rec['n'] >= a['min_graded'] else 1.0, status='active' if rec['n'] >= a['min_graded'] else 'probation')
    learn__wj(RULES, rs)
    prof = profile(owner, a)
    app = {'built_at': learn_now(), 'enabled': a['enabled'], 'profile': prof, 'rules': sorted(rs.values(), key=lambda r: -r.get('weight', 1))}
    learn__wj(APPJ, app)
    learn__wj(APPM, _md(app))
    return {'graded_now': ch, 'owner_bets': len(owner), 'rules': len(rs), 'line': learn_line(app)}

def profile(owner, a):
    g = [r for r in owner if r.get('status') == 'graded']

    def agg(key):
        out = {}
        for r in owner:
            k = key(r)
            out.setdefault(k, []).append(r)
        return {k: dict(_rec(v), count=len(v)) for k, v in out.items()}
    stakes = sorted((float(r.get('stake_usd') or 0) for r in owner if r.get('stake_usd')))
    edges = sorted((float((r.get('ctx') or {}).get('edge_after_fee_pts')) for r in owner if (r.get('ctx') or {}).get('edge_after_fee_pts') is not None))
    mts = [r['ctx']['mins_to_start'] for r in owner if (r.get('ctx') or {}).get('mins_to_start') is not None]
    legs = [len(r['ctx']['legs']) for r in owner if (r.get('ctx') or {}).get('legs')]
    dis = [r for r in g if ((r.get('ctx') or {}).get('bot_would') or {}).get('action') == 'pass']
    agree = [r for r in g if ((r.get('ctx') or {}).get('bot_would') or {}).get('action') == 'bet']
    lr, br = (_rec(g), {'n': len(agree), 'won': sum((1 for r in agree if r.get('won')))})
    me = lambda xs: xs[len(xs) // 2] if xs else None
    return {'n': len(owner), 'graded': lr, 'by_type': agg(lambda r: (r.get('ctx') or {}).get('bet_type')), 'by_price': agg(lambda r: _bucket(r.get('price_c'))), 'median_stake_usd': me(stakes), 'median_edge_pts': me(edges), 'edge_range_pts': [edges[0], edges[-1]] if edges else None, 'median_mins_to_start': me(mts), 'median_legs': me(legs), 'bot_agreed': br, 'bot_would_pass': dict(_rec(dis)), 'learned_ready': lr['n'] >= a['min_graded']}

def learned_adj(bet_type, a=None):
    """adaptive_edge component: <0 when the owner beats the bot on this bet type (bar loosens), >0 when he loses. 0 under min_graded."""
    a = a or learn_cfg()
    if not a['enabled']:
        return (0.0, {'note': 'learn mode off'})
    owner = [r for r in learn__rows(BETS) if r.get('status') == 'graded' and (r.get('ctx') or {}).get('bet_type') == bet_type]
    n = len(owner)
    if n < a['min_graded']:
        return (0.0, {'n': n, 'note': f'under {a['min_graded']} graded the owner bets on {bet_type}'})
    lroi = sum((r['roi_per_1'] for r in owner)) / n
    broi = sum((r.get('bot_roi_per_1', 0) for r in owner)) / n
    sh = n / (n + a['prior_n'])
    adj = learn__clamp(-(lroi - broi) * a['edge_scale'] * sh, -a['edge_max_pts'], a['edge_max_pts'])
    return (round(adj, 2), {'n': n, 'owner_roi': round(lroi, 3), 'bot_roi': round(broi, 3), 'shrink': round(sh, 2)})

def learn_brief(tk=None, price=None):
    app = _rj(APPJ, {}) or {}
    if not app:
        learn_grade()
        app = _rj(APPJ, {})
    ctx = snapshot(tk, price) if tk else {}
    rules = [r for r in app.get('rules', []) if not tk or _matches(r, ctx, price)]
    return {'learn_mode': learn_cfg()['enabled'], 'line': learn_line(app), 'matching_rules': [{k: r.get(k) for k in ('id', 'text', 'weight', 'status', 'n', 'won', 'roi')} for r in rules], 'how_to_use': 'Rules inform judgment only. Weight>1 = his approach has won here (lean in); <1 = it has lost (lean away). Never take a bet the sim/edge bar/risk limits reject because of a rule. If a rule changed your pick, run learn.py tag.'}

def learn_line(app=None):
    app = app or _rj(APPJ, {}) or {}
    p = app.get('profile') or {}
    if not p:
        return 'Learn mode: no the owner bets yet.'
    g = p.get('graded') or {}
    dis = p.get('bot_would_pass') or {}
    tops = [r for r in app.get('rules', []) if r.get('status') == 'active']
    s = f'Learn mode: {p.get('n', 0)} the owner bets, {g.get('won', 0)}-{g.get('lost', 0)} graded (ROI {g.get('roi', 0):+.0%})'
    if dis.get('n'):
        s += f"; where the bot would have passed he's {dis['won']}-{dis['lost']} (ROI {dis['roi']:+.0%})"
    if tops:
        s += '; top rule ' + f'{tops[0]['text']} w{tops[0]['weight']}'
    return s + '.'

def _md(app):
    p = app['profile']
    L = [f"# The owner's approach (learn mode, built {app['built_at']})", '', 'Informs judgment, never overrides evidence. Weight >1 = has won after grading, <1 = has lost. Probation = under min_graded.', '', f'- {learn_line(app)}', f'- Median stake ${p.get('median_stake_usd')}, median edge he accepts {p.get('median_edge_pts')} pts (range {p.get('edge_range_pts')}), median {p.get('median_mins_to_start')} min before start, median legs {p.get('median_legs')}', f'- By type: ' + ', '.join((f'{k} {v['count']} ({v['won']}-{v['lost']})' for k, v in (p.get('by_type') or {}).items())), f'- By price: ' + ', '.join((f'{k} {v['count']} ({v['won']}-{v['lost']})' for k, v in (p.get('by_price') or {}).items())), '', '## Rules']
    for r in app['rules']:
        L.append(f'- `{r['id']}` w{r.get('weight', 1)} [{r.get('status', 'probation')}, {r.get('won', 0)}-{r.get('lost', 0)}, ROI {r.get('roi', 0):+.0%}] {r['text']}  applies {r.get('applies')}')
    return '\n'.join(L) + '\n'

def _arg(a, k, d=None):
    return a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else d

def learn_cli():
    a = sys.argv[1:]
    cmd = a[:1][0] if a else ''
    lst = lambda s: [x.strip() for x in s.split(',') if x.strip()] if s else None
    if cmd == 'scan':
        r = scan()
        r.pop('rows', None)
        r['teach'] = ingest_teach()
        out = r
    elif cmd == 'note':
        out = note(_arg(a, '--ticker'), _arg(a, '--why', ''), _arg(a, '--side'), _arg(a, '--price'), _arg(a, '--stake'), lst(_arg(a, '--legs')), _arg(a, '--when'), lst(_arg(a, '--rules')))
    elif cmd == 'rule':
        out = add_rule(_arg(a, '--id'), _arg(a, '--text', ''), {'bet_type': _arg(a, '--type'), 'sport': _arg(a, '--sport'), 'price_lo': _arg(a, '--lo') and float(_arg(a, '--lo')), 'price_hi': _arg(a, '--hi') and float(_arg(a, '--hi')), 'legs_max': _arg(a, '--legs-max') and int(_arg(a, '--legs-max'))})
    elif cmd == 'tag':
        out = tag(_arg(a, '--ticker'), lst(_arg(a, '--rules')), _arg(a, '--action', 'bet'), _arg(a, '--side'), _arg(a, '--price') and float(_arg(a, '--price')))
    elif cmd == 'brief':
        pl = lst(_arg(a, '--players')) if '--players' in a else []
        pa = [x for x in a[1:] if not x.startswith('--') and x not in pl]
        out = learn_brief(pa[0] if pa else None, float(pa[1]) if len(pa) > 1 else None)
        if pl:
            pass
            out['player_tags'] = flags(pl)
    elif cmd == 'tag-player':
        pass
        s = set_tags(a[1], a[2].split(','), _arg(a, '--team'), _arg(a, '--said'), '--verify' in a, _arg(a, '--note'))
        player_tags_save(s)
        sync()
        out = get(a[1], s)
    elif cmd == 'grade':
        out = learn_grade()
    elif cmd == 'line':
        out = learn_line()
    else:
        print(__doc__)
        sys.exit(0)
    print(json.dumps(out, indent=1, default=str))

# =============================================================================
# SECTION risk_limits  (from risk_limits.py)
# =============================================================================
"""risk_limits.py - hard money-management limits for order_intake (2026-10-28).
All knobs live in config\\risk_limits.json (re-read on every order = hot reload). See config\\RISK_LIMITS.md.
check(r, price_c, count, legs) -> info dict, or raises RiskReject(reason). Never places anything.
log_decision(rc) appends one line to logs\\kalshi\\bet_reasons.jsonl.
"""
import json
import os
import re
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
risk_limits_CFG = ROOT / 'config' / 'risk_limits.json'
DAY = Path(os.environ.get('LB_RISK_DAY') or ROOT / 'state' / 'risk_day.json')
risk_limits_LOG = Path(os.environ.get('LB_BET_REASONS') or ROOT / 'logs' / 'kalshi' / 'bet_reasons.jsonl')

class RiskReject(Exception):
    pass

def risk_limits_load():
    try:
        cfg_path = (Path(os.environ['LB_ROOT']) if os.environ.get('LB_ROOT') else ROOT) / 'config' / 'risk_limits.json'
        return json.loads(cfg_path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}

def risk_limits__on(c, k):
    v = c.get(k)
    return isinstance(v, dict) and v.get('enabled', v.get('value', True)) not in (False, None)

def fee_c(p):
    P = p / 100.0
    return 7.0 * P * (1 - P)

def edge_pts(r, p):
    """Edge after fees in points (cents). p_model wins; else edge_pts / edge_c from the request."""
    q = r.get('p_model', r.get('sim_p', r.get('fair_p')))
    try:
        if q is not None:
            q = float(q)
            q = q / 100 if q > 1 else q
            return (round(q * 100 - p - fee_c(p), 2), q)
    except (TypeError, ValueError):
        pass
    for k in ('edge_pts', 'edge_c', 'edge'):
        if r.get(k) is not None:
            try:
                e = float(r[k])
                return (e, (p + fee_c(p) + e) / 100)
            except (TypeError, ValueError):
                pass
    return (None, None)

def has_live(sources):
    for s in sources or []:
        if isinstance(s, dict) and (s.get('live') or 'live' in str(s.get('name', '')).lower()):
            return True
        if isinstance(s, str) and 'live' in s.lower():
            return True
    return False

def risk_limits__event(tk):
    return tk.rsplit('-', 1)[0] if tk.count('-') >= 2 else tk

def _theme(r, tk, prefixes):
    if r.get('theme'):
        return str(r['theme'])
    s = tk.split('-')[0]
    for pf in prefixes:
        if s.startswith(pf):
            return pf
    return s

def _today(ts):
    try:
        return datetime.fromisoformat(str(ts).replace('Z', '+00:00')).astimezone().date() == date.today()
    except ValueError:
        return False

def _bot_ids(days=1):
    """2026-10-31: order ids / client ids / tickers the bot itself sent, from logs\\kalshi. Manual bets are not in here."""
    from kalshi_client import client as _c
    from datetime import timedelta
    keep = {(date.today() - timedelta(days=i)).isoformat() for i in range(days + 1)}
    ids, tks = (set(), set())

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ('order_id', 'client_order_id') and isinstance(v, str):
                    ids.add(v)
                elif isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for fn in ('orders.jsonl', 'agent_exec.jsonl'):
        try:
            lines = (_c.LOG_DIR / fn).read_text(encoding='utf-8', errors='replace').splitlines()[-3000:]
        except OSError:
            continue
        for ln in lines:
            if not any((d in ln for d in keep)):
                continue
            try:
                row = json.loads(ln)
            except ValueError:
                continue
            if str(row.get('outcome') or row.get('status') or '').lower() in ('skipped_pass', 'invalid', 'declined', 'refused', 'refused_kill_switch', 'refused_funding', 'no_quote_at_price', 'error'):
                continue
            walk(row)
            for k in ('ticker', 'combo'):
                if isinstance(row.get(k), str):
                    tks.add(row[k])
    return (ids, tks)

def _is_bot(o, ids, tks):
    return o.get('order_id') in ids or o.get('client_order_id') in ids or o.get('ticker') in tks

def risk_limits_context():
    """Live account snapshot (reads only)."""
    from kalshi_client import account, client
    cash = float(account.balance())
    pos = account.positions()
    rest = client.get('/portfolio/orders', {'status': 'resting', 'limit': 200}).get('orders') or []
    fills = [f for f in account.fills(200) if _today(f.get('created_time')) and f.get('action', 'buy') == 'buy']
    try:
        _ids, _tks = _bot_ids()
    except Exception:
        _ids = _tks = None
    if _ids is not None:
        manual_fills = [f for f in fills if not _is_bot(f, _ids, _tks)]
        fills = [f for f in fills if _is_bot(f, _ids, _tks)]
        rest = [o for o in rest if _is_bot(o, _ids, _tks)]
    else:
        manual_fills = []
    sett = [s for s in account.settlements(200) if _today(s.get('settled_time'))]
    held = []
    for x in pos:
        q = float(x.get('position_fp') or 0)
        if q:
            held.append({'ticker': x['ticker'], 'side': 'yes' if q > 0 else 'no', 'cost': abs(float(x.get('market_exposure_dollars') or 0))})
    rst = [{'ticker': o.get('ticker'), 'side': o.get('side'), 'cost': float(o.get('remaining_count') or o.get('remaining_count_fp') or 0) * float(o.get(f'{o.get('side')}_price') or 0) / 100} for o in rest]
    spent = 0.0
    lot = set()
    for f in fills:
        pr = float(f.get(f'{f.get('side')}_price_dollars') or 0)
        n = float(f.get('count_fp') or 0)
        spent += pr * n
        if pr * 100 < 5:
            lot.add(f.get('ticker'))
    st = []
    for s in sett:
        cost = float(s.get('yes_total_cost_dollars') or 0) + float(s.get('no_total_cost_dollars') or 0)
        st.append({'ticker': s.get('ticker'), 'won': float(s.get('revenue') or 0) / 100 > cost + 1e-09})
    return {'cash': cash, 'held': held, 'resting': rst, 'spent_today': spent + sum((o['cost'] for o in rst)), 'lottery_today': len(lot), 'lottery_lane': lottery_lane_value(), 'settled_today': st, 'fill_tickers_today': sorted({f.get('ticker') for f in fills if f.get('ticker')}), 'manual_spent_today': round(sum((float(f.get(f'{f.get('side')}_price_dollars') or 0) * float(f.get('count_fp') or 0) for f in manual_fills)), 2), 'settled_recent': _recent_settled(account)}

def _recent_settled(account, days=7):
    from datetime import timedelta
    out = []
    try:
        for x in account.settlements(200):
            try:
                d = datetime.fromisoformat(str(x.get('settled_time')).replace('Z', '+00:00')).astimezone().date()
            except ValueError:
                continue
            if d >= date.today() - timedelta(days=days):
                cost = float(x.get('yes_total_cost_dollars') or 0) + float(x.get('no_total_cost_dollars') or 0)
                out.append(float(x.get('revenue') or 0) / 100 > cost + 1e-09)
    except Exception:
        pass
    return out

def adaptive_bet_pct(c, ctx, edge_pts=None):
    """2026-10-31 owner: per-bet % adapts to recent results and edge instead of staying fixed."""
    m = c.get('max_bet_pct_bankroll') or {}
    base = float(m.get('value', 0.05))
    a = m.get('adaptive') or {}
    if not a.get('enabled'):
        return (base, {'mode': 'static', 'pct': base})
    lo, hi = (float(a.get('min_pct', 0.03)), float(a.get('max_pct', 0.08)))
    res = list((ctx or {}).get('settled_recent') or [])
    f = 1.0
    why = {}
    if len(res) >= int(a.get('min_results', 5)):
        wr = sum(res) / len(res)
        f *= 0.7 + 0.6 * wr
        why['win_rate'] = round(wr, 3)
        why['n'] = len(res)
    if edge_pts is not None:
        f *= max(0.8, min(1.25, 1 + (float(edge_pts) - 10) / 40))
        why['edge_pts'] = round(float(edge_pts), 1)
    pct = round(max(lo, min(hi, base * f)), 4)
    return (pct, dict(why, mode='adaptive', base=base, pct=pct))

def _day_start(bankroll):
    d = date.today().isoformat()
    try:
        s = json.loads(DAY.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        s = {}
    if s.get('date') != d:
        s = {'date': d, 'bankroll': round(bankroll, 2), 'at': datetime.now().astimezone().isoformat(timespec='seconds')}
        try:
            DAY.parent.mkdir(parents=True, exist_ok=True)
            DAY.write_text(json.dumps(s), encoding='utf-8')
        except OSError:
            pass
    return float(s['bankroll'])
WX_ROOT = ROOT / 'weather'
WX_SENT = WX_ROOT / 'packets' / 'sent'
_WX_PREFIX = ('KXHIGH', 'KXLOW')
_EXTRAP_RE = re.compile('\\b(ahead|behind|on (?:nws |the )?track|running (?:hot|warm|cold|cool)|pace|trend(?:ing)?)\\b', re.I)

def risk_limits__now(ctx):
    v = (ctx or {}).get('now')
    if v:
        return datetime.fromisoformat(str(v).replace('Z', '+00:00')).astimezone()
    return datetime.now().astimezone()

def _wx_stations():
    try:
        st = json.loads((WX_ROOT / 'data' / 'stations.json').read_text(encoding='utf-8')).get('stations') or {}
    except (OSError, ValueError):
        st = {}
    m = {}
    for code, S in st.items():
        for k, kind in (('series_high', 'high'), ('series_low', 'low')):
            for ser in S.get(k) or []:
                m[ser] = (code, kind, S.get('tz'))
    return m

def is_weather(tk, prefixes=_WX_PREFIX):
    return any((str(tk).startswith(p) for p in prefixes))

def wx_city(tk, smap=None):
    ser = str(tk).split('-')[0]
    smap = smap if smap is not None else _wx_stations()
    if ser in smap:
        return smap[ser][0]
    for p in ('KXHIGHT', 'KXLOWT', 'KXHIGH', 'KXLOW'):
        if ser.startswith(p):
            return ser[len(p):]
    return ser

def wx_event_date(tk):
    try:
        return datetime.strptime(str(tk).split('-')[1], '%y%b%d').date()
    except (IndexError, ValueError):
        return None

def _prob(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v / 100 if v > 1 else v

def packet_p(tk, side, at, max_age_h=12, field='sim_p'):
    """Latest weather packet (weather\\packets\\sent) made at/before `at` that prices `tk`. Returns (p_for_side, packet_id, made_at) or None."""
    smap = _wx_stations()
    ser = str(tk).split('-')[0]
    code, kind, _ = smap.get(ser, (wx_city(tk, smap), 'high' if ser.startswith('KXHIGH') else 'low', None))
    best = None
    if not WX_SENT.exists():
        return None
    for f in WX_SENT.glob(f'line_bookie - weather_{code}_{kind}_*.json'):
        try:
            pk = json.loads(f.read_text(encoding='utf-8'))
            made = datetime.fromisoformat(pk.get('made_at')).astimezone()
        except (OSError, ValueError, TypeError):
            continue
        if made > at or at - made > timedelta(hours=max_age_h):
            continue
        ln = next((l for l in pk.get('lines') or [] if l.get('ticker') == tk), None)
        if not ln or ln.get(field) is None:
            continue
        if best is None or made > best[2]:
            py = float(ln[field])
            best = (py if side == 'yes' else 1 - py, pk.get('id'), made)
    return best

def _parse_ts(v):
    try:
        return datetime.fromisoformat(str(v).replace('Z', '+00:00').replace(' ', 'T', 1)).astimezone()
    except (TypeError, ValueError):
        return None

def check_weather(r, p, legs, sides, wc, ctx, info):
    """Request-only weather rules (no account needed). Raises RiskReject."""
    pre = tuple(wc.get('series_prefixes') or _WX_PREFIX)
    wl = [(l['ticker'], s) for l, s in zip(legs, sides) if is_weather(l['ticker'], pre)]
    if not wl:
        return
    now = risk_limits__now(ctx)
    info['weather'] = wi = {'rules': 'weather_orders'}
    if len(legs) > 1 and wc.get('no_weather_combos', True):
        raise RiskReject("weather_orders: weather legs can't go in combos (p_model must be the sim's bracket probability)")
    tk, side = wl[0]
    mpc = float(wc.get('min_price_c', 5))
    if p < mpc and int(wc.get('lottery_per_day', 0)) <= 0:
        raise RiskReject(f'weather_min_price: {p}c is under {mpc:g}c and weather lottery tickets are off (lottery_per_day 0)')
    pm = _prob(r.get('p_model'))
    if wc.get('require_p_model', True):
        if pm is None:
            if any((r.get(k) is not None for k in ('edge_c', 'edge_pts', 'edge'))):
                raise RiskReject("weather_p_model: self-reported edge_c/edge_pts without p_model is refused; send p_model from the packet's sim_p for this bracket")
            raise RiskReject("weather_p_model: weather orders need p_model (the packet's sim_p for this bracket, side-adjusted)")
        src = packet_p(tk, side, now, float(wc.get('packet_max_age_h', 12)), wc.get('p_source_field', 'sim_p'))
        if src is None and wc.get('require_packet_match', True):
            raise RiskReject(f"weather_p_model: no weather packet in the last {wc.get('packet_max_age_h', 12)}h prices {tk}; can't verify p_model")
        if src is not None:
            lo, hi = wc.get('prob_clip') or [0.02, 0.98]
            ps = min(max(src[0], lo), hi)
            adj = round((min(max(pm, lo), hi) - ps) * 100, 2)
            wi.update(p_sim=round(ps, 4), packet=src[1], packet_made_at=src[2].isoformat(timespec='seconds'), chair_adjust_pp=adj)
            tol = float(wc.get('adjust_tolerance_pp', 0.5))
            mx = float(wc.get('max_adjust_pp', 10))
            if abs(adj) > mx + 1e-09:
                raise RiskReject(f"weather_p_model: p_model {pm:.3f} is {adj:+.1f}pp from the sim's {ps:.3f} ({src[1]}); max chair adjustment is +-{mx:g}pp")
            if abs(adj) > tol and wc.get('adjust_requires_reason', True) and (len(str(r.get('p_adjust_reason') or '').strip()) < 15):
                raise RiskReject(f"weather_p_model: p_model moved {adj:+.1f}pp off the sim's {ps:.3f}; add p_adjust_reason (what evidence moves it)")
            wi['p_adjust_reason'] = r.get('p_adjust_reason')
    lo_ = r.get('live_obs') or next((s for s in r.get('sources') or [] if isinstance(s, dict) and s.get('live')), None)
    need_live = wc.get('live_obs_required', 'always')
    if need_live == 'always' or (need_live == 'low_price' and p < float(wc.get('low_price_c', 15))):
        val = None if not isinstance(lo_, dict) else lo_.get('value_f', lo_.get('value'))
        ts = None if not isinstance(lo_, dict) else _parse_ts(lo_.get('at') or lo_.get('obs_time'))
        if val is None or ts is None:
            raise RiskReject('weather_live_obs: need live_obs {station, value_f, at} with the fetched obs reading and its timestamp (a named source is not enough)')
        age = (now - ts).total_seconds() / 60
        if age > float(wc.get('live_obs_max_age_min', 90)) or age < -10:
            raise RiskReject(f'weather_live_obs: live obs at {ts.isoformat(timespec='minutes')} is {age:.0f} min old (max {wc.get('live_obs_max_age_min', 90)})')
        wi['live_obs'] = {'value_f': val, 'at': ts.isoformat(timespec='minutes'), 'station': lo_.get('station')}
    g = wc.get('obs_extrapolation_gate') or {}
    if g.get('enabled', True):
        tz = (_wx_stations().get(str(tk).split('-')[0]) or (None, None, None))[2]
        loc = now.astimezone(ZoneInfo(tz)) if tz else now
        ev_d = wx_event_date(tk)
        early = (ev_d is None or loc.date() <= ev_d) and loc.hour < int(g.get('before_local_hour', 14))
        uses = bool(r.get('obs_extrapolation')) or bool(_EXTRAP_RE.search(str(r.get('reason') or '') + ' ' + str(r.get('p_adjust_reason') or '')))
        if early and uses:
            mc = r.get('model_check') or {}
            okm = str(mc.get('model', '')).upper() in [m.upper() for m in g.get('models', ['HRRR', 'NBM'])]
            if not (okm and mc.get('value_f') is not None and (mc.get('run') or mc.get('at')) and (mc.get('agrees') is True)):
                raise RiskReject(f'weather_obs_extrapolation: {loc:%H:%M} local is before {g.get('before_local_hour', 14)}:00 and the case leans on obs pace (ahead/behind NWS); needs model_check {{model: HRRR|NBM, value_f, run, agrees: true}} from the latest run')
            wi['model_check'] = mc

def check_weather_book(tks, wc, ctx, info):
    """Account-based weather rule: max distinct weather cities per day (held + resting + today's fills)."""
    pre = tuple(wc.get('series_prefixes') or _WX_PREFIX)
    mx = wc.get('max_cities_per_day')
    if mx is None:
        return
    smap = _wx_stations()
    for t in tks:
        if not is_weather(t, pre):
            continue
        d = wx_event_date(t)
        book = [b['ticker'] for b in ctx['held'] + ctx['resting']] + list(ctx.get('fill_tickers_today') or [])
        cities = {wx_city(b, smap) for b in book if is_weather(b, pre) and wx_event_date(b) == d}
        c = wx_city(t, smap)
        if c not in cities and len(cities) >= int(mx):
            raise RiskReject(f'weather_max_cities: already in {len(cities)} weather cities for {d} ({', '.join(sorted(cities))}); max {mx}')

def _nba_night(v):
    if v in (True, 'true'):
        return True
    if v in (False, 'false'):
        return False
    t = date.today()
    md = (t.month, t.day)
    return md >= (10, 20) or md <= (6, 20)

def greenlit(r):
    """The owner explicitly greenlit this exact bet: {"greenlit": {"by": "The owner", "ref": "<his message id>", "quote": "<his words>"}}."""
    g = r.get('greenlit')
    if not g:
        return None
    if not isinstance(g, dict) or str(g.get('by', '')).strip().lower() not in ('owner', 'the owner') or (not (g.get('ref') or g.get('quote'))):
        raise RiskReject("greenlit: needs {by: 'The owner', ref: <his message id>, quote: <his words>}; relayed or unsourced OKs don't count")
    return {'by': 'The owner', 'ref': g.get('ref'), 'quote': str(g.get('quote') or '')[:200]}

def _always_bet_ok(r, p, n, tks, e, c):
    """2026-10-31 the owner 'there is always a bet': an order flagged always_bet (from always_bet.py) may skip ONLY the
    min_edge bar when it is a single player-stat prop at the floor stake (smallest count reaching stake_limits.min_stake).
    Every other rule (caps, cash, daily cap, no_self_hedge, injury gate, duplicates) still applies."""
    pass
    if not sports_probability(tks, r.get('p_model')) or not r.get('always_bet') or len(tks) != 1 or (e is None):
        return None
    pass
    if bet_type(tks) != 'prop' or tks[0].upper().startswith(('KXHIGH', 'KXLOW')):
        return None
    mn = float((c.get('stake_limits') or {}).get('min_stake', 0.5))
    if n > 1 and (n - 1) * p / 100.0 >= mn - 1e-09:
        return None
    return {'edge_pts': e, 'count': n, 'floor_usd': mn}

import threading as _risk_threading
_RISK_TLS = _risk_threading.local()      # .dry=True while handle() validates a dry run


def check(r, p, n, legs, ctx=None):
    info = {'config': str(risk_limits_CFG)}
    try:
        return _check(r, p, n, legs, ctx, info)
    except RiskReject as ex:
        ex.info = info
        raise

def _check(r, p, n, legs, ctx, info):
    c = risk_limits_load()
    if not c or not (c.get('master_enabled') or {}).get('value', True):
        info['skipped'] = 'risk limits off or config missing'
        return info
    cost = round(p * n / 100, 2)
    tks = [l['ticker'] for l in legs]
    sides = [str(l.get('side') or r.get('side') or 'yes').lower() for l in legs]
    wc = c.get('weather_orders') or {}
    wx_on = risk_limits__on(c, 'weather_orders')
    if wx_on:
        check_weather(r, p, legs, sides, wc, ctx, info)
        if any((is_weather(t, tuple(wc.get('series_prefixes') or _WX_PREFIX)) for t in tks)) and r.get('p_model') is not None:
            lo, hi = wc.get('prob_clip') or [0.02, 0.98]
            r = dict(r, p_model=min(max(_prob(r['p_model']), lo), hi))
    pass
    raw_model = r.get('p_model', r.get('sim_p'))
    if tks and all((sports_ticker(t) for t in tks)) and (not sports_probability(tks, raw_model)):
        raise RiskReject('model_probability: supported sports requires explicit finite p_model/sim_p in [0,1]; edge-only or malformed input is not evidence')
    e, q = edge_pts(r, p)
    info.update(edge_pts=e, p_model=q, stake=cost, sources=r.get('sources'))
    nba = all((t.startswith('KXNBA') for t in tks))
    pass
    sports = sports_probability(tks, r.get('p_model', r.get('sim_p')))
    if sports:
        info['sports_edge_policy'] = {'edge_pts': e, 'threshold_enforced': False, 'note': 'sports edge informs ranking/stake, not rejection; other guards unchanged'}
    mp = c.get('min_price') or {}
    lottery = risk_limits__on(c, 'min_price') and p < float(mp.get('min_price_cents', 5))
    me = c.get('min_edge') or {}
    gl = greenlit(r)
    if gl:
        info['greenlit'] = gl
    if risk_limits__on(c, 'min_edge') and (not sports):
        low = lottery or p < float(me.get('price_floor_cents', 15))
        fail = None
        if (me.get('adaptive') or {}).get('enabled'):
            pass
            try:
                why = compute(r, p, tks, e, bool(r.get('combo')) or len(tks) > 1)
            except Exception as ex:
                why = {'mode': 'static_fallback', 'error': type(ex).__name__, 'need_pts': float(me.get('low_price_edge_pts', 10) if low else me.get('min_edge_after_fees_pts', 8))}
        else:
            why = {'mode': 'static', 'need_pts': float(me.get('low_price_edge_pts', 10) if low else me.get('min_edge_after_fees_pts', 8))}
        need = float(why['need_pts'])
        info['min_edge'] = why
        if e is None:
            fail = "min_edge: request has no p_model / edge_pts; can't prove an edge after fees"
        elif e < need:
            fail = f'min_edge: edge {e:.1f} pts after fees < {need:g} pts' + (f' ({why['summary']})' if why.get('summary') else '')
        elif low and me.get('low_price_requires_live_source', True) and (not has_live(r.get('sources'))):
            fail = f"min_edge: {p}c is a low price and needs a live source in 'sources'"
        ab = _always_bet_ok(r, p, n, tks, e, c)
        if fail and ab and (not gl):
            info.setdefault('overrides', []).append({'rule': 'min_edge', 'would_have_refused': fail, 'by': 'always_bet', 'pick': r.get('always_bet')})
            info['always_bet'] = ab
            fail = None
        if fail:
            if not gl:
                raise RiskReject(fail)
            info.setdefault('overrides', []).append({'rule': 'min_edge', 'would_have_refused': fail, 'by': gl['by'], 'ref': gl.get('ref')})
    sl = c.get('stake_limits') or {}
    if risk_limits__on(c, 'stake_limits'):
        if cost < float(sl.get('min_stake', 0.5)) - 1e-09 or cost > float(sl.get('max_stake', 10)) + 1e-09:
            raise RiskReject(f'stake_limits: ${cost:.2f} outside ${sl.get('min_stake')}-${sl.get('max_stake')}')
    if ctx is None:
        try:
            ctx = risk_limits_context()
        except Exception as ex:
            if getattr(_RISK_TLS, 'dry', False):    # a dry run sends nothing: skip the account rules, say so
                info['skipped_account_rules'] = type(ex).__name__
                info['note'] = "dry run: account not readable (no/dummy key?); bankroll, daily, exposure rules skipped. A real send re-checks them and fails closed."
                return info
            if (c.get('fail_closed') or {}).get('value', True):
                raise RiskReject(f'account read failed ({type(ex).__name__}); fail_closed')
            info['skipped_account_rules'] = type(ex).__name__
            return info
    held_cost = sum((h['cost'] for h in ctx['held']))
    bank = ctx['cash'] + held_cost
    start = _day_start(bank) if not ctx.get('day_start') else float(ctx['day_start'])
    info.update(bankroll=round(bank, 2), day_start=start, cash=ctx['cash'], spent_today=round(ctx['spent_today'], 2))
    if risk_limits__on(c, 'daily_stop_loss_pct'):
        lim = float(c['daily_stop_loss_pct'].get('value', 0.2))
        if bank < start * (1 - lim) - 1e-09:
            raise RiskReject(f'daily_stop_loss: bankroll ${bank:.2f} is down over {lim:.0%} from day start ${start:.2f}; done for today')
    caps = []
    if risk_limits__on(c, 'max_bet_pct_bankroll'):
        try:
            _ep = edge_pts(r, p)[0]
        except Exception:
            _ep = None
        _pct, _pw = adaptive_bet_pct(c, ctx, _ep)
        info['bet_pct'] = _pw
        caps.append(('max_bet_pct_bankroll', _pct * bank))
    if risk_limits__on(c, 'kelly_sizing') and q is not None and (p < 100):
        P = p / 100
        fk = max(0.0, (q - P) / (1 - P))
        if sports and fk <= 0:
            import math as _math
            floor_cost = max(1, _math.ceil(float(sl.get('min_stake', 0.5)) * 100 / p - 1e-09)) * p / 100
            caps.append(('kelly', floor_cost))
            info['sports_floor_sizing'] = {'cost': floor_cost, 'reason': 'nonpositive Kelly; floor only, cash/exposure/daily/stop-loss unchanged'}
        else:
            caps.append(('kelly', float(c['kelly_sizing'].get('kelly_fraction', 0.25)) * fk * bank if fk > 0 else 1000000000.0 if info.get('always_bet') else 0.0))
    _floor = float(sl.get('min_stake', 0.5)) if risk_limits__on(c, 'stake_limits') and ((c.get('max_bet_pct_bankroll') or {}).get('adaptive') or {}).get('floor_at_min_stake') else None
    if _floor is not None:
        import math as _m
        _nmin = max(1, _m.ceil(_floor * 100 / p - 1e-09))
        _one = round(_nmin * (p / 100.0 + _m.ceil(fee_c(p) - 1e-09) / 100.0), 2)
        _floor = max(_floor, _one)
        info['one_contract_usd'] = _one
    if _floor is not None:
        caps = [(n_, max(v_, _floor) if n_ == 'max_bet_pct_bankroll' or (n_ == 'kelly' and v_ > 0) else v_) for n_, v_ in caps]
    if risk_limits__on(c, 'stake_limits'):
        caps.append(('max_stake', float(sl.get('max_stake', 10))))
    if caps:
        nm, cap = min(caps, key=lambda x: x[1])
        info['stake_cap'] = {'by': nm, 'usd': round(cap, 2)}
        cf = None
        if risk_limits__on(c, 'stake_limits') and cap < float(sl.get('min_stake', 0.5)) - 1e-09:
            cf = f'{nm}: max stake ${cap:.2f} is under min_stake ${sl.get('min_stake')} (edge/bankroll too small)'
        elif cost > cap + 1e-09:
            cf = f'{nm}: stake ${cost:.2f} over cap ${cap:.2f}; max count {int(cap * 100 // p)} at {p}c'
        if cf and gl and (nm != 'max_stake'):
            info.setdefault('overrides', []).append({'rule': nm, 'would_have_refused': cf, 'by': gl['by'], 'ref': gl.get('ref')})
        elif cf:
            raise RiskReject(cf)
    daily = None
    if risk_limits__on(c, 'daily_risk_cap_pct'):
        daily = float(c['daily_risk_cap_pct']['value']) * start
        if ctx['spent_today'] + cost > daily + 1e-09:
            raise RiskReject(f'daily_risk_cap: ${ctx['spent_today']:.2f} today + ${cost:.2f} > ${daily:.2f} ({c['daily_risk_cap_pct']['value']:.0%} of ${start:.2f})')
    _fee = round(n * __import__('math').ceil(fee_c(p) - 1e-09) / 100.0, 2)
    if ctx['cash'] + 1e-09 < cost + _fee:
        raise RiskReject(f'balance: ${ctx['cash']:.2f} cash < ${cost + _fee:.2f} (stake + fees)')
    if lottery:
        if int(mp.get('lottery_per_day', 0)) <= ctx['lottery_today']:
            raise RiskReject(f"min_price: {p}c is under {mp.get('min_price_cents')}c and today's lottery allowance ({mp.get('lottery_per_day')}) is used")
        lc = float(mp.get('lottery_max_pct_of_daily_cap', 0.05)) * (daily if daily is not None else start)
        if cost > lc + 1e-09:
            raise RiskReject(f"min_price: lottery stake ${cost:.2f} over ${lc:.2f} ({mp.get('lottery_max_pct_of_daily_cap'):.0%} of today's budget)")
    if wx_on:
        check_weather_book(tks, wc, ctx, info)
    open_t = {h['ticker'] for h in ctx['held']} | {o['ticker'] for o in ctx['resting']}
    if risk_limits__on(c, 'max_open_positions'):
        new = [t for t in tks if t not in open_t]
        if len(tks) > 1 and new:
            new = new[:1]
        mx = int(c['max_open_positions']['value'])
        if new and len(open_t) + len(new) > mx:
            raise RiskReject(f'max_open_positions: {len(open_t)} open + {len(new)} new > {mx}')
    book = ctx['held'] + ctx['resting']
    pre = (c.get('one_bracket_per_city') or {}).get('series_prefixes') or []
    for t, s in zip(tks, sides):
        ev = risk_limits__event(t)
        if risk_limits__on(c, 'one_bracket_per_city') and any((t.startswith(x) for x in pre)):
            o = [b for b in [x['ticker'] for x in book] + list(ctx.get('fill_tickers_today') or []) if risk_limits__event(b) == ev and b != t]
            if o:
                raise RiskReject(f'one_bracket_per_city: already have {o[0]} in {ev}')
        if risk_limits__on(c, 'no_self_hedge'):
            for b in book:
                if b['ticker'] == t and b['side'] != s:
                    raise RiskReject(f'no_self_hedge: we hold {b['side'].upper()} {t}; this bets {s.upper()}')
                if b['ticker'] != t and risk_limits__event(b['ticker']) == ev and (b['side'] != s):
                    raise RiskReject(f'no_self_hedge: {s.upper()} {t} hedges our {b['side'].upper()} {b['ticker']}')
        if risk_limits__on(c, 'no_losing_theme'):
            th = _theme(r, t, pre)
            res = [x['won'] for x in ctx['settled_today'] if _theme({}, x['ticker'] or '', pre) == th]
            k = int(c['no_losing_theme'].get('loss_streak', 2))
            if len(res) >= k and (not any(res)):
                raise RiskReject(f'no_losing_theme: {th} is 0-for-{len(res)} today; not adding')
    if risk_limits__on(c, 'nba_night_reserve_pct') and (not nba) and _nba_night(c['nba_night_reserve_pct'].get('nba_night', 'auto')):
        pct, why = nba_hold_pct(float(c['nba_night_reserve_pct']['value']), ctx)
        nba_in = sum((b.get('cost', 0) or 0 for b in ctx['held'] + ctx['resting'] if str(b.get('ticker', '')).startswith('KXNBA')))
        res = max(0.0, pct * bank - nba_in)
        info['nba_hold'] = dict(why, pct=round(pct, 3), usd=round(res, 2), nba_already_in=round(nba_in, 2))
        if res > 0 and ctx['cash'] - cost < res - 1e-09:
            raise RiskReject(f'nba_night_reserve: cash ${ctx['cash']:.2f} - ${cost:.2f} would go under the ${res:.2f} NBA hold ({pct:.0%}: {why.get('summary')})')
    return info
LEDGER_CAD = Path(os.environ.get('LB_CADENCE_LEDGER') or ROOT / 'logs' / 'cadence_ledger.jsonl')
_SLATE_CACHE = {'at': None, 'day': None, 'tips': None}

def _tunables():
    try:
        t = json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig'))
        return {k: v.get('value') if isinstance(v, dict) and 'value' in v else v for k, v in t.items()}
    except (OSError, ValueError):
        return {}

def _nba_tips(now):
    """{game key: tip datetime} for today's NBA slate (ET). Cached 10 min. Never raises."""
    day = now.date().isoformat()
    if _SLATE_CACHE['day'] == day and _SLATE_CACHE['at'] and ((now - _SLATE_CACHE['at']).total_seconds() < 600):
        return _SLATE_CACHE['tips']
    try:
        pass
        tips = {g['key']: g['tip'] for g in _nba(day) if g.get('tip')}
    except Exception:
        tips = _SLATE_CACHE['tips'] if _SLATE_CACHE['day'] == day else None
    _SLATE_CACHE.update(at=now, day=day, tips=tips)
    return tips

def _nba_packets_sent(keys):
    out = set()
    try:
        with open(LEDGER_CAD, encoding='utf-8') as f:
            for x in f:
                if '"packet"' in x and 'nba:' in x:
                    try:
                        d = json.loads(x)
                    except ValueError:
                        continue
                    if d.get('step') == 'packet' and d.get('status') == 'sent' and (d.get('key') in keys):
                        out.add(d['key'])
    except OSError:
        pass
    return out

def nba_hold_pct(flat_pct, ctx=None):
    """Share of bankroll held back from non-NBA bets on an NBA night.
    dynamic: per_game x games not yet tipped + per_packet x those games that already have a sim packet,
    clamped to [min, max]; 0 once every game has tipped (the hold releases game by game as tips pass).
    ctx may carry "nba_slate" ({key: tip}) and "nba_packets" (set of keys) for tests. Falls back to the flat pct
    if the slate can't be read."""
    T = _tunables()
    mode = str(T.get('nba_hold_mode') or 'dynamic').lower()
    if mode == 'flat':
        return (flat_pct, {'mode': 'flat', 'summary': 'flat'})
    now = risk_limits__now(ctx)
    tips = (ctx or {}).get('nba_slate')
    if tips is None:
        tips = _nba_tips(now)
    if tips is None:
        return (flat_pct, {'mode': 'flat_fallback', 'summary': 'slate unreadable, flat'})
    pending = [k for k, t in tips.items() if t > now]
    if not pending:
        return (0.0, {'mode': 'dynamic', 'games': len(tips), 'pending': 0, 'summary': 'all NBA games tipped, hold released'})
    pk = (ctx or {}).get('nba_packets')
    pk = set(pk) if pk is not None else _nba_packets_sent(set(pending))
    q = len([k for k in pending if k in pk])
    g, pp = (float(T.get('nba_hold_per_game_pct', 0.06)), float(T.get('nba_hold_per_packet_pct', 0.03)))
    lo, hi = (float(T.get('nba_hold_min_pct', 0.1)), float(T.get('nba_hold_max_pct', 0.45)))
    pct = min(hi, max(lo, g * len(pending) + pp * q))
    return (pct, {'mode': 'dynamic', 'games': len(tips), 'pending': len(pending), 'with_packet': q, 'summary': f'{len(pending)} of {len(tips)} NBA games still to tip, {q} with packets'})

def _bet_reasons_path():
    """Live path for decision log. Honors LB_BET_REASONS at call time so tests can isolate."""
    return Path(os.environ.get('LB_BET_REASONS') or ROOT / 'logs' / 'kalshi' / 'bet_reasons.jsonl')

def log_decision(rc):
    """One line per order decision. Never raises."""
    try:
        g = rc.get('received') or {}
        legs = g.get('legs') or []
        line = {'at': rc.get('at'), 'id': rc.get('id'), 'ticker': [l.get('ticker') for l in legs] if len(legs) > 1 else legs[0].get('ticker') if legs else g.get('ticker'), 'side': g.get('side') or (legs[0].get('side') if legs else None), 'price_c': g.get('limit_price_cents'), 'count': g.get('count'), 'stake': rc.get('stake_usd'), 'edge_pts': (rc.get('risk') or {}).get('edge_pts'), 'sources': g.get('sources'), 'sports_edge_policy': (rc.get('risk') or {}).get('sports_edge_policy'), 'sports_floor_sizing': (rc.get('risk') or {}).get('sports_floor_sizing'), 'min_edge': (rc.get('risk') or {}).get('min_edge'), 'greenlit': (rc.get('risk') or {}).get('greenlit'), 'overrides': (rc.get('risk') or {}).get('overrides'), 'p_model': g.get('p_model'), 'weather': (rc.get('risk') or {}).get('weather'), 'p_adjust_reason': g.get('p_adjust_reason'), 'live_obs': g.get('live_obs'), 'model_check': g.get('model_check'), 'reason': g.get('reason') or g.get('why'), 'decision': 'accepted' if rc.get('status') in ('filled', 'resting', 'accepted', 'validated') else 'rejected', 'status': rc.get('status'), 'reject_reason': rc.get('reason'), 'risk_rule': rc.get('risk_rule'), 'dry_run': rc.get('dry_run')}
        _br = _bet_reasons_path()
        _br.parent.mkdir(parents=True, exist_ok=True)
        with open(_br, 'a', encoding='utf-8') as f:
            f.write(json.dumps(line, default=str) + '\n')
    except Exception:
        pass

def refusals_today():
    """(count, {rule: n}) of today's live risk refusals, for the night wrap-up."""
    n, by = (0, {})
    try:
        with open(_bet_reasons_path(), encoding='utf-8') as f:
            for x in f:
                try:
                    d = json.loads(x)
                except ValueError:
                    continue
                if d.get('risk_rule') and (not d.get('dry_run')) and _today(d.get('at') or ''):
                    n += 1
                    by[d['risk_rule']] = by.get(d['risk_rule'], 0) + 1
    except OSError:
        pass
    return (n, by)

# =============================================================================
# SECTION always_bet  (from always_bet.py)
# =============================================================================
"""always_bet.py - 2026-10-31 owner: "there is always a bet". If sports target selection needs a floor candidate,
take the best player stat-line prop (highest edge minus its own adaptive bar, positive edge preferred) at the floor
stake (smallest count with cost >= stake_limits.min_stake). The order carries always_bet:{...} so risk_limits lets it
through sports edge policy (weather/unknown remain gated) (every other rule still applies). Low confidence scales to the floor; it never skips the game.
Late packets: still pick if the prop market is active.

python always_bet.py pick <packet.json> [--held T1,T2]   -> prints the order request (writes nothing)
"""
import json, math, sys, glob, os
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(ROOT))

def _taken_today():
    day = datetime.now().strftime('%Y%m%d')
    out = set()
    for f in glob.glob(str(ROOT / 'comms' / 'done' / 'orders' / f'{day}_*.json')):
        try:
            for l in json.load(open(f, encoding='utf-8')).get('legs') or []:
                out.add(str(l.get('ticker')))
        except Exception:
            pass
    return out

def _blocked_names(pk):
    names = set()
    for x in pk.get('injury_prone') or []:
        if isinstance(x, dict) and (x.get('blocked') or x.get('block')):
            names.add(str(x.get('name') or x.get('player') or '').lower())
    tags = (pk.get('bb_hard_filter') or {}).get('bet_tags') or {}
    for side in tags.values():
        for x in side or []:
            if isinstance(x, dict) and str(x.get('tag')).lower() == 'skip':
                names.add(str(x.get('name') or x.get('player') or '').lower())
    return {n for n in names if n}

def candidates(pk, held=()):
    cfg = risk_limits_load()
    mn = float((cfg.get('stake_limits') or {}).get('min_stake', 0.5))
    mp = float((cfg.get('min_price') or {}).get('min_price_cents', 5))
    taken = set(held) | _taken_today()
    blocked = _blocked_names(pk)
    taken_ev = {risk_limits__event(t) for t in taken}
    out = []
    sport = str(pk.get('game_key') or '').split(':')[0]
    if sport not in ('nba', 'soccer'):
        return []
    for ln in pk.get('lines') or []:
        tk = ln.get('ticker')
        q = ln.get('sim_p')
        if not tk or not isinstance(q, (int, float)) or (not math.isfinite(q)) or (not 0 <= q <= 1) or (sport == 'nba' and bet_type([tk]) != 'prop') or (tk in taken) or (risk_limits__event(tk) in taken_ev):
            continue
        if ln.get('injury_status') in ('Out', 'OUT', 'out') or any((b and b in str(ln.get('label', '')).lower() for b in blocked)):
            continue
        if str(ln.get('status') or 'unknown') not in ('active', 'open'):
            continue
        for side, p, qq in (('yes', ln.get('kalshi_ask'), q), ('no', 100 - ln['kalshi_bid'] if ln.get('kalshi_bid') is not None else None, 1 - q)):
            if not isinstance(p, (int, float)) or not math.isfinite(p) or int(p) != p or (not mp <= p <= 100 - mp):
                continue
            p = int(p)
            r = {'p_model': round(qq, 4), 'line_move_c': ln.get('move_c'), 'sport': sport}
            e, _ = edge_pts(r, p)
            need = compute(r, p, [tk], e)['need_pts']
            n = max(1, math.ceil(mn * 100 / p - 1e-09))
            out.append({'ticker': tk, 'label': ln.get('label'), 'side': side, 'price_c': p, 'p_model': round(qq, 4), 'edge_pts': e, 'need_pts': need, 'margin_pts': round(e - need, 2), 'count': n, 'cost_usd': round(n * p / 100, 2)})
    out.sort(key=lambda c: (c['edge_pts'] > 0, c['margin_pts']), reverse=True)
    return out

def pick(pk, held=(), game=None):
    c = candidates(pk, held)
    if not c:
        return {'type': 'coverage_block', 'game_key': pk.get('game_key'), 'reason': 'no eligible priced open sports market after injury, duplicate, probability and price checks', 'requires_manual_review': True}
    b = c[0]
    gid = game or pk.get('game_key') or pk.get('id') or 'game'
    return {'id': f'alwaysbet_{datetime.now():%Y%m%d_%H%M%S}_{str(gid)[:24]}', 'type': 'order', 'legs': [{'ticker': b['ticker'], 'side': b['side']}], 'limit_price_cents': b['price_c'], 'count': b['count'], 'p_model': b['p_model'], 'always_bet': {'reason': 'sports coverage floor pick; edge may be below bar or negative; risk checks required', 'label': b['label'], 'edge_pts': b['edge_pts'], 'need_pts': b['need_pts'], 'sport': str(pk.get('game_key') or '').split(':')[0], 'forced_low_edge': b['edge_pts'] < b['need_pts']}, 'sources': [f'packet {pk.get('id')} sim_p'], '_top5': c[:5]}

def always_bet_cli():
    a = sys.argv[1:]
    if len(a) >= 2 and a[0] == 'pick':
        held = a[a.index('--held') + 1].split(',') if '--held' in a else ()
        print(json.dumps(pick(json.load(open(a[1], encoding='utf-8')), held), indent=1, default=str))
    else:
        print(__doc__)

# =============================================================================
# SECTION sports_boundary  (from sports_boundary.py)
# =============================================================================
"""Downstream ticker-bound execution review boundary (not proposal construction). No execution or implicit network."""
import math
from datetime import datetime, timedelta

def recoverable(game, step, state, at, deadline, current):
    return step == 'packet' and game.get('lane') in ('nba', 'soccer') and (state.get('status') != 'sent') and (current >= at) and (current > deadline) and (current < game['tip'] - timedelta(seconds=30)) and (state.get('status') != 'skipped' or str(state.get('why', '')).startswith('missed window'))

def decision(packet, proposed='PASS', *, risk_check=None, validate=None, joint=None, quote=None, current=None, regular_range=(2, 10), live=None):
    """Callbacks must use existing risk/collection/joint interfaces; quote is read-only cached data.
    No quote creation/RFQ/order is performed. Missing evidence is a block, not an approved bet.
    """
    audit = review(packet, regular_range=regular_range)
    if audit['status'] == 'not_sports':
        return {'decision': proposed, 'status': 'weather_unchanged'}
    result = {'decision': 'COVERAGE_REVIEW', 'status': 'blocked', 'game_key': packet.get('game_key'), 'attempts': [], 'recommendation': None, 'order_authorized': False}
    in_game = False
    if current is not None:
        try:
            tip = datetime.fromisoformat(str(packet['tip']).replace('Z', '+00:00'))
        except (KeyError, ValueError, TypeError):
            result['attempts'].append({'block': 'missing_tip'})
            return result
        # 2026-11-12 the owner ("unlock live betting"): a game in progress is NOT a block. In-game candidates are
        # re-priced on the live score/player line (live_check) and the live Kalshi ask; only a closed/settled
        # market, a final game, or a dead/already-hit leg blocks (live_reprice raises).
        in_game = current >= tip
    if in_game:
        result['in_game'] = True
        if live is None:
            # boundary stays network-free: the caller supplies the live re-pricer (gateway / existing_adapters pass live_reprice)
            result['attempts'].append({'block': 'in_game_live_reprice_required'})
            return result
    singles = audit['singles']
    singles.sort(key=lambda x: (x['edge_pts'] > 0, x['preference'], x['p_model'] if x['side'] == 'yes' else 0, x['edge_pts']), reverse=True)

    def examine(c):
        if risk_check is None:
            return 'risk_account_window_review_required'
        try:
            risk_check(c)
        except Exception as ex:
            return str(ex) or type(ex).__name__
        return None
    for c in singles:
        if in_game:
            try:
                c = live(c)
            except Exception as ex:
                result['attempts'].append({'candidate': c, 'block': 'live_reprice: ' + (str(ex) or type(ex).__name__)})
                continue
        why = examine(c)
        result['attempts'].append({'candidate': c, 'block': why})
        if why is None and result['recommendation'] is None:
            result.update(status='risk_reviewed_candidate', recommendation=c)
    for plan in audit['combo_reviews']:
        legs = plan['legs']
        try:
            if not all((validate, joint, quote)):
                raise ValueError('combo_validation_joint_or_cached_quote_unavailable')
            validate(legs)
            jp = joint(legs)
            if isinstance(jp, dict):
                if jp.get('unsupported'):
                    raise ValueError('unsupported_joint_legs')
                jp = jp.get('joint_p')
            if not isinstance(jp, (int, float)) or not math.isfinite(jp) or (not 0 < jp < 1):
                raise ValueError('unpriced_joint')
            if in_game:
                jp = live({'legs': legs, 'combo': True, 'p_model': jp})['p_model']
            q = quote(legs)
            if not isinstance(q, dict) or not q.get('fresh') or q.get('status') not in ('active', 'open'):
                raise ValueError('stale_or_closed_quote')
            p = q.get('price_c')
            if not isinstance(p, int) or not 1 <= p <= 99:
                raise ValueError('unpriced_quote')
            n = max(1, math.ceil(0.5 * 100 / p - 1e-09))
            edge = jp * 100 - p - 7 * (p / 100) * (1 - p / 100)
            c = {'legs': legs, 'p_model': jp, 'price_c': p, 'count': n, 'cost_usd': round(n * p / 100, 2), 'edge_pts': edge, 'forced_low_edge': edge <= 0, 'combo': True}
            why = examine(c)
            result['attempts'].append({'candidate': c, 'block': why})
            if why is None and result['recommendation'] is None:
                result.update(status='risk_reviewed_candidate', recommendation=c)
        except Exception as ex:
            result['attempts'].append({'legs': legs, 'block': str(ex) or type(ex).__name__})
    if not singles:
        result['attempts'].extend(audit.get('hard_blocks') or [{'block': 'no_open_priced_market'}])
    if result['recommendation'] is None and singles:
        result['risk_blocked_recommendation'] = singles[0]
    return result

def existing_adapters(intake, combo_price, cached_quote, context):
    """Uses production validation and correlation pricing. Quote provider must only read cached quotes.
    Context is a caller-supplied account snapshot; never reads a live account here.
    All execution gates remain outside this recommendation-only boundary.
    """
    pass
    if context is None:
        raise ValueError('explicit account snapshot required; live account reads forbidden')

    def risk(c):
        legs = c.get('legs') or [{'ticker': c['ticker'], 'side': c['side']}]
        req = {'p_model': c['p_model'], 'combo': bool(c.get('combo')), 'sources': ['sports coverage packet']}
        check(req, c['price_c'], c['count'], legs, ctx=context)

    def validate(legs):
        intake._combo_size_check(legs)
        return intake.validate_combo(legs)
    return dict(risk_check=risk, validate=validate, joint=combo_price.joint_p, quote=cached_quote, live=live_reprice)

# =============================================================================
# SECTION bookie_odds  (from bookie_odds.py)
# =============================================================================
from datetime import datetime
'bookie_odds.py - Kalshi odds next to EVERY line of a sports game packet (2026-10-26).\n\nThe bookie does not pick bets. It attaches, for one game:\n  game_winner  [{side: home|away|draw, ticker, event_ticker, yes_bid, yes_ask}]\n  spread       [{team: home|away, over: 7.5, ticker, ...}]\n  total        [{over: 224.5, ...}]          team_total [{team, over, ...}]\n  extra        other game-level markets (BTTS, 1H, 1Q, ...) as {series: [{label, ticker, ...}]}\n  players      {player name: {stat: [{line: 10, ticker, ...}] | None}}   for every player in the box\nPrices are cents (int) or None. Anything not on Kalshi is None. Read-only.\n\n    import bookie_odds as BO\n    BO.game_lines("nba", home_name, away_name, date_iso, box_players=[names])\n'
import re
import sys
import unicodedata
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from kalshi_client import client, markets as M, combos
GAME_SERIES = {'nba': ['KXNBAGAME'], 'epl': ['KXEPLGAME'], 'la_liga': ['KXLALIGAGAME'], 'serie_a': ['KXSERIEAGAME'], 'bundesliga': ['KXBUNDESLIGAGAME'], 'ligue_1': ['KXLIGUE1GAME'], 'mls': ['KXMLSGAME'], 'europe': ['KXUCLGAME', 'KXUELGAME'], 'efl_cup': ['KXEFLCUPGAME'], 'fa_cup': ['KXFACUPGAME'], 'dfb_pokal': ['KXDFBPOKALGAME'], 'copa_del_rey': ['KXCOPADELREYGAME'], 'coppa_italia': ['KXCOPPAITALIAGAME']}
COMP_LANE = {'Carabao Cup': 'efl_cup', 'FA Cup': 'fa_cup', 'DFB-Pokal': 'dfb_pokal', 'Copa del Rey': 'copa_del_rey', 'Coppa Italia': 'coppa_italia'}

def lane_for(league, comp=None):
    """2026-10-28: packet league + comp -> GAME_SERIES key (cup ties use the cup series, not the league's)."""
    return COMP_LANE.get(str(comp or '').strip(), league)
PLAYER_STAT = {'PTS': 'pts', 'REB': 'reb', 'AST': 'ast', '3PT': 'tpm', 'STL': 'stl', 'BLK': 'blk', 'PRA': 'pra', '2D': 'dd', '3D': 'td', 'STOCK': 'stock', 'GOAL': 'g', 'SCORER': 'g', 'SOT': 'sot', 'SHOT': 'sh', 'ASSIST': 'a'}
NBA_STATS = ('pts', 'reb', 'ast', 'tpm', 'stl', 'blk', 'pra', 'dd', 'td', 'stock')
SOCCER_STATS = ('g', 'a', 'sh', 'sot')
_assoc_cache = None

def prop_stat(series):
    """KXNBAPTS / KXNBAPTSPROT -> 'pts'. Exact suffix match (2026-10-26: 'AST' in 'KXNBASTL' mapped steals to assists)."""
    body = re.sub('PROT$', '', str(series or ''))
    body = re.sub('^KX(NBA|WNBA)', '', body)
    return PLAYER_STAT.get(body)

def bookie_odds_norm(s):
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub('[^a-z0-9 ]', '', s).strip()

def _px(m):
    return {'ticker': m['ticker'], 'event_ticker': m.get('event_ticker'), 'yes_bid': M.yes_bid(m), 'yes_ask': M.yes_ask(m), 'no_bid': M.no_bid(m), 'no_ask': M.no_ask(m), 'status': m.get('status'), 'strike': m.get('floor_strike'), 'side_label': m.get('yes_sub_title'), 'last': M.last(m) if hasattr(M, 'last') else m.get('last_price_dollars', m.get('last_price'))}

def _assoc():
    """All event tickers in the sports combo collection (combo-eligible series)."""
    global _assoc_cache
    if _assoc_cache is None:
        try:
            c = combos.collection(combos.sports_collection())
            _assoc_cache = [e.get('ticker') if isinstance(e, dict) else e for e in c.get('associated_events') or c.get('associated_event_tickers') or []]
        except client.KalshiError:
            _assoc_cache = []
    return _assoc_cache
ALIASES = {'psg': 'paris saint germain', 'ol': 'lyon', 'om': 'marseille', 'man utd': 'manchester united', 'man city': 'manchester city', 'spurs': 'tottenham', 'inter': 'internazionale', 'la clippers': 'los angeles clippers', 'la lakers': 'los angeles lakers', 'los angeles l': 'los angeles lakers', 'los angeles c': 'los angeles clippers', 'nuremberg': 'nurnberg', 'cologne': 'koln', 'm gladbach': 'borussia monchengladbach', 'mgladbach': 'borussia monchengladbach', 'saint louis': 'st louis', 'los angeles g': 'la galaxy', 'los angeles f': 'lafc', 'los angeles fc': 'lafc'}

def _words(s):
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub('[^a-z0-9]+', ' ', s).split()

def _match_team(sub, name):
    a, b = (bookie_odds_norm(sub), bookie_odds_norm(name))
    if not a or not b:
        return False
    a2, b2 = (ALIASES.get(a, ' '.join(_words(sub))), ALIASES.get(b, ' '.join(_words(name))))
    if a in b or b in a or a2 in b2 or (b2 in a2):
        return True
    wa, wb = (a2.split(), b2.split())
    if wa[0] == wb[0] and wa[0] not in ('los', 'new', 'san', 'real', 'fc', 'ac', 'as', 'sc'):
        return True
    ini = lambda w: ''.join((x[0] for x in w))
    return len(a) >= 3 and (a == ini(wb) or b == ini(wa))

def bookie_odds_find_game(league, home_name, away_name, date_iso=None):
    """-> (code, game_event dict, {'home': abbr, 'away': abbr}) or (None, None, None)."""
    hits = []
    for s in GAME_SERIES.get(league, []):
        try:
            evs = client.get('/events', {'series_ticker': s, 'status': 'open', 'limit': 200, 'with_nested_markets': 'true'}).get('events', [])
        except client.KalshiError:
            continue
        for e in evs:
            ms = e.get('markets') or []
            side = {}
            for m in ms:
                sub = m.get('yes_sub_title') or ''
                suf = m['ticker'].rsplit('-', 1)[-1]
                if _match_team(sub, home_name):
                    side['home'] = suf
                elif _match_team(sub, away_name):
                    side['away'] = suf
            if 'home' in side and 'away' in side:
                hits.append((e['event_ticker'].split('-', 1)[1], e, side))
    if not hits:
        return (None, None, None)
    if date_iso:
        try:
            want = datetime.strptime(str(date_iso)[:10], '%Y-%m-%d')
        except ValueError:
            want = None

        def gap(h):
            try:
                return abs((datetime.strptime(h[0][:7], '%y%b%d') - want).days)
            except (ValueError, TypeError):
                return 99
        if want:
            hits = [h for h in hits if gap(h) <= 1]
            hits.sort(key=gap)
            if not hits:
                return (None, None, None)
    return hits[0]

def _event_markets(ev_ticker):
    try:
        d = client.get(f'/events/{ev_ticker}', {'with_nested_markets': 'true'})
    except client.KalshiError:
        return []
    return d.get('markets') or (d.get('event') or {}).get('markets') or []

def game_lines(league, home_name, away_name, date_iso=None, box_players=None):
    code, gev, ab = bookie_odds_find_game(league, home_name, away_name, date_iso)
    out = {'found': bool(code), 'event_code': code, 'kalshi_abbr': ab, 'game_winner': [], 'spread': [], 'total': [], 'team_total': [], 'extra': {}, 'players': {}, 'combo_collection': combos.SPORTS}
    stats = NBA_STATS if league == 'nba' else SOCCER_STATS
    for n in box_players or []:
        out['players'][n] = {s: None for s in stats}
    if not code:
        return out
    inv = {v: k for k, v in ab.items()}
    for m in gev.get('markets') or []:
        suf = m['ticker'].rsplit('-', 1)[-1]
        out['game_winner'].append(dict(_px(m), side=inv.get(suf, 'draw' if suf in ('TIE', 'DRAW') else suf)))
    evs = sorted({t for t in _assoc() if t and t.endswith('-' + code) and (not t.startswith(GAME_SERIES[league][0] + '-'))})
    pmap = {bookie_odds_norm(n): n for n in box_players or []}
    last = {bookie_odds_norm(n).split()[-1]: n for n in box_players or [] if bookie_odds_norm(n)}
    for et in evs:
        series = et.split('-', 1)[0]
        for m in _event_markets(et):
            cs = m.get('custom_strike') or {}
            sub = m.get('yes_sub_title') or ''
            row = dict(_px(m), line=m.get('floor_strike'))
            if any((k.endswith('_player') for k in cs)):
                nm = sub.split(':')[0].strip()
                stat = prop_stat(series)
                who = pmap.get(bookie_odds_norm(nm)) or last.get(bookie_odds_norm(nm).split()[-1] if bookie_odds_norm(nm) else '')
                if who and stat:
                    lst = out['players'][who].get(stat) or []
                    lst.append(dict(row, line=int(round((m.get('floor_strike') or 0) + 0.5)), label=sub, series=series))
                    out['players'][who][stat] = lst
                elif nm:
                    out['extra'].setdefault('unmatched_players', []).append(dict(row, label=sub, series=series))
                continue
            team = None
            suf = m['ticker'].rsplit('-', 1)[-1]
            for side, a in ab.items():
                if suf.startswith(a):
                    team = side
            if series.endswith('SPREAD') and '1H' not in series and ('1Q' not in series):
                out['spread'].append(dict(row, team=team, over=m.get('floor_strike'), label=sub))
            elif series.endswith('TEAMTOTAL'):
                out['team_total'].append(dict(row, team=team, over=m.get('floor_strike'), label=sub))
            elif series.endswith('TOTAL') and '1H' not in series and ('1Q' not in series):
                out['total'].append(dict(row, over=m.get('floor_strike'), label=sub))
            else:
                out['extra'].setdefault(series, []).append(dict(row, team=team, label=sub))
    for k in ('spread', 'total', 'team_total'):
        out[k].sort(key=lambda r: (str(r.get('team')), r.get('over') or 0))
    return out

def bookie_odds_cli():
    import json
    a = sys.argv[1:] or ['nba', 'Cleveland', 'Minnesota']
    r = game_lines(a[0], a[1], a[2], box_players=a[3:])
    print(json.dumps({k: v if k != 'extra' else {s: len(x) for s, x in v.items()} for k, v in r.items()}, indent=1)[:4000])

# =============================================================================
# SECTION combo_price  (from combo_price.py)
# =============================================================================
"""combo_price.py - joint probability of combo legs from the SAME sim runs (2026-10-26).

Legs in one game are scored together on each simulated final (basketball score_pairs, soccer score_dist),
so correlation is kept. Legs in different games are multiplied (games are independent).
Supported game-level legs: winner / tie, spread, total, team total, BTTS. NBA player props use per-run
player samples (sim player_runs, 2026-10-26); period markets stay unsupported.

    joint_p([{"ticker": ..., "side": "yes"}, ...]) -> {"joint_p", "per_game", "unsupported", "naive_p"}
"""
import glob
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, str(ROOT))
from kalshi_client import markets as M

def _sims():
    fs = glob.glob(str(ROOT / 'basketball' / 'packets' / 'games' / '*' / 'sim.json')) + glob.glob(str(ROOT / 'basketball' / 'logs' / 'shadow' / '*' / '*.json')) + glob.glob(str(ROOT / 'soccer' / 'packets' / '**' / 'sim_*.json'), recursive=True)
    return sorted(fs, key=os.path.getmtime, reverse=True)

def combo_price_load(home_name, away_name):
    """Newest sim for this game with per-run finals -> {pairs: [(h, a, w)], players, keys, src} or None.
    players (NBA only): {norm(name): [[pts, reb, ast, tpm, stl, blk] per run]} in the same run order as pairs."""
    for f in _sims():
        try:
            d = json.loads(Path(f).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        hn, an = (d.get('home_name') or d.get('home'), d.get('away_name') or d.get('away'))
        if not (_match_team(hn, home_name) and _match_team(an, away_name)):
            continue
        if d.get('runs_path') and Path(d['runs_path']).exists():
            try:
                rr = json.loads(Path(d['runs_path']).read_text(encoding='utf-8'))
                runs = rr['runs']
                pl = {}
                for i, r in enumerate(runs):
                    for side in ('home', 'away'):
                        for n_, v in r[5].get(side, {}).items():
                            pl.setdefault(bookie_odds_norm(n_), [[0, 0, 0, 0]] * len(runs))[i] = v
                return {'pairs': [(r[0], r[1], 1) for r in runs], 'players': pl, 'keys': rr['keys'], 'runs': runs, 'src': d['runs_path']}
            except (OSError, ValueError, KeyError, IndexError):
                pass
        if d.get('score_pairs'):
            pr = d.get('player_runs') or {}
            pl = {bookie_odds_norm(n): v for side in ('home', 'away') for n, v in (pr.get(side) or {}).items()}
            return {'pairs': [(h, a, 1) for h, a in d['score_pairs']], 'players': pl or None, 'keys': pr.get('keys') or ['pts', 'reb', 'ast', 'tpm', 'stl', 'blk'], 'src': f}
        sd = (d.get('sim') or {}).get('score_dist')
        if sd:
            return {'pairs': [(int(k.split('-')[0]), int(k.split('-')[1]), c) for k, c in sd.items()], 'players': None, 'keys': [], 'src': f}
    return None

def samples_for(home_name, away_name):
    """Back-compat: (list[(h, a, w)], path) or (None, None)."""
    d = combo_price_load(home_name, away_name)
    return (d['pairs'], d['src']) if d else (None, None)

def _prop(series, m, data):
    """Player prop 'Name: N+' -> fn(i) -> bool, from per-run player samples; None if not available."""
    if not data or not data.get('players'):
        return None
    stat = prop_stat(series)
    if not stat and series.endswith('GOAL') and ('FIRST' not in series):
        stat = 'g'
    sub = m.get('yes_sub_title') or ''
    nm = bookie_odds_norm(sub.split(':')[0])
    runs = data['players'].get(nm) or next((v for k, v in data['players'].items() if nm and k.split()[-1:] == nm.split()[-1:] and (k[:1] == nm[:1])), None)
    if not runs or not stat:
        return None
    fl = m.get('floor_strike')
    try:
        need = float(sub.split(':')[1].strip().rstrip('+')) if ':' in sub else float(fl) + 0.5
    except ValueError:
        need = float(fl or 0) + 0.5
    keys = data['keys']
    if stat in ('dd', 'td'):
        ix = [keys.index(k) for k in ('pts', 'reb', 'ast', 'stl', 'blk') if k in keys]
        want = 2 if stat == 'dd' else 3
        return lambda i: sum((runs[i][j] >= 10 for j in ix)) >= want
    if stat == 'stock':
        ix = [keys.index('stl'), keys.index('blk')]
        return lambda i: sum((runs[i][j] for j in ix)) >= need
    if stat == 'pra':
        ix = [keys.index('pts'), keys.index('reb'), keys.index('ast')]
        return lambda i: sum((runs[i][j] for j in ix)) >= need
    if stat not in keys:
        return None
    j = keys.index(stat)
    return lambda i: runs[i][j] >= need

def leg_pred(series, suf, m, ab, data):
    """fn(i, h, a) -> bool for YES on run i, or None if the sim can't price this leg."""
    if any((k.endswith('_player') for k in m.get('custom_strike') or {})) or (':' in (m.get('yes_sub_title') or '') and prop_stat(series)):
        f = _prop(series, m, data)
        return (lambda i, h, a: f(i)) if f else None
    g = _pred(series, suf, m, ab)
    return (lambda i, h, a: g(h, a)) if g else None

def p_yes(series, suf, m, ab, data):
    f = leg_pred(series, suf, m, ab, data)
    if f is None or not data:
        return None
    tot = sum((w for _, _, w in data['pairs']))
    return round(sum((w for i, (h, a, w) in enumerate(data['pairs']) if f(i, h, a))) / tot, 4) if tot else None

def _pred(series, suf, m, ab):
    """Return fn(h, a) -> bool for YES, or None if unsupported."""
    fl = m.get('floor_strike')
    side = next((s for s, a in ab.items() if suf.startswith(a)), None)
    if series.endswith('GAME') and '1H' not in series:
        if suf in ('TIE', 'DRAW'):
            return lambda h, a: h == a
        return (lambda h, a: h > a) if side == 'home' else (lambda h, a: a > h) if side == 'away' else None
    if fl is None:
        return (lambda h, a: h > 0 and a > 0) if series.endswith('BTTS') and '1H' not in series else None
    if '1H' in series or '1Q' in series:
        return None
    if series.endswith('TEAMTOTAL'):
        return (lambda h, a: h > fl) if side == 'home' else (lambda h, a: a > fl) if side == 'away' else None
    if series.endswith('SPREAD'):
        return (lambda h, a: h - a > fl) if side == 'home' else (lambda h, a: a - h > fl) if side == 'away' else None
    if series.endswith('TOTAL'):
        return lambda h, a: h + a > fl
    return None

def joint_p(legs):
    games, unsupported, naive = ({}, [], 1.0)
    for l in legs:
        tk = l['ticker']
        side = l.get('side', 'yes')
        m = M.market(tk)
        ask = M.yes_ask(m) if side == 'yes' else M.no_ask(m)
        naive *= (ask or 0) / 100
        series, code, suf = (tk.split('-')[0], tk.split('-')[1], tk.split('-')[-1])
        games.setdefault(code, {'legs': [], 'series': series})['legs'].append((tk, side, series, suf, m))
    out_games, jp = ({}, 1.0)
    for code, g in games.items():
        gs = next((s for s in sum(GAME_SERIES.values(), []) if g['legs'][0][2].startswith(s.replace('GAME', ''))), None)
        try:
            gm = _event_markets(f'{gs}-{code}') if gs else []
        except Exception:
            gm = []
        names = {mm['ticker'].rsplit('-', 1)[-1]: mm.get('yes_sub_title') for mm in gm}
        body = code[7:]
        abbrs = [a for a in names if a not in ('TIE', 'DRAW')]
        away = next((a for a in abbrs if body.startswith(a)), None)
        home = next((a for a in abbrs if a != away), None)
        if not (home and away):
            unsupported.append({'game': code, 'why': 'could not identify teams'})
            jp = None
            continue
        data = combo_price_load(names[home], names[away])
        if not data:
            unsupported.append({'game': code, 'why': f'no sim with per-run scores for {names[away]} at {names[home]} (re-run the sim)'})
            jp = None
            continue
        ab = {'home': home, 'away': away}
        preds = []
        for tk, side, series, suf, m in g['legs']:
            f = leg_pred(series, suf, m, ab, data)
            if f is None:
                unsupported.append({'ticker': tk, 'why': 'leg not priceable from the sim (period market, or player without per-run samples)'})
                preds = None
                break
            preds.append((f, side))
        if preds is None:
            jp = None
            continue
        smp, src = (data['pairs'], data['src'])
        tot = sum((w for _, _, w in smp))
        hit = sum((w for i, (h, a, w) in enumerate(smp) if all((f(i, h, a) == (s == 'yes') for f, s in preds))))
        p = hit / tot
        out_games[code] = {'p': round(p, 4), 'sims': tot, 'sim_file': src, 'legs': [x[0] for x in g['legs']]}
        if jp is not None:
            jp *= p
    return {'joint_p': None if jp is None else round(jp, 4), 'per_game': out_games, 'unsupported': unsupported, 'naive_p': round(naive, 4)}

# =============================================================================
# SECTION live_window  (from live_window.py)
# =============================================================================
"""Open betting window (2026-10-30).

A sport's slate is one open window: from the first tip until the last game is final. Inside the window Line Bookie
may place singles and Kalshi combos at any time, mixing live games with upcoming ones, across games.
This replaces the old lock rule (combos refused once a game tipped).

Live legs get fresh pricing:
  * Kalshi must still quote (order_intake checks market status / the combo RFQ; no quote -> skip).
  * Game state from ESPN live box scores (score, period, clock, player's current line).
  * Sim/coach per-run player projections scaled to the time left + the player's current stat -> live p.
  * Dead legs (live p < dead_p, player fouled out / ejected / not playing) and legs already hit
    (near-certain, priced near 99c, adds nothing) are refused.
  * Combo p = product over games; same-game live legs share sim runs (correlation kept).

window_open(sport="nba")  -> (bool, info)
live_check(legs)          -> {"live": [...], "joint_p": p or None, "per_game": {...}}  raises LiveReject
"""
import json
import time
import urllib.request
from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo('America/New_York')
except Exception:
    ET = timezone(timedelta(hours=-4))
LIVE_SB_URL = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={d}'  # was SB; model_scoreboard rebinds SB to a Path
SUM = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={e}'
ESPN_FIX = {'GS': 'GSW', 'NY': 'NYK', 'SA': 'SAS', 'NO': 'NOP', 'UTAH': 'UTA', 'WSH': 'WAS'}
SERIES_KEY = {'KXNBAPTS': ('pts', 'PTS'), 'KXNBAREB': ('reb', 'REB'), 'KXNBAAST': ('ast', 'AST'), 'KXNBA3PT': ('tpm', '3PT')}
DEAD_P = 0.04
_CACHE = {}

class LiveReject(Exception):
    pass

def live_window__get(url, ttl=45):
    c = _CACHE.get(url)
    if c and time.time() - c[0] < ttl:
        return c[1]
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    d = json.load(urllib.request.urlopen(req, timeout=15))
    _CACHE[url] = (time.time(), d)
    return d

def slate_day(now=None):
    """The NBA night runs past midnight: before 6am ET still counts as the previous day's slate."""
    now = now or datetime.now(ET)
    return (now - timedelta(hours=6)).date()

def live_window_games(day=None):
    day = day or slate_day()
    d = live_window__get(LIVE_SB_URL.format(d=day.strftime('%Y%m%d')))
    out = {}
    for e in d.get('events') or []:
        comp = e['competitions'][0]
        t = {c['homeAway']: ESPN_FIX.get(c['team']['abbreviation'], c['team']['abbreviation']) for c in comp['competitors']}
        sc = {c['homeAway']: int(c.get('score') or 0) for c in comp['competitors']}
        st = e['status']
        out[t['away'] + t['home']] = {'id': e['id'], 'away': t['away'], 'home': t['home'], 'score': sc, 'tip': datetime.fromisoformat(e['date'].replace('Z', '+00:00')).astimezone(ET), 'state': st['type']['state'], 'period': st.get('period') or 0, 'clock': float(st.get('clock') or 0), 'detail': st['type'].get('shortDetail')}
    return out

def window_open(sport='nba', now=None):
    """Open from the slate's first tip (pregame bets are always allowed anyway) until every game is final."""
    if sport != 'nba':
        return (True, {'why': 'no window data for this sport; default open'})
    try:
        G = live_window_games()
    except Exception as e:
        return (False, {'why': f'ESPN scoreboard unavailable ({type(e).__name__}); window closed (fail safe)'})
    if not G:
        return (False, {'why': 'no games on the slate'})
    left = [k for k, g in G.items() if g['state'] != 'post']
    return (bool(left), {'games': len(G), 'not_final': len(left), 'first_tip': min((g['tip'] for g in G.values())).isoformat(), 'why': f'{len(left)} of {len(G)} games not final' if left else 'every game is final; window closed'})

def _code_teams(code, G):
    body = code[7:]
    for k, g in G.items():
        if body == g['away'] + g['home'] or (body.startswith(g['away']) and body.endswith(g['home'])):
            return (k, g)
    return (None, None)

def rem_frac(g):
    p, clk = (g['period'], g['clock'] / 60.0)
    if g['state'] == 'pre':
        return 1.0
    if g['state'] == 'post':
        return 0.0
    if p <= 4:
        return max(0.0, (4 - p) * 12 + clk) / 48.0
    return clk / 48.0

def live_window__box(gid):
    d = live_window__get(SUM.format(e=gid), ttl=40)
    out = {}
    for tm in (d.get('boxscore') or {}).get('players') or []:
        for blk in tm.get('statistics') or []:
            lab = blk.get('labels') or blk.get('names') or []
            for a in blk.get('athletes') or []:
                nm = a['athlete']['displayName']
                st = a.get('stats') or []
                row = {'dnp': bool(a.get('didNotPlay')), 'ejected': bool(a.get('ejected'))}
                for L, v in zip(lab, st):
                    row[L] = v
                out[nm] = row
    return out

def live_window__stat(row, label):
    v = row.get(label)
    if v in (None, '', '--'):
        return 0.0
    try:
        return float(str(v).split('-')[0])
    except ValueError:
        return 0.0

def live_window__find(box, name):
    pass
    n = bookie_odds_norm(name)
    for k, v in box.items():
        if bookie_odds_norm(k) == n:
            return (k, v)
    last = n.split()[-1:]
    for k, v in box.items():
        kn = bookie_odds_norm(k)
        if kn.split()[-1:] == last and kn[:1] == n[:1]:
            return (k, v)
    return (None, None)

def live_check(legs, now=None):
    """Split legs into pregame / live. Live legs: ESPN game state + sim runs -> live p; refuse dead / already-hit legs.
    Returns joint p over all legs (pregame games via combo_price, live games via live-scaled sim runs)."""
    pass
    pass
    from kalshi_client import markets as M
    try:
        G = live_window_games()
    except Exception as e:
        raise LiveReject(f"live state unavailable ({type(e).__name__}); can't price live legs")
    by = {}
    for l in legs:
        code = l['ticker'].split('-')[1]
        by.setdefault(code, []).append(l)
    out = {'live': [], 'per_game': {}, 'joint_p': 1.0, 'locked': []}
    for code, gl in by.items():
        k, g = _code_teams(code, G)
        if g and g['state'] == 'post':
            raise LiveReject(f'{code}: game is final')
        if not g or g['state'] == 'pre':
            r = joint_p(gl)
            p = r.get('joint_p')
            out['per_game'][code] = {'state': 'pre', 'p': p}
            out['joint_p'] = None if p is None or out['joint_p'] is None else out['joint_p'] * p
            continue
        f = rem_frac(g)
        box = live_window__box(g['id'])
        s0 = gl[0]['ticker'].split('-')[0]
        gs = next((s for s in sum(GAME_SERIES.values(), []) if s0.startswith(s.replace('GAME', ''))), None)
        gm = _event_markets(f'{gs}-{code}') if gs else []
        names = {mm['ticker'].rsplit('-', 1)[-1]: mm.get('yes_sub_title') for mm in gm}
        data = combo_price_load(names.get(g['home']), names.get(g['away'])) if names.get(g['home']) and names.get(g['away']) else None
        if not data or not data.get('players'):
            raise LiveReject(f'{code}: live game but no sim per-run player samples to re-price it')
        keys = data['keys']
        preds = []
        for l in gl:
            tk = l['ticker']
            series = tk.split('-')[0]
            if str(l.get('side', 'yes')).lower() != 'yes':
                raise LiveReject(f'{tk}: live legs are YES-only')
            if series not in SERIES_KEY:
                raise LiveReject(f'{tk}: live re-pricing supports PTS/REB/AST/3PT props only')
            key, lab = SERIES_KEY[series]
            m = M.market(tk)
            sub = m.get('yes_sub_title') or ''
            nm = sub.split(':')[0].strip()
            need = float(sub.split(':')[1].strip().rstrip('+')) if ':' in sub else float(m.get('floor_strike') or 0) + 0.5
            bn, row = live_window__find(box, nm)
            if row is None:
                raise LiveReject(f'{tk}: {nm} not in the live box score (not active)')
            if row['dnp'] or row['ejected']:
                raise LiveReject(f'{tk}: {nm} is not playing (DNP / ejected)')
            cur = live_window__stat(row, lab)
            if cur >= need:
                # The owner 2026-11-12: an already-hit leg is LOCKED (p = 1), not a reject. The ticket builder drops it
                # (no value buying a decided leg); live_reprice refuses a ticket whose every leg is locked.
                preds.append(lambda i: True)
                out['locked'].append({'ticker': tk, 'player': nm, 'cur': cur, 'need': need, 'status': 'hit_locked'})
                out['live'].append({'ticker': tk, 'player': nm, 'cur': cur, 'need': need, 'live_p': 1.0, 'locked': True, 'score': g['score'], 'clock': g['detail']})
                continue
            pf = live_window__stat(row, 'PF')
            if pf >= 6:
                raise LiveReject(f'{tk}: {nm} fouled out')
            runs = data['players'].get(bookie_odds_norm(nm)) or next((v for kk, v in data['players'].items() if kk.split()[-1:] == bookie_odds_norm(nm).split()[-1:] and kk[:1] == bookie_odds_norm(nm)[:1]), None)
            if not runs or key not in keys:
                raise LiveReject(f'{tk}: no sim samples for {nm}')
            j = keys.index(key)
            # Rest-of-game from the live PLAYER line: his current stat + his sim per-minute rate x the minutes he has
            # left (sim minutes - minutes played, at least half his share of what is left, capped by game time left,
            # x0.6 in foul trouble at 5 PF). Falls back to the game-time fraction when runs carry no minutes.
            jm = keys.index('min') if 'min' in keys else None
            cur_min = live_window__stat(row, 'MIN')
            gmin = 48.0 * f

            def _share(i, runs=runs, jm=jm, cur_min=cur_min, gmin=gmin, pf=pf):
                if jm is None:
                    return f
                m = float(runs[i][jm] or 0)
                if m <= 0:
                    return 0.0
                left = min(max(m - cur_min, 0.5 * m * f), gmin)
                if pf >= 5:
                    left *= 0.6
                return left / m
            fn = lambda i, j=j, runs=runs, cur=cur, need=need, _share=_share: cur + runs[i][j] * _share(i) >= need
            pl = sum((1 for i in range(len(runs)) if fn(i))) / len(runs)
            if pl < DEAD_P:
                raise LiveReject(f'{tk}: dead leg ({nm} {cur:g}/{need:g}, {f:.0%} of game left, live p {pl:.2f})')
            preds.append(fn)
            out['live'].append({'ticker': tk, 'player': nm, 'cur': cur, 'need': need, 'min_played': cur_min, 'pf': pf, 'rem_frac': round(f, 3), 'live_p': round(pl, 3), 'score': g['score'], 'clock': g['detail']})
        n = len(data['players'][next(iter(data['players']))])
        p = sum((1 for i in range(n) if all((fn(i) for fn in preds)))) / n
        out['per_game'][code] = {'state': 'in', 'p': round(p, 4), 'rem_frac': round(f, 3), 'detail': g['detail']}
        out['joint_p'] = None if out['joint_p'] is None else out['joint_p'] * p
    if out['joint_p'] is not None:
        out['joint_p'] = round(out['joint_p'], 4)
    out['any_live'] = any((v['state'] == 'in' for v in out['per_game'].values()))
    return out

LIVE_P_HAIRCUT = 0.85

def live_reprice(c, now=None):
    """In-game re-price (2026-11-12, replaces the post-tip block). Live score + player line via live_check,
    live Kalshi ask + market status via markets.market. Raises LiveReject on a closed/settled market, a final game,
    a dead or already-hit leg, or no live price. p_model = live joint x LIVE_P_HAIRCUT (same cap order_intake uses)."""
    legs = c.get('legs') or [{'ticker': c['ticker'], 'side': c.get('side', 'yes')}]
    lc = live_check(legs, now)
    if lc.get('locked') and len(lc['locked']) >= len(legs):
        raise LiveReject('every leg already hit (locked); nothing left to price')
    jp = lc.get('joint_p')
    if not isinstance(jp, (int, float)) or not 0 < jp < 1:
        raise LiveReject('no live joint probability')
    p_live = round(jp * LIVE_P_HAIRCUT, 4)
    out = dict(c, p_model=p_live, live=lc, live_repriced=True, drop_suggested=[x['ticker'] for x in lc.get('locked') or []])
    if c.get('combo'):
        return out
    m = M.market(legs[0]['ticker'])
    st = str(m.get('status') or '').lower()
    if st not in ('active', 'open'):
        raise LiveReject(f"{legs[0]['ticker']}: market {st or 'unknown'} (a closed market is the in-game block)")
    side = str(c.get('side', 'yes')).lower()
    yb = M.yes_bid(m)
    px = M.yes_ask(m) if side == 'yes' else (100 - yb if isinstance(yb, int) else None)
    if not isinstance(px, int) or not 1 <= px <= 99:
        raise LiveReject(f"{legs[0]['ticker']}: no live executable ask")
    fee = 7 * (px / 100) * (1 - px / 100)
    n = max(1, math.ceil(0.5 * 100 / px - 1e-09))
    edge = round(p_live * 100 - px - fee, 4)
    out.update(price_c=px, count=n, cost_usd=round(n * px / 100, 2), edge_pts=edge, forced_low_edge=edge <= 0, live_ask_c=px, live_market_status=st)
    return out

# =============================================================================
# SECTION parlay_ledger  (from parlay_ledger.py)
# =============================================================================
"""parlay_ledger.py - every agent/menu bet and combo, graded after the games (2026-10-26).

logs\\parlay_ledger.jsonl  one row per filled/accepted request (append-only)
logs\\parlay_graded.jsonl  one row per graded entry: result, pnl per contract, joint_p vs outcome (Brier)
    python parlay_ledger.py --grade      grade everything that has settled
    python parlay_ledger.py --report     hit rate, Brier of joint_p, P/L
"""
import json
import sys
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(ROOT))
from kalshi_client import markets as M, client
parlay_ledger_LEDGER = ROOT / 'logs' / 'parlay_ledger.jsonl'
GRADED = Path(os.environ['LB_PARLAY_GRADED']) if os.environ.get('LB_PARLAY_GRADED') else ROOT / 'logs' / 'parlay_graded.jsonl'

def parlay_ledger__rows(p):
    return [json.loads(x) for x in p.read_text(encoding='utf-8').splitlines() if x.strip()] if p.exists() else []

def record(rc):
    parlay_ledger_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    res = rc.get('result') or {}
    row = {'id': rc['id'], 'at': rc.get('at'), 'combo': bool(rc.get('legs')), 'ticker': rc.get('ticker') or res.get('combo'), 'legs': rc.get('legs'), 'joint_p': rc.get('joint_p'), 'side': rc.get('side'), 'price_cents': round((res.get('price') or 0) * 100) or rc.get('limit_price_cents'), 'count': rc.get('count'), 'status': rc.get('status')}
    with parlay_ledger_LEDGER.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(row, default=str) + '\n')

def parlay_ledger_grade():
    done = {r['id'] for r in parlay_ledger__rows(GRADED)}
    n = 0
    for r in parlay_ledger__rows(parlay_ledger_LEDGER):
        if r['id'] in done or not r.get('ticker') or _is_test(r) or _dead(r):
            continue
        try:
            m = M.market(r['ticker'])
        except client.KalshiError:
            continue
        res = m.get('result')
        if res not in ('yes', 'no'):
            continue
        win = res == r.get('side', 'yes')
        px = (r.get('price_cents') or 0) / 100
        g = dict(r, result=res, win=win, pnl_per_contract=round(1 - px if win else -px, 4), brier=None if r.get('joint_p') is None else round((r['joint_p'] - (1 if win else 0)) ** 2, 4), graded_at=datetime.now().isoformat(timespec='seconds'))
        with GRADED.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(g, default=str) + '\n')
        n += 1
    return n
DEAD = {'cancelled', 'canceled', 'rejected', 'refused', 'refused_funding', 'error', 'expired'}

def _dead(r):
    """2026-10-28: a cancelled/rejected order never traded (0 contracts) -> never graded as a bet."""
    return str((r or {}).get('status') or '').lower() in DEAD

def _is_test(r):
    """bgtest/test ids or tag test: validation traffic, never a real record (2026-10-27)."""
    s = str((r or {}).get('id') or '').lower()
    return str((r or {}).get('tag') or '').lower() == 'test' or s.startswith('bgtest') or s.startswith(('test-', 'test_')) or (s == 'test')

def report():
    g = [x for x in parlay_ledger__rows(GRADED) if not _is_test(x) and (not _dead(x))]
    if not g:
        return {'graded': 0}
    br = [x['brier'] for x in g if x.get('brier') is not None]
    return {'graded': len(g), 'wins': sum((x['win'] for x in g)), 'combos': sum((bool(x['combo']) for x in g)), 'pnl_usd': round(sum((x['pnl_per_contract'] * (x.get('count') or 1) for x in g)), 2), 'brier_joint_p': round(sum(br) / len(br), 4) if br else None}

def parlay_ledger_cli():
    if '--grade' in sys.argv:
        print('graded', parlay_ledger_grade())
    print(json.dumps(report()))

# =============================================================================
# SECTION agent_tickets  (from agent_tickets.py)
# =============================================================================
"""agent_tickets.py - every agent ticket the bookie accepts or validates is logged for grading (2026-10-26).

logs\\agent_tickets.jsonl, one row per request: tag "shadow" (dry_run validated), "live" (placed), or "test"
(id starts with bgtest/test). autopsy.py grades these after the final.

2026-10-27 hygiene: dedupe by id at intake, tag test ids, match null game_key tickets by Kalshi slate token
(so KXNBABLK singles grade), and snapshot pre-tip yes_bid/ask for CLV. Settlement 99/1 is not a close.
"""
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
agent_tickets_LOG = Path(os.environ['LB_AGENT_TICKETS']) if os.environ.get('LB_AGENT_TICKETS') else ROOT / 'logs' / 'agent_tickets.jsonl'
_BUCKETS = ('game_winner', 'spread', 'total', 'team_total', 'extra')

def agent_tickets__event(tk):
    return tk.rsplit('-', 1)[0] if tk and tk.count('-') >= 2 else tk

def slate_token(tk):
    """KXNBAGAME-26OCT26MINCLE-CLE -> 26OCT26MINCLE. Same shape for soccer props."""
    parts = str(tk or '').split('-')
    if len(parts) >= 2 and parts[1] and any((ch.isdigit() for ch in parts[1])):
        return parts[1]
    return None

def is_test_id(rid):
    s = str(rid or '').lower()
    return s.startswith('bgtest') or s.startswith('test-') or s.startswith('test_') or (s == 'test')

def is_test(t):
    if not isinstance(t, dict):
        return False
    if str(t.get('tag') or '').lower() == 'test':
        return True
    return is_test_id(t.get('id'))

def _locked(fn):
    agent_tickets_LOG.parent.mkdir(parents=True, exist_ok=True)
    lock = agent_tickets_LOG.with_suffix('.lock')
    got = False
    for _ in range(40):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            got = True
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 30:
                    lock.unlink()
                    continue
            except OSError:
                pass
            time.sleep(0.05)
    if not got:
        return fn()
    try:
        return fn()
    finally:
        try:
            lock.unlink()
        except OSError:
            pass

def _rewrite(allrows):
    agent_tickets_LOG.parent.mkdir(parents=True, exist_ok=True)
    tmp = agent_tickets_LOG.with_suffix('.jsonl.tmp')
    tmp.write_text(''.join((json.dumps(r, default=str) + '\n' for r in allrows)), encoding='utf-8')
    os.replace(tmp, agent_tickets_LOG)

def log_ticket(rc, req=None, agent=None):
    req = req or rc.get('received') or {}
    if rc.get('type', 'order') != 'order' or rc.get('status') not in ('validated', 'filled', 'resting', 'accepted'):
        return None
    legs = []
    for l in req.get('legs') or []:
        legs.append({'ticker': l.get('ticker'), 'side': l.get('side', 'yes'), 'sim_p': l.get('sim_p'), 'label': l.get('label'), 'entry_price_c': l.get('price_c') if l.get('price_c') is not None else req.get('limit_price_cents') if len(req.get('legs') or []) == 1 else None})
    rid = rc.get('id')
    ik = rc.get('idempotency_key') or req.get('idempotency_key') or rid
    tag = 'test' if is_test_id(rid) else 'shadow' if rc.get('dry_run') else 'live'
    row = {'ts': datetime.now().astimezone().isoformat(timespec='seconds'), 'id': rid, 'idempotency_key': ik, 'tag': tag, 'agent': agent or req.get('agent') or 'agent', 'status': rc.get('status'), 'combo': bool(req.get('combo')) or len(legs) > 1, 'events': sorted({agent_tickets__event(l['ticker']) for l in legs}), 'game_key': req.get('game_key'), 'legs': legs, 'limit_price_cents': req.get('limit_price_cents'), 'count': req.get('count'), 'stake_usd': rc.get('stake_usd'), 'joint_p': req.get('joint_p') if req.get('joint_p') is not None else rc.get('joint_p'), 'edge_c': req.get('edge_c'), 'reason': req.get('reason'), 'graded': None}

    def _write():
        existing = rows()
        hit = next((x for x in existing if rid and x.get('id') == rid or (ik and agent_tickets__key(x) == ik)), None)
        if hit is not None:
            return hit
        with agent_tickets_LOG.open('a', encoding='utf-8') as f:
            f.write(json.dumps(row, default=str) + '\n')
        return row
    return _locked(_write)

def rows():
    try:
        return [json.loads(x) for x in agent_tickets_LOG.read_text(encoding='utf-8').splitlines() if x.strip()]
    except OSError:
        return []

def _snap_count(t):
    return sum((1 for l in t.get('legs') or [] if isinstance(l, dict) and (l.get('close_yes_bid_c') is not None or l.get('close_yes_ask_c') is not None)))

def agent_tickets__key(t):
    """Idempotency key of a row: its idempotency_key, else its id."""
    return t.get('idempotency_key') or t.get('id') if isinstance(t, dict) else None

def dedupe_rows(allrows):
    """One row per id. Keep the copy that already has a pre-tip close, else the later ts. Blank ids stay (self_review)."""
    order, by = ([], {})
    for i, t in enumerate(allrows or []):
        rid = agent_tickets__key(t)
        if not rid:
            key = ('anon', i)
            order.append(key)
            by[key] = t
            continue
        prev = by.get(rid)
        if prev is None:
            order.append(rid)
            by[rid] = t
            continue
        if (_snap_count(t), str(t.get('ts') or '')) >= (_snap_count(prev), str(prev.get('ts') or '')):
            by[rid] = t
    return [by[k] for k in order]

def packet_tokens(pkt):
    toks, evs = (set(), set())
    kal = (pkt or {}).get('kalshi') or {}
    code = kal.get('event_code')
    if code:
        toks.add(str(code))
    for b in _BUCKETS:
        for v in kal.get(b) or []:
            if not isinstance(v, dict):
                continue
            if v.get('event_ticker'):
                evs.add(v['event_ticker'])
                tok = slate_token(v['event_ticker'])
                if tok:
                    toks.add(tok)
            tok = slate_token(v.get('ticker'))
            if tok:
                toks.add(tok)
    return (toks, evs)

def matches(t, g, pkt=None):
    """True when this row is a real ticket for g. Null game_key still matches via the slate token (KXNBABLK included)."""
    if not isinstance(t, dict) or t.get('kind') == 'self_review' or (not t.get('legs')):
        return False
    if t.get('game_key') and g and (t.get('game_key') == g.get('key')):
        return True
    toks, evs = packet_tokens(pkt)
    blob = list(t.get('events') or []) + [l.get('ticker') for l in t.get('legs') or [] if isinstance(l, dict)]
    if set(t.get('events') or []) & evs:
        return True
    for item in blob:
        tok = slate_token(item)
        if tok and tok in toks:
            return True
    gg = (pkt or {}).get('game') or {}
    ha = (g or {}).get('home_abbr') or gg.get('home_abbr')
    aa = (g or {}).get('away_abbr') or gg.get('away_abbr')
    if ha and aa:
        dates = {tk[:7] for tk in toks if re.match('^\\d{2}[A-Z]{3}\\d{2}', str(tk))}
        for item in blob:
            s = str(item or '')
            if ha in s and aa in s:
                itok = slate_token(s)
                if dates and itok and re.match('^\\d{2}[A-Z]{3}\\d{2}', itok) and (itok[:7] not in dates):
                    continue
                return True
    return False

def tickets_for(g, pkt=None):
    matched = [t for t in dedupe_rows(rows()) if matches(t, g, pkt)]
    test, live = ([], [])
    for t in matched:
        (test if is_test(t) else live).append(t)
    return {'live': live, 'test': test}

def _settled(result, status, bid, ask):
    if str(result or '').lower() in ('yes', 'no'):
        return True
    if str(status or '').lower() in ('settled', 'finalized', 'determined', 'closed'):
        return True
    if bid is not None and ask is not None and (bid >= 99) and (ask >= 99):
        return True
    if bid is not None and ask is not None and (bid <= 0) and (ask <= 1):
        return True
    return False

def _quote(tk):
    try:
        from kalshi_client import markets as M
        m = M.market(tk) or {}
        return (M.yes_bid(m), M.yes_ask(m), m.get('result'), m.get('status'))
    except Exception:
        return (None, None, None, None)

def snapshot_game(g, pkt=None, quote=None):
    """Stamp pre-tip yes_bid/ask onto matched ticket legs. Skips test ids and settled books. Returns legs snapped."""
    quote = quote or _quote

    def _do():
        allrows = rows()
        n = 0
        changed = False
        stamp = datetime.now().astimezone().isoformat(timespec='seconds')
        for t in allrows:
            if is_test(t) or not matches(t, g, pkt):
                continue
            for leg in t.get('legs') or []:
                if not isinstance(leg, dict) or not leg.get('ticker'):
                    continue
                if leg.get('close_yes_bid_c') is not None or leg.get('close_yes_ask_c') is not None:
                    continue
                bid, ask, res, status = quote(leg['ticker'])
                if _settled(res, status, bid, ask) or (bid is None and ask is None):
                    continue
                leg['close_yes_bid_c'] = bid
                leg['close_yes_ask_c'] = ask
                leg['close_snap_at'] = stamp
                n += 1
                changed = True
        if changed:
            _rewrite(allrows)
        return n
    return _locked(_do)

def compact():
    """One-shot: tag test ids and drop duplicate ids. Leaves self_review rows alone."""

    def _do():
        raw = rows()
        changed = False
        for t in raw:
            if is_test(t) and t.get('tag') != 'test':
                t['tag'] = 'test'
                changed = True
        cleaned = dedupe_rows(raw)
        if changed or len(cleaned) != len(raw):
            _rewrite(cleaned)
        return {'before': len(raw), 'after': len(cleaned), 'tagged': changed}
    return _locked(_do)

# =============================================================================
# SECTION leg_pool  (from leg_pool.py)
# =============================================================================
"""leg_pool.py - cross-game leg pool + slate packet for Line Bookie (2026-10-26).

state\\leg_pool.json   {"games": {code: {game_key, label, tip, lineup_status, packet}}, "legs": {ticker: {...}}}
  add_packet(path)    every game packet adds its strongest legs (sports edge ranked, not gated; ask 1-99c, full-game only)
  prune()             legs drop when their game is FINAL; tipped games stay, flagged live (re-priced at intake)
  open_legs()         legs whose game is not final (pregame + live)
  joint(tickers)      sim joint prob: same-game legs share sim runs, games independent (combo_price.joint_p)
  started(tickers)    -> [(ticker, tip)] for legs whose game already tipped (order_intake lock)
  slate_packet(day)   comms\\inbox\\line_bookie - slate_<date>_<stamp>.json
    python leg_pool.py rebuild | open | slate | joint T1 T2 ..."""
import json, os, sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(ROOT))
POOL = Path(os.environ['LB_LEG_POOL']) if os.environ.get('LB_LEG_POOL') else ROOT / 'state' / 'leg_pool.json'
def _leg_pool_path():
    if os.environ.get('LB_LEG_POOL'):
        return Path(os.environ['LB_LEG_POOL'])
    base = Path(os.environ['LB_ROOT']) if os.environ.get('LB_ROOT') else ROOT
    return base / 'state' / 'leg_pool.json'
PERIOD = ('1H', '2H', '1Q', '2Q', '3Q', '4Q')

def leg_pool__tun():
    try:
        pass
        return slate_tunables()
    except Exception:
        return {}

def leg_pool__load():
    try:
        return json.loads(_leg_pool_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'games': {}, 'legs': {}}

def leg_pool__save(d):
    path = _leg_pool_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    d['updated'] = datetime.now(ET).isoformat(timespec='seconds')
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(d, indent=1, default=str), encoding='utf-8')
    os.replace(tmp, path)

def _code(tk):
    p = str(tk).split('-')
    return p[1] if len(p) > 1 else None

def leg_pool__tip(s):
    try:
        t = datetime.fromisoformat(str(s))
        return t if t.tzinfo else t.replace(tzinfo=ET)
    except (TypeError, ValueError):
        return None

def add_packet(path, g=None):
    """Pull the packet's best legs into the pool. Never raises; returns count added."""
    try:
        d = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return 0
    if d.get('kind') != 'game_package':
        return 0
    tn = leg_pool__tun()
    min_e = float(tn.get('leg_pool_min_edge_c') or 8)
    top = int(tn.get('leg_pool_per_game') or 12)
    gm = d.get('game') or {}
    tip = (g or {}).get('tip') or gm.get('tip') or d.get('kickoff_et')
    if hasattr(tip, 'isoformat'):
        tip = tip.isoformat()
    tip_dt = leg_pool__tip(tip) if tip and 'T' in str(tip) else None
    if tip_dt is None and g and g.get('tip'):
        tip_dt = g['tip']
    bm = (d.get('book_multi') or {}).get('consensus') or {}
    cand = []
    for r in d.get('lines') or []:
        tk, a, s = (r.get('ticker') or '', r.get('kalshi_ask'), r.get('sim_p'))
        ser = tk.split('-')[0]
        if a is None or s is None or (not 1 <= a <= 99) or any((x in ser for x in PERIOD)):
            continue
        e = round(s * 100 - a, 1)
        pass
        if sports_probability([tk], s) or e >= min_e:
            cand.append({'ticker': tk, 'label': r.get('label'), 'ask_c': a, 'sim_p': s, 'edge_c': e, 'poly_p': r.get('poly_p'), 'book_p': r.get('book_p'), 'kind': 'game' if any((x in ser for x in ('GAME', 'SPREAD', 'TOTAL'))) else 'prop'})
    cand.sort(key=lambda x: -x['edge_c'])
    P = leg_pool__load()
    code = _code(cand[0]['ticker']) if cand else None
    if not code:
        for r in d.get('lines') or []:
            code = _code(r.get('ticker'))
            break
    if not code:
        return 0
    bias = (d.get('sim_bias') or {}).get('flags') or []
    P['games'][code] = {'game_key': d.get('game_key'), 'label': (g or {}).get('label') or d.get('label') or f'{gm.get('away')} @ {gm.get('home')}', 'tip': tip_dt.astimezone(ET).isoformat() if tip_dt else tip, 'lineup_status': d.get('lineup_status'), 'packet': str(path), 'sim_bias_flags': bias, 'book_consensus': bm, 'coach_mode': d.get('coach_mode', 'on')}
    for k in [k for k, v in P['legs'].items() if v.get('code') == code]:
        P['legs'].pop(k)
    for x in cand[:top]:
        x.update(code=code, game_key=d.get('game_key'), tip=P['games'][code]['tip'], lineup_status=d.get('lineup_status'), bias_flag=bool(bias) and x['kind'] == 'game', added=datetime.now(ET).isoformat(timespec='seconds'))
        P['legs'][x['ticker']] = x
    leg_pool__save(P)
    return len(cand[:top])

def lottery_range():
    """(min_legs, max_legs) for Kalshi lottery combos from config\x08ookie_tunables.json (hot reload; defaults 10-15)."""
    try:
        t = json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig'))
        return (int(t['lottery_combo_min_legs']['value']), int(t['lottery_combo_max_legs']['value']))
    except Exception:
        return (10, 15)


def player_stat_key(ticker):
    """Stable (stat-series, player-token) key for a player-prop ticker, or None.

    Kalshi player markets look like KXNBAPTS-26NOV12CHAPHX-PHXJGREEN4-10
    (series, game, player+jersey, strike). Two legs that share this key are a
    nested ladder (Green 10+ PTS and Green 15+ PTS) and Kalshi rejects them as
    duplicated_legs. Game/spread/total tickers return None.
    """
    parts = str(ticker or '').split('-')
    if len(parts) < 3:
        return None
    series = parts[0]
    if prop_stat(series) is None:
        return None
    player = parts[2].rstrip('0123456789')
    if not player:
        return None
    return (re.sub('PROT$', '', series), player)

def nested_ladder_conflict(legs):
    """If two combo legs share the same player and stat, return a Reject message; else None."""
    seen = {}
    for l in legs or ():
        tk = l if isinstance(l, str) else ((l or {}).get('ticker') or (l or {}).get('market_ticker') or '')
        k = player_stat_key(tk)
        if not k:
            continue
        if k in seen:
            return f"{tk}: nested ladder with {seen[k]} (same player and stat)"
        seen[k] = tk
    return None

def lottery_pick(top=None):
    """Highest-edge open legs for a lottery combo, one per player+stat, sized to lottery_range()."""
    lo, hi = lottery_range()
    seen = set()
    out = []
    for x in open_legs():
        k = player_stat_key(x['ticker']) or x['ticker']
        if k not in seen:
            seen.add(k)
            out.append(x['ticker'])
    out = out[:min(hi, top or hi)]
    return out if len(out) >= lo else []

def regular_range():
    """(min_legs, max_legs) for Kalshi regular (non-lottery) combos from config\x08ookie_tunables.json (hot reload; defaults 2-6)."""
    try:
        t = json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig'))
        return (int(t['regular_combo_min_legs']['value']), int(t['regular_combo_max_legs']['value']))
    except Exception:
        return (2, 6)

def combo_kind(n_legs, kind=None):
    """'lottery' or 'regular'. Explicit kind wins; else lottery when n_legs reaches lottery_range() min."""
    if kind in ('lottery', 'regular'):
        return kind
    return 'lottery' if n_legs >= lottery_range()[0] else 'regular'

def regular_pick(top=None):
    """Highest-edge open legs for a regular combo, one per player+stat, capped at regular_range() max."""
    lo, hi = regular_range()
    seen = set()
    out = []
    for x in open_legs():
        k = player_stat_key(x['ticker']) or x['ticker']
        if k not in seen:
            seen.add(k)
            out.append(x['ticker'])
    out = out[:min(hi, top or hi)]
    return out if len(out) >= lo else []

def prune(now=None, games=None):
    """2026-11-12 the owner (live betting unlocked): a tipped game's legs STAY in the pool, flagged live=True, and are
    re-priced at use (order_intake _lock_and_cap -> live_check). Legs drop only when the game is final (ESPN state
    post) or, if live state is unavailable, 4h after tip. Closed Kalshi markets are still refused at intake.
    Returns count pruned."""
    from datetime import timedelta as _td
    now = now or datetime.now(ET)
    P = leg_pool__load()
    n0 = len(P['legs'])
    if games is None:
        try:
            games = live_window_games()
        except Exception:
            games = None
    keep = {}
    for k, v in P['legs'].items():
        t = leg_pool__tip(v.get('tip'))
        if not t or t > now:
            keep[k] = v
            continue
        g = None
        if games:
            try:
                g = _code_teams(str(v.get('ticker') or k).split('-')[1], games)[1]
            except IndexError:
                g = None
        final = g['state'] == 'post' if g else now >= t + _td(hours=4)
        if not final:
            keep[k] = dict(v, live=True)
    P['legs'] = keep
    leg_pool__save(P)
    return n0 - len(P['legs'])

def open_legs():
    prune()
    return sorted(leg_pool__load()['legs'].values(), key=lambda x: -x['edge_c'])

def started(tickers, now=None):
    now = now or datetime.now(ET)
    G = leg_pool__load()['games']
    out = []
    for t in tickers:
        g = G.get(_code(t)) or {}
        tp = leg_pool__tip(g.get('tip'))
        if tp and tp <= now:
            out.append((t, tp.isoformat()))
    return out

def joint(tickers):
    pass
    r = joint_p([{'ticker': t, 'side': 'yes'} for t in tickers])
    return {'joint_p': r.get('joint_p'), 'naive_p': r.get('naive_p') or r.get('naive'), 'games': len({_code(t) for t in tickers}), 'how': 'same-game legs from shared sim runs; games independent (product)'}

def slate_packet(day=None, games=None):
    PP = P
    day = str(day or datetime.now(ET).date())[:10]
    for f in sorted((ROOT / 'comms').rglob('line_bookie - basketball_*.json'), key=os.path.getmtime)[-40:] + sorted((ROOT / 'comms').rglob('line_bookie - soccer_*.json'), key=os.path.getmtime)[-20:]:
        if day.replace('-', '') in f.name:
            add_packet(f)
    legs = open_legs()
    G = leg_pool__load()['games']
    by = {}
    for x in legs:
        by.setdefault(x['code'], []).append(x)
    sched = [{'game_key': g['key'], 'label': g.get('label'), 'tip': g['tip'].isoformat() if g.get('tip') else None} for g in games or []]
    out = {'kind': 'slate_package', 'from': 'line_bookie', 'date': day, 'made_at': datetime.now(ET).isoformat(timespec='seconds'), 'decision_owner': 'agent', 'stake_zone': {'min_usd': leg_pool__tun().get('stake_min_usd'), 'max_usd': leg_pool__tun().get('stake_max_usd')}, 'max_tickets_per_idea': leg_pool__tun().get('max_tickets_per_idea', 3), 'regular_combo_legs': list(regular_range()), 'lottery_combo_legs': list(lottery_range()), 'schedule': sched, 'games': [dict(G.get(c, {}), code=c, best_legs=v) for c, v in sorted(by.items(), key=lambda kv: str(G.get(kv[0], {}).get('tip')))], 'pending': [s for s in sched if not any(((G.get(c) or {}).get('game_key') == s['game_key'] for c in by))], 'leg_pool': str(POOL), 'how': ['Cross-game combos: pick legs from any OPEN game (leg_pool open legs). Joint = python leg_pool.py joint T1 T2 ..', 'Kalshi allows cross-game combos (collection KXMVESPORTSMULTIGAMEEXTENDED-R, verified 2026-10-26).', 'Lock: legs drop at tip; order_intake rejects combos/quotes with a started game.', 'Pending games join the pool when their game packet lands (T-60 NBA / T-45 soccer).', 'Combo size: regular combos regular_combo_legs (tunable), lottery combos lottery_combo_legs (tunable); order_intake enforces the regular range.', 'PRE-BET REVIEW still required for every game in a ticket.']}
    game_cards = []
    for game in out['games']:
        source_packet = readiness_json(game.get('packet'))
        game_cards.append({'game_key': game.get('game_key'), 'card': readiness_card(source_packet)})
    aggregate = {'schema': READINESS_SCHEMA, 'status': 'BLOCKED' if out['pending'] or not game_cards or any(x['card']['status'] != 'READY' for x in game_cards) else 'READY',
                 'aggregate_only': True, 'game_cards': game_cards, 'pending': out['pending'], 'order_authorized': False,
                 'note': 'Readiness is per underlying game. A slate card is not a game forecast or execution authorization.'}
    out = {'readiness_card': aggregate, 'readiness_text': 'SLATE READINESS ' + aggregate['status'] + ': review each underlying game card before any line.', **out}
    lb_envelope(out, kind='slate_package', severity='medium' if aggregate['status'] == 'READY' else 'low', summary=f"slate {day}: {len(out.get('games') or [])} games, readiness {aggregate['status']}", dedupe_key=f'line_bookie:slate_package:{day}')
    name = f'line_bookie - slate_{day.replace('-', '')}_{datetime.now():%H%M%S}.json'
    dst = Path(PP.comms_inbox) / name
    tmp = dst.with_suffix('.tmp')
    tmp.write_text(json.dumps(out, indent=1, default=str), encoding='utf-8')
    os.replace(tmp, dst)
    return str(dst)

def leg_pool_cli():
    a = sys.argv[1:] or ['open']
    if a[0] == 'rebuild':
        for f in sorted((ROOT / 'comms').rglob('line_bookie - basketball_*.json'), key=os.path.getmtime)[-40:]:
            add_packet(f)
        print(prune(), 'pruned;', len(open_legs()), 'open legs')
    elif a[0] == 'open':
        for x in open_legs():
            print(f'{x['edge_c']:>5} {x['ticker']:<48} ask {x['ask_c']:>3} sim {x['sim_p']:.3f} tip {str(x['tip'])[11:16]} {x['lineup_status']}')
    elif a[0] == 'slate':
        print(slate_packet())
    elif a[0] == 'joint':
        print(json.dumps(joint(a[1:]), indent=1))

# =============================================================================
# SECTION packet_stack  (from packet_stack.py)
# =============================================================================
"""packet_stack.py - STACK every packet with the full sim + every Kalshi market for the event (2026-10-26).

The owner's design: at packet time query Kalshi for ALL series tied to the event (every prop, every strike, live
bid/ask), attach each market to the matching sim stat line with sim_p, keep anything unmatched under
`unmatched_markets` (raw ticker/title/price), log coverage (found/matched) per packet.
ONE sim run feeds everything: expectation, score dist and every sim_p come from the sim file in packet["packet"].

    stack(pkg) -> pkg (mutated)          used by slate._tag for soccer packets
    python packet_stack.py <packet.json>  restack an existing packet in place (no new sims)
"""
import json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import httpx
packet_stack_API = 'https://api.elections.kalshi.com/trade-api/v2'
packet_stack_CACHE = ROOT / 'logs' / 'kalshi' / 'series_cache.json'
COVER = ROOT / 'logs' / 'kalshi' / 'packet_coverage.jsonl'
PREFIX = {'ligue_1': 'KXLIGUE1', 'la_liga': 'KXLALIGA', 'epl': 'KXEPL', 'serie_a': 'KXSERIEA', 'bundesliga': 'KXBUNDESLIGA', 'mls': 'KXMLS', 'nba': 'KXNBA', 'efl_cup': 'KXEFLCUP', 'fa_cup': 'KXFACUP', 'dfb_pokal': 'KXDFBPOKAL', 'copa_del_rey': 'KXCOPADELREY', 'coppa_italia': 'KXCOPPAITALIA'}
packet_stack_SKIP = ('ADVANCE', 'LEADER', 'TOP', 'RELEGATION', 'LAST', 'PROMO', 'MOV', 'POINTMARGIN', 'TEAMPOINTS')

def packet_stack__get(path, params=None):
    r = httpx.get(packet_stack_API + path, params=params, timeout=15)
    if r.status_code != 200:
        return None
    return r.json()

def series_for(league):
    pre = PREFIX.get(league)
    if not pre:
        return []
    c = {}
    try:
        c = json.loads(packet_stack_CACHE.read_text(encoding='utf-8'))
    except Exception:
        pass
    if not c.get('ts') or time.time() - c['ts'] > 86400:
        d = packet_stack__get('/series', {'category': 'Sports'}) or {}
        c = {'ts': time.time(), 'tickers': [s['ticker'] for s in d.get('series') or []]}
        packet_stack_CACHE.parent.mkdir(parents=True, exist_ok=True)
        packet_stack_CACHE.write_text(json.dumps(c), encoding='utf-8')
    out = []
    for t in c['tickers']:
        if not t.startswith(pre):
            continue
        rest = t[len(pre):]
        if league == 'la_liga' and re.match('2(?!H)', rest):
            continue
        if any((rest.endswith(x) or rest == x for x in packet_stack_SKIP)):
            continue
        out.append(t)
    return out

def _dates(code, kickoff):
    ds = set()
    m = re.match('(\\d{2}[A-Z]{3}\\d{2})', code or '')
    base = []
    if m:
        try:
            base.append(datetime.strptime(m.group(1), '%y%b%d'))
        except ValueError:
            pass
    try:
        base.append(datetime.strptime(str(kickoff)[:10], '%Y-%m-%d'))
    except ValueError:
        pass
    for b in base:
        for k in (-1, 0, 1):
            ds.add((b + timedelta(days=k)).strftime('%y%b%d').upper())
    return sorted(ds)

def all_markets(league, code, kickoff):
    """-> {event_ticker: [markets]} for every league series whose event matches the game's team code."""
    teams = re.sub('^\\d{2}[A-Z]{3}\\d{2}', '', code or '')
    if not teams:
        return {}
    cands = [f'{s}-{d}{teams}' for s in series_for(league) for d in _dates(code, kickoff)]

    def probe(t):
        d = packet_stack__get(f'/events/{t}', {'with_nested_markets': 'true'})
        if not d:
            return (t, None)
        return (t, d.get('markets') or (d.get('event') or {}).get('markets') or [])
    out = {}
    with ThreadPoolExecutor(16) as ex:
        for t, ms in ex.map(probe, cands):
            if ms:
                out[t] = ms
    return out

def packet_stack__c(m, k):
    v = m.get(k + '_dollars')
    if v not in (None, ''):
        try:
            return int(round(float(v) * 100))
        except ValueError:
            pass
    v = m.get(k)
    return int(v) if isinstance(v, (int, float)) else None

def _row(m):
    return {'ticker': m['ticker'], 'title': m.get('title'), 'label': m.get('yes_sub_title'), 'strike': m.get('floor_strike'), 'yes_bid': packet_stack__c(m, 'yes_bid'), 'yes_ask': packet_stack__c(m, 'yes_ask'), 'no_bid': packet_stack__c(m, 'no_bid'), 'no_ask': packet_stack__c(m, 'no_ask'), 'last': packet_stack__c(m, 'last_price'), 'volume': m.get('volume'), 'status': m.get('status')}

def packet_stack__norm(s):
    import unicodedata
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub('[^a-z0-9 ]', '', s).strip()

def _p_score(dist, fn):
    n = sum(dist.values()) or 1
    return round(sum((v for k, v in dist.items() if fn(*map(int, k.split('-'))))) / n, 4)

def _ladder_over(lad, strike):
    """ladder {'1+': p,...}; strike x.5 -> P(>= x+1)."""
    if not lad or strike is None:
        return None
    return lad.get(f'{int(float(strike) + 0.5)}+', 0.0)

def _cm_goals(pkg, name):
    """Goals this player scored in the coached match (from coached_match.scorers strings)."""
    sc = (pkg.get('coached_match') or {}).get('scorers') or {}
    txt = packet_stack__norm(' '.join((str(v) for v in sc.values())))
    last = packet_stack__norm(name).split()[-1] if packet_stack__norm(name) else ''
    return txt.count(packet_stack__norm(name)) or (txt.count(last) if last and len(last) > 3 else 0)

def stack(pkg):
    simf = pkg.get('packet')
    if not simf or not os.path.exists(simf):
        pkg['stack_error'] = 'no saved sim file'
        return pkg
    S = json.loads(Path(simf).read_text(encoding='utf-8'))
    sim = S['sim']
    dist = sim['score_dist']
    pr = sim.get('props') or {}
    pkg['sim_source'] = simf
    pkg['expectation'] = {'sims': sim['sims'], 'home_win': sim['home_win'], 'draw': sim['draw'], 'away_win': sim['away_win'], 'goals': {'home': sim['mean'].get('home_goals'), 'away': sim['mean'].get('away_goals')}, 'btts': sim.get('btts'), 'over25': sim.get('over25'), 'top_scores': sim.get('top_scores')}
    pkg['sim_score_dist'] = dist
    k = pkg.get('kalshi') or {}
    abbr = k.get('kalshi_abbr') or {}
    for r in k.get('game_winner') or []:
        r['sim_p'] = {'home': sim['home_win'], 'away': sim['away_win']}.get(r.get('side'), sim['draw'])
    sp = sim.get('players') or {}
    ppro = pr.get('players') or {}
    coached = {}
    for side in ('home', 'away'):
        for r in pkg.get(f'box_{side}') or []:
            coached[packet_stack__norm(r.get('name'))] = r
    table = {}
    for side in ('home', 'away'):
        rows = []
        for p in sp.get(side) or []:
            nm = p['name']
            lad = (ppro.get(side) or {}).get(nm) or {}
            rows.append({'name': nm, 'pos': p.get('pos'), 'p_start': p.get('p_start'), 'exp_min': p.get('exp_min'), 'min_if_on': p.get('min'), 'g': p.get('g'), 'a': p.get('a'), 'ga': round((p.get('g') or 0) + (p.get('a') or 0), 3), 'sh': p.get('sh'), 'sot': p.get('sot'), 'kp': p.get('kp'), 'xg': p.get('xg'), 'yc': p.get('yc'), 'tkl': p.get('tkl'), 'fc': p.get('fc'), 'sv': p.get('sv'), 'anytime': p.get('anytime'), 'ladders': {st: v.get('ladder') for st, v in lad.items() if isinstance(v, dict) and v.get('ladder')}, 'sim_box_mean': {x: (coached.get(packet_stack__norm(nm)) or {}).get(x) for x in ('min', 'g', 'a', 'sh', 'sot')} if packet_stack__norm(nm) in coached else None, 'coached_game_line': {'goals': _cm_goals(pkg, nm)}, 'kalshi': {}})
        table[side] = rows
    byname = {packet_stack__norm(r['name']): (side, r) for side in table for r in table[side]}
    bylast = {packet_stack__norm(r['name']).split()[-1]: (side, r) for side in table for r in table[side] if packet_stack__norm(r['name'])}
    team_pr = pr.get('team') or {}
    match_pr = pr.get('match') or {}
    try:
        evs = all_markets(pkg.get('odds_lane') or pkg.get('league'), k.get('event_code'), pkg.get('date') or pkg.get('kickoff_et'))
    except Exception as e:
        evs = {}
        pkg['stack_kalshi_error'] = f'{type(e).__name__}: {e}'
    inv = {v: kk for kk, v in abbr.items()}
    game_props, unmatched, found, matched = ({}, [], 0, 0)
    for et, ms in evs.items():
        series = et.split('-', 1)[0]
        suf = series[len(PREFIX.get(pkg.get('odds_lane') or pkg.get('league'), '')):]
        for m in ms:
            found += 1
            r = _row(m)
            tsuf = m['ticker'].rsplit('-', 1)[-1]
            team = next((inv[a] for a in sorted(inv, key=len, reverse=True) if tsuf.startswith(a)), None)
            st = r['strike']
            p = None
            where = None
            hs = lambda h, a: h if team == 'home' else a
            if suf == 'GAME':
                p = {'home': sim['home_win'], 'away': sim['away_win']}.get(team, sim['draw'])
                where = 'game'
            elif suf == 'SPREAD' and team and (st is not None):
                p = _p_score(dist, lambda h, a: hs(h, a) - (a if team == 'home' else h) > st)
                where = 'game'
            elif suf == 'TOTAL' and st is not None:
                p = _p_score(dist, lambda h, a: h + a > st)
                where = 'game'
            elif suf == 'TEAMTOTAL' and team and (st is not None):
                p = _p_score(dist, lambda h, a: hs(h, a) > st)
                where = 'team'
            elif suf == 'BTTS':
                p = _p_score(dist, lambda h, a: h > 0 and a > 0)
                where = 'game'
            elif suf == 'CORNERS' and st is not None:
                p = _ladder_over((match_pr.get('corners') or {}).get('ladder'), st)
                where = 'game'
            elif suf == 'TCORNERS' and team and (st is not None):
                p = _ladder_over((team_pr.get(f'{team}_corners') or {}).get('ladder'), st)
                where = 'team'
            elif suf in ('GOAL', 'FIRSTGOAL'):
                nm = packet_stack__norm((r['label'] or '').split(':')[0])
                hit = byname.get(nm) or (bylast.get(nm.split()[-1]) if nm else None)
                if hit:
                    side, prow = hit
                    if suf == 'GOAL':
                        thr = int(float(st) + 0.5) if st else 1
                        lad = prow['ladders'].get('goals') or {}
                        p = lad.get(f'{thr}+') if lad else prow['anytime'] if thr == 1 else None
                    prow['kalshi'].setdefault('goal' if suf == 'GOAL' else 'first_goal', []).append(dict(r, sim_p=p))
                    matched += 1
                    continue
            if where:
                matched += 1
                game_props.setdefault(suf, []).append(dict(r, team=team, sim_p=p))
            else:
                unmatched.append(dict(r, series=series, why='no sim stat for this market (e.g. halves / correct score / first goal)'))
    for side in table:
        for r in table[side]:
            if not r['kalshi']:
                r['kalshi'] = 'no market'
    pkg['players_table'] = table
    pkg['game_props'] = game_props
    pkg['team_props_sim'] = {'team': team_pr, 'match': match_pr, 'keepers': pr.get('keepers')}
    pkg['unmatched_markets'] = unmatched
    pkg['coverage'] = {'kalshi_events': len(evs), 'kalshi_markets_found': found, 'matched': matched, 'unmatched': len(unmatched), 'players': sum((len(v) for v in table.values())), 'at': datetime.now().astimezone().isoformat(timespec='seconds')}
    try:
        COVER.parent.mkdir(parents=True, exist_ok=True)
        with COVER.open('a', encoding='utf-8') as f:
            f.write(json.dumps({'id': pkg.get('id'), 'game_key': pkg.get('game_key'), **pkg['coverage']}) + '\n')
    except OSError:
        pass
    return pkg
NBA_THR = {'pts': (10, 15, 20, 25, 30, 35), 'reb': (4, 6, 8, 10, 12), 'ast': (4, 6, 8, 10), 'tpm': (1, 2, 3, 4, 5), 'stl': (1, 2), 'blk': (1, 2), 'pra': (20, 25, 30, 35, 40, 45)}
NBA_IDX = {'pts': 0, 'reb': 1, 'ast': 2, 'tpm': 3, 'stl': 4, 'blk': 5}

def stack_nba(pkg, home_name, away_name):
    """Every player: per-run sim means + threshold probs, sim box mean, coached-game line, every Kalshi prop (or
    'no market'); every Kalshi market for the event found/matched + unmatched_markets + coverage log."""
    pass
    data = combo_price_load(home_name, away_name) or {}
    runs = data.get('players') or {}
    k = pkg.get('kalshi') or {}
    kp = k.get('players') or {}

    def rows(key):
        cur = pkg
        for part in key.split('.'):
            cur = cur.get(part) if isinstance(cur, dict) else None
        return cur if isinstance(cur, list) else []
    table = {}
    for side in ('home', 'away'):
        sim_box = {packet_stack__norm(r.get('name')): r for r in rows(f'box_{side}')}
        coached = {packet_stack__norm(r.get('name')): r for r in rows(f'coached_game.lines_{side}')}
        out = []
        for nn, sb in sim_box.items():
            rr = runs.get(nn) or next((v for kk, v in runs.items() if kk.split()[-1:] == nn.split()[-1:] and kk[:1] == nn[:1]), None)
            row = {'name': sb.get('name'), 'sim_box_mean': {x: sb.get(x) for x in ('min', 'pts', 'reb', 'ast', 'tpm', 'stl', 'blk', 'tov', 'pm')}, 'coached_game_line': {x: coached[nn].get(x) for x in ('min', 'pts', 'reb', 'ast', 'tpm', 'stl', 'blk', 'pm')} if nn in coached else None, 'sim_runs': len(rr) if rr else 0, 'sim_mean': {}, 'sim_probs': {}}
            if rr:
                n = len(rr)
                for st, thr in NBA_THR.items():
                    vals = [r[0] + r[1] + r[2] for r in rr] if st == 'pra' else [r[NBA_IDX[st]] for r in rr]
                    row['sim_mean'][st] = round(sum(vals) / n, 2)
                    row['sim_probs'][st] = {f'{t}+': round(sum((1 for v in vals if v >= t)) / n, 3) for t in thr}
            keys = data.get('keys') or []
            pi = keys.index('pm') if 'pm' in keys else None
            pm_vals = [r[pi] for r in rr or [] if pi is not None and len(r) > pi and r[pi] is not None]
            row['sim_mean']['pm'] = round(sum(pm_vals) / len(pm_vals), 2) if pm_vals else sb.get('pm')
            km = kp.get(sb.get('name')) or (sb.get('kalshi') if isinstance(sb.get('kalshi'), dict) else {}) or {}
            row['kalshi'] = {st: v for st, v in km.items() if v} or 'no market'
            out.append(row)
        table[side] = out
    pkg['players_table'] = table
    have = set()
    for key in ('game_winner', 'spread', 'total', 'team_total'):
        have |= {x.get('ticker') for x in k.get(key) or []}
    for v in (k.get('extra') or {}).values():
        if isinstance(v, list):
            have |= {x.get('ticker') for x in v if isinstance(x, dict)}
    for v in table.values():
        for r in v:
            if isinstance(r.get('kalshi'), dict):
                for xs in r['kalshi'].values():
                    have |= {x.get('ticker') for x in xs or [] if isinstance(x, dict)}
    for st in kp.values():
        for v in (st or {}).values():
            have |= {x.get('ticker') for x in v or []}
    try:
        evs = all_markets('nba', k.get('event_code'), (pkg.get('game') or {}).get('date'))
    except Exception as e:
        evs = {}
        pkg['stack_kalshi_error'] = f'{type(e).__name__}: {e}'
    found = matched = 0
    un = []
    for et, ms in evs.items():
        for m in ms:
            found += 1
            if m['ticker'] in have:
                matched += 1
            else:
                un.append(dict(_row(m), series=et.split('-', 1)[0], why='not attached to a sim line'))
    pkg['unmatched_markets'] = un
    pkg['coverage'] = {'kalshi_events': len(evs), 'kalshi_markets_found': found, 'matched': matched, 'unmatched': len(un), 'packet_lines_with_ticker': len(have - {None}), 'players': sum((len(v) for v in table.values())), 'players_with_kalshi': sum((1 for v in table.values() for r in v if r['kalshi'] != 'no market')), 'sim_source': data.get('src'), 'at': datetime.now().astimezone().isoformat(timespec='seconds')}
    try:
        COVER.parent.mkdir(parents=True, exist_ok=True)
        with COVER.open('a', encoding='utf-8') as f:
            f.write(json.dumps({'id': pkg.get('id'), 'lane': 'nba', **pkg['coverage']}) + '\n')
    except OSError:
        pass
    return pkg

def packet_stack_cli():
    p = Path(sys.argv[1])
    d = json.loads(p.read_text(encoding='utf-8'))
    stack(d)
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(d, indent=1, default=str), encoding='utf-8')
    os.replace(tmp, p)
    print(json.dumps(d['coverage']))

# =============================================================================
# SECTION pass_grading  (from pass_grading.py)
# =============================================================================
"""pass_grading.py - shadow bets for chair PASS decisions (2026-10-28; weather passes too since 2026-10-29).
For every game the chair PASSED, once settled: grade the moneyline side with the best sim-minus-ask edge at the
ask seen at decision time ($1 stake, Kalshi taker fee 0.07*P*(1-P)*C), closing line (last pre-tip packet ask or
last Kalshi trade before tip), and pass reason. Read-only on Kalshi (public market endpoints); never places orders.
    python pass_grading.py            grade + write logs\\pass_grades.jsonl, print summary
    python pass_grading.py summary    print the summary text only
history_block(packet) -> compact 'Your history on bets like this' dict for new packets.
"""
import json, re, sys, os
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(ROOT))
PK = ROOT / 'comms' / 'done' / 'packets'
pass_grading_LOG = ROOT / 'logs' / 'pass_grades.jsonl'
CHAIR = ROOT / 'logs' / 'chair_decisions.jsonl'
REASONS = [('late_packet', 'EXPIRED|late-packet miss|before any chair pass'), ('sim_data_conflict', 'sim_data_conflict|sim[ -]data conflict'), ('cap', 'max_open|open[- ]bet cap|cap (hit|full|reached)|cash held'), ('lineup_doubt', 'lineup|XI not|projected|questionable|not posted'), ('sim_bias', 'bias|outlier|disagree|every book|all books|data conflict'), ('thin_edge', 'thin|no edge|no ML edge|edge|fee')]

def _j(p):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except Exception:
        return None

def _ts(s):
    try:
        d = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=ET)
    except Exception:
        return None

def pass_grading__tip(p):
    g = p.get('game') or {}
    if g.get('tip'):
        return _ts(g['tip'])
    k = p.get('kickoff_et')
    if k:
        try:
            return datetime.strptime(k.replace(' ET', ''), '%Y-%m-%d %H:%M').replace(tzinfo=ET)
        except Exception:
            return None

def reason_of(notes):
    n = notes or ''
    tags = [k for k, rx in REASONS if re.search(rx, n, re.I)]
    if 'cap' in tags and (not re.search('cap (hit|full|reached)|at max_open|max_open reached|no room', n, re.I)):
        tags.remove('cap')
    m = [x.lower() for x in re.findall('reason_tag=([A-Za-z_]+)', n)]
    known = {k for k, _ in REASONS}
    if m and m[-1] in known:
        tags = [m[-1]] + [t for t in tags if t != m[-1]]
    return (tags[0] if tags else 'other', tags)

def pass_grading__index():
    out = {}
    for f in PK.glob('line_bookie - *.json'):
        d = _j(f)
        if not d or not d.get('game_key'):
            continue
        out.setdefault(d['game_key'], []).append((f.name, d))
    return out

def _probs(p):
    e = p.get('expectation') or {}
    ab = (p.get('kalshi') or {}).get('kalshi_abbr') or {}
    h, a = (ab.get('home') or p.get('home_abbr') or (p.get('game') or {}).get('home_abbr'), ab.get('away') or p.get('away_abbr') or (p.get('game') or {}).get('away_abbr'))
    if e.get('home_win') is not None:
        return {h: e['home_win'], a: e.get('away_win'), 'TIE': e.get('draw')}
    if e.get('win_prob_home') is not None:
        return {h: e['win_prob_home'], a: 1 - e['win_prob_home']}
    return {}

def _asks(p):
    return {g['ticker'].rsplit('-', 1)[-1]: (g['ticker'], g.get('yes_ask')) for g in (p.get('kalshi') or {}).get('game_winner') or [] if g.get('yes_ask')}

def _fee(P):
    return 0.07 * (1 - P)

def _final(gk, idx):
    for _, d in sorted(idx.get(gk, []), key=lambda x: x[0], reverse=True):
        if d.get('kind') == 'autopsy':
            f = (d.get('sim_vs_actual') or {}).get('final') or {}
            if f.get('home') is not None:
                return f
    return None

def _weather_rows(A, bet_keys):
    """2026-10-29: weather passes get shadow-graded too. Shadow bet = the packet's best_edge (ticker, side, ask)
    from the last PASS packet per city/kind/day that carried one, $1 stake, graded on the Kalshi result."""
    last = {}
    for l in open(CHAIR, encoding='utf-8'):
        try:
            e = json.loads(l)
        except Exception:
            continue
        gk = e.get('game_key') or ''
        if e.get('decision') != 'PASS' or not gk.startswith('weather:') or gk in bet_keys:
            continue
        d = _j(PK / (e.get('packet') or '')) if e.get('packet') else None
        be = e.get('shadow') or (d or {}).get('best_edge') or {}
        if not be.get('ticker') or not be.get('price_c') or be.get('sim_p_yes') is None:
            continue
        last.setdefault(gk, []).append((e, be))
    rows, mk = ([], {})
    done = {(r.get('game_key'), r.get('ticker'), r.get('side')): r.get('won') for r in pass_grading__load() if r.get('sport') == 'weather' and r.get('status') == 'graded'}
    today = datetime.now(ET).date().isoformat()
    for gk, es in last.items():
        e, be = es[-1]
        tk, side, ask = (be['ticker'], (be.get('side') or 'yes').lower(), int(be['price_c']))
        if not 1 <= ask <= 99:
            continue
        sp = be['sim_p_yes'] if side == 'yes' else 1 - be['sim_p_yes']
        res = done.get((gk, tk, side))
        if res is None and A and (gk.rsplit(':', 1)[-1] < today):
            if tk not in mk:
                mk[tk] = (A._mk(tk).get('result') or '').lower()
            if mk[tk] in ('yes', 'no'):
                res = mk[tk] == side
        notes = ' '.join((x.get('story_notes') or '' for x, _ in es))
        rsn, tags = reason_of(notes)
        P = ask / 100
        pnl = None if res is None else round(1 / P - 1 - _fee(P) if res else -1 - _fee(P), 3)
        rows.append({'game_key': gk, 'status': 'graded' if res is not None else 'pending', 'decided': e['ts'], 'packet': e.get('packet'), 'sport': 'weather', 'market': 'weather', 'side': side, 'sim_fav': None, 'ticker': tk, 'ask_c': ask, 'sim_p': round(sp, 4), 'edge_c': round(sp * 100 - ask, 1), 'edge_after_fee_c': round((sp - P - _fee(P) * P) * 100, 1), 'close_c': None, 'close_src': None, 'clv_c': None, 'won': res, 'shadow_pnl_usd': pnl, 'reason': rsn, 'reason_tags': tags, 'b2b': False, 'passes': len(es), 'final': None, 'graded_at': datetime.now().astimezone().isoformat(timespec='seconds')})
    return rows

def pass_grading_grade(write=True):
    try:
        pass
    except Exception:
        A = None
    idx = pass_grading__index()
    last = {}
    for l in open(CHAIR, encoding='utf-8'):
        try:
            e = json.loads(l)
        except Exception:
            continue
        gk = e.get('game_key') or ''
        ok = e.get('decision') == 'PASS' or (e.get('decision') == 'EXPIRED' and e.get('shadow'))
        if not ok or not re.match('^(nba|soccer):', gk):
            continue
        last.setdefault(gk, []).append(e)
    bet_keys = set()
    for l in open(CHAIR, encoding='utf-8'):
        try:
            e = json.loads(l)
        except Exception:
            continue
        if e.get('decision') == 'BET':
            bet_keys.add(e.get('game_key'))
    rows = []
    for gk, es in last.items():
        if gk in bet_keys:
            continue
        e = es[-1]
        dts = _ts(e['ts'])
        pk = [d for n, d in idx.get(gk, []) if d.get('kind') == 'game_package' and (_ts(d.get('created') or d.get('made_at')) or dts) <= dts]
        pk = sorted(pk, key=lambda d: str(d.get('created') or d.get('made_at')))
        if not pk:
            rows.append({'game_key': gk, 'status': 'no_packet'})
            continue
        p = pk[-1]
        pr, ak = (_probs(p), _asks(p))
        cands = [(pr[s] - ak[s][1] / 100, s) for s in ak if pr.get(s) is not None]
        if not cands:
            rows.append({'game_key': gk, 'status': 'no_prices'})
            continue
        edge, side = max(cands)
        tk, ask = ak[side]
        fav = max(((v, k) for k, v in pr.items() if v is not None and k in ak))[1]
        tip = pass_grading__tip(p)
        close, csrc = (None, None)
        later = sorted([d for _, d in idx.get(gk, []) if (d.get('kalshi') or {}).get('game_winner')], key=lambda d: str(d.get('created') or d.get('made_at')))
        for d in later:
            c = _ts(d.get('created') or d.get('made_at'))
            if c and tip and (c <= tip) and (side in _asks(d)):
                close, csrc = (_asks(d)[side][1], 'last_packet_pre_tip')
        if A and tip:
            t = _trade_close(tk, tip)
            if t is not None:
                close, csrc = (t, 'last_trade_pre_tip')
        res = None
        if A:
            r = (_mk(tk).get('result') or '').lower()
            if r in ('yes', 'no'):
                res = r == 'yes'
        fin = _final(gk, idx)
        if res is None and fin:
            ab = (p.get('kalshi') or {}).get('kalshi_abbr') or {}
            h, a = (fin['home'], fin['away'])
            res = side == 'TIE' and h == a or (side == ab.get('home') and h > a) or (side == ab.get('away') and a > h)
        notes = ' '.join((x.get('story_notes') or '' for x in es))
        rsn, tags = reason_of(notes)
        P = ask / 100
        pnl = None if res is None else round(1 / P - 1 - _fee(P) if res else -1 - _fee(P), 3)
        rows.append({'game_key': gk, 'status': 'graded' if res is not None else 'pending', 'decided': e['ts'], 'packet': e.get('packet'), 'sport': gk.split(':')[0], 'market': 'moneyline', 'side': side, 'sim_fav': fav, 'ticker': tk, 'ask_c': ask, 'sim_p': round(pr[side], 4), 'edge_c': round(edge * 100, 1), 'edge_after_fee_c': round((edge - _fee(P) * P) * 100, 1), 'close_c': close, 'close_src': csrc, 'clv_c': close - ask if close is not None else None, 'won': res, 'shadow_pnl_usd': pnl, 'reason': rsn, 'reason_tags': tags, 'b2b': _b2b(p), 'passes': len(es), 'final': fin, 'graded_at': datetime.now().astimezone().isoformat(timespec='seconds')})
    try:
        rows += _weather_rows(A, bet_keys)
    except Exception:
        pass
    if write:
        pass_grading_LOG.parent.mkdir(exist_ok=True)
        tmp = pass_grading_LOG.with_suffix('.tmp')
        tmp.write_text(''.join((json.dumps(r, default=str) + '\n' for r in rows)), encoding='utf-8')
        os.replace(tmp, pass_grading_LOG)
    return rows

def pass_grading__load():
    try:
        return [json.loads(l) for l in open(pass_grading_LOG, encoding='utf-8') if l.strip()]
    except Exception:
        return []

def _agg(rs):
    g = [r for r in rs if r.get('status') == 'graded']
    w = sum((1 for r in g if r['won']))
    clv = [r['clv_c'] for r in g if r.get('clv_c') is not None]
    return {'n': len(g), 'won': w, 'lost': len(g) - w, 'win_rate': round(w / len(g), 3) if g else None, 'shadow_pnl_usd': round(sum((r['shadow_pnl_usd'] for r in g)), 2), 'avg_clv_c': round(sum(clv) / len(clv), 2) if clv else None, 'clv_toward_us': sum((1 for c in clv if c > 0)), 'clv_n': len(clv)}

def summary_text(rows=None):
    rs = rows if rows is not None else pass_grading__load()
    a = _agg(rs)
    if not a['n']:
        return 'Passes: none graded yet.'
    pos = [r for r in rs if r.get('status') == 'graded' and r['edge_after_fee_c'] > 0]
    pa = _agg(pos)
    out = [f'Passes that would have won {a['won']}, lost {a['lost']}; shadow P/L ${a['shadow_pnl_usd']:+.2f} at $1 each (after fees).']
    out.append(f'Only + edge passes: {pa['won']}-{pa['lost']}, ${pa['shadow_pnl_usd']:+.2f}.')
    if a['clv_n']:
        out.append(f'Price moved our way after passing {a['clv_toward_us']}/{a['clv_n']} (avg {a['avg_clv_c']:+.1f}c).')
    by = {}
    for r in rs:
        by.setdefault(r.get('reason'), []).append(r)
    out.append('By reason: ' + '; '.join((f'{k} {v['won']}-{v['lost']} ${v['shadow_pnl_usd']:+.2f}' for k, v in ((k, _agg(x)) for k, x in sorted(by.items(), key=lambda t: str(t[0]))) if v['n'])))
    return '\n'.join(out)

def _b2b(p):
    """True if either team is on a back-to-back (expectation.rest.<side>.back_to_back)."""
    try:
        r = (p.get('expectation') or {}).get('rest') or {}
        return any((bool((r.get(k) or {}).get('back_to_back')) for k in ('home', 'away')))
    except Exception:
        return False

def _flags(p):
    """Pass-reason flags a new packet already carries, to match against past passes."""
    f = []
    ls = str(p.get('lineup_status') or '').lower()
    if ls and ls != 'confirmed' or p.get('lineup_confirmed') is False:
        f.append('lineup_doubt')
    if p.get('data_conflicts'):
        f.append('sim_bias')
    gap = ((p.get('market') or {}).get('gap') or {}).get('kalshi_win_pp')
    if gap is not None and abs(gap) >= 10:
        f.append('sim_bias')
    return sorted(set(f))

def _wl(v):
    return '%d-%d $%+.2f' % (v['won'], v['lost'], v['shadow_pnl_usd'])

def _total_misses(sport):
    """Autopsies where sim total missed actual by >=15 pts (NBA) or >=2 goals (soccer)."""
    n = big = 0
    for f in PK.glob('line_bookie - autopsy_%s_*.json' % sport):
        d = _j(f) or {}
        sv = d.get('sim_vs_actual') or {}
        fin, sim = (sv.get('final') or {}, sv.get('sim') or {})
        try:
            act = fin['home'] + fin['away']
            if sport == 'nba':
                exp = sim['home_score']['mean'] + sim['away_score']['mean']
                thr = 15
            else:
                exp = sim['goals']['home'] + sim['goals']['away']
                thr = 2
        except Exception:
            continue
        n += 1
        big += abs(act - exp) >= thr
    return '%d/%d games sim total off by >=%s' % (big, n, '15 pts' if sport == 'nba' else '2 goals')

def _band(c):
    return None if c is None else int(c // 20) * 20

def history_block(packet):
    """Compact history for a new packet. Never raises."""
    try:
        rs = [r for r in pass_grading__load() if r.get('status') == 'graded']
        sport = (packet.get('game_key') or packet.get('sector') or '').split(':')[0]
        pr, ak = (_probs(packet), _asks(packet))
        c = [(pr[s] - ak[s][1] / 100, s) for s in ak if pr.get(s) is not None]
        edge, side = max(c) if c else (None, None)
        ask = ak[side][1] if side else None
        same = [r for r in rs if r['sport'] == sport]
        like = [r for r in same if _band(r['ask_c']) == _band(ask) and edge is not None and (abs(r['edge_c'] - edge * 100) <= 5)]
        blind = {}
        if sport == 'soccer':
            d = [r for r in same if r.get('final') and r['final']['home'] == r['final']['away']]
            blind['mls_draws'] = f'{len(d)} draws in {len(same)} graded passes'
        fav = [r for r in same if r['ask_c'] >= 70]
        blind['heavy_fav_ask70+'] = _agg(fav)
        if sport == 'nba':
            b = [r for r in same if r.get('b2b')]
            blind['back_to_back'] = _wl(_agg(b)) + ' on b2b passes' if b else 'this game is a b2b; no graded b2b passes yet' if _b2b(packet) else 'no b2b passes yet'
        blind['big_total_miss'] = _total_misses(sport)
        fl = _flags(packet)
        by_flag = {f: _wl(_agg([r for r in rs if f in (r.get('reason_tags') or [])])) for f in fl}
        bias = [r for r in rs if r['reason'] == 'sim_bias']
        return {'like_this': {'match': f'{sport} moneyline, ask band {_band(ask)}-{(_band(ask) or 0) + 19}c, edge +/-5c', **_agg(like)}, 'same_sport_passes': _agg(same), 'pass_clv_trend': {k: _agg(same)[k] for k in ('avg_clv_c', 'clv_toward_us', 'clv_n')}, 'sim_vs_all_books_when_flagged': _agg(bias), 'this_packet_flags': fl, 'past_passes_with_same_flags': by_flag, 'blind_spots': blind, **_extra_stats()}
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'}

def _extra_stats():
    """Actual BET win rate by type, lineup change rate, late-packet misses (from chair log + autopsies). Best-effort."""
    out = {'bet_win_rate_by_type': {}, 'lineup_change_rate': None, 'late_packet_misses': 0}
    try:
        lines = [json.loads(l) for l in open(CHAIR, encoding='utf-8') if l.strip()]
        upd = [e for e in lines if 'packet_update' in str(e.get('packet')) and re.search('lineup|XI|material change', e.get('story_notes') or '', re.I)]
        games = {e.get('game_key') for e in lines if e.get('decision') in ('PASS', 'BET') and re.match('^(nba|soccer):', e.get('game_key') or '')}
        out['lineup_change_rate'] = f'{len({e['game_key'] for e in upd})}/{len(games)} games re-simmed on lineup change'
        out['late_packet_misses'] = sum((1 for e in lines if e.get('decision') == 'EXPIRED' or re.search('too late|already (kicked|tipped|started)|after (kick|tip)', e.get('story_notes') or '', re.I)))
        for f in PK.glob('line_bookie - autopsy_*.json'):
            d = _j(f) or {}
            for t in d.get('tickets_graded') or []:
                if t.get('won') is None:
                    continue
                tk = (t.get('graded_legs') or [{}])[0].get('ticker') or ''
                typ = 'spread' if 'SPREAD' in tk else 'total' if 'TOTAL' in tk else 'moneyline' if 'GAME' in tk else 'weather' if 'HIGH' in tk else 'prop'
                b = out['bet_win_rate_by_type'].setdefault(typ, [0, 0])
                b[0 if t['won'] else 1] += 1
        out['bet_win_rate_by_type'] = {k: f'{w}-{l}' for k, (w, l) in out['bet_win_rate_by_type'].items()}
    except Exception:
        pass
    return out

def pass_grading_cli():
    if sys.argv[1:2] == ['summary']:
        print(summary_text())
    else:
        rows = pass_grading_grade()
        print(summary_text(rows))
        for r in rows:
            print(json.dumps({k: r.get(k) for k in ('game_key', 'status', 'side', 'ask_c', 'edge_c', 'clv_c', 'won', 'shadow_pnl_usd', 'reason')}))

# =============================================================================
# SECTION bookie_packet  (from bookie_packet.py)
# =============================================================================
"""bookie_packet.py - adds Kalshi odds to every line of a sports game packet (2026-10-26). Spec: AGENT_INTERFACE.md.

attach(pkg, lane, home_name, away_name, box_keys) - mutates pkg:
  pkg["id"], pkg["decision"] = None, pkg["decision_owner"] = "agent"   (the bookie never picks)
  pkg["kalshi"]  = bookie_odds.game_lines(...)  (winner / spread / total / team_total / extra / combo_collection)
  every box row gets row["kalshi"] = {stat: [{line, ticker, yes_bid, yes_ask, ...}] or None}
  pkg["order_intake"] = folder the agent writes order requests to
Never raises: on any error pkg["kalshi"] = {"error": ...} and the packet still goes out."""
import sys
import uuid
from pathlib import Path
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

def bookie_packet__rows(pkg, keys):
    for k in keys:
        cur = pkg
        for part in k.split('.'):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if isinstance(cur, list):
            for r in cur:
                if isinstance(r, dict) and r.get('name'):
                    yield r

def attach(pkg, lane, home_name, away_name, box_keys):
    pkg.setdefault('id', f'lb-{lane}-{uuid.uuid4().hex[:10]}')
    pkg['decision'] = None
    pkg['decision_owner'] = 'agent'
    try:
        pkg['order_intake'] = str(P.comms_orders)
        pkg['receipts'] = str(P.comms_relay)
        pass
        names = sorted({r['name'] for r in bookie_packet__rows(pkg, box_keys)})
        odds_lane = lane_for(lane, pkg.get('comp')) if lane != 'nba' else lane
        pkg['odds_lane'] = odds_lane
        day = pkg.get('date') or str(pkg.get('kickoff_et') or '')[:10] or (pkg.get('game') or {}).get('date') or None
        k = game_lines(odds_lane, home_name, away_name, date_iso=day, box_players=names)
        players = k.pop('players', {})
        pkg['kalshi'] = k
        for r in bookie_packet__rows(pkg, box_keys):
            r['kalshi'] = players.get(r['name'])
        _sim_p(pkg, k, players, home_name, away_name)
        if lane == 'nba':
            _conflicts(pkg, k, players)
    except Exception as e:
        pkg['kalshi'] = {'error': f'{type(e).__name__}: {e}'}
    if lane == 'nba':
        try:
            pass
            stack_nba(pkg, home_name, away_name)
        except Exception as e:
            pkg['stack_error'] = f'{type(e).__name__}: {e}'
        try:
            pass
            pkg['your_history'] = history_block(pkg)
        except Exception as e:
            pkg['your_history'] = {'error': f'{type(e).__name__}: {e}'}
    return pkg

def _sim_p(pkg, k, players, home_name, away_name):
    """2026-10-26: put the sim's own YES probability (sim_p) on every Kalshi line. This is a sim summary, not a pick."""
    try:
        pass
        data = combo_price_load(home_name, away_name)
        ab = k.get('kalshi_abbr') or {}
        if not data or not ab:
            k['sim_p_note'] = 'no per-run sim samples for this game' if not data else 'teams not identified'
            return
        k['sim_p_source'] = data['src']
        if not data.get('players') and 'score_pairs' not in pkg:
            pkg['sim_score_dist'] = {f'{h}-{a}': w for h, a, w in data['pairs']}
        lines = [x for key in ('game_winner', 'spread', 'total', 'team_total') for x in k.get(key) or []]
        lines += [x for v in (k.get('extra') or {}).values() if isinstance(v, list) for x in v if isinstance(x, dict)]
        lines += [x for st in players.values() if st for v in st.values() if v for x in v]
        for x in lines:
            tk = x.get('ticker') or ''
            if '-' not in tk or 'sim_p' in x:
                continue
            m = {'floor_strike': x.get('strike'), 'yes_sub_title': x.get('side_label') or x.get('label')}
            x['sim_p'] = p_yes(tk.split('-')[0], tk.rsplit('-', 1)[-1], m, ab, data)
            x['probability_layer'] = 'raw_mc'
    except Exception as e:
        k['sim_p_note'] = f'{type(e).__name__}: {e}'

def _conflicts(pkg, k, players):
    """2026-10-26: sim availability vs the live injury report vs Kalshi's live props -> pkg['data_conflicts'].
    A conflict means: re-check before betting anything in this game (pass reason: model bias / data conflict)."""
    out = []
    benign = []
    try:
        sys.path.insert(0, str(ROOT / 'basketball' / 'micro'))
        import injury_sync as IS
        pass
        live = {}
        for side in ('home', 'away'):
            folder = (pkg.get('game') or {}).get(side)
            live.update({IS.norm(n): dict(v, team=side) for n, v in IS.team_live(folder).items()} if folder else {})
        props = {}
        for x in (k.get('extra') or {}).get('unmatched_players') or []:
            props.setdefault(bookie_odds_norm((x.get('label') or '').split(':')[0]), 0)
            props[bookie_odds_norm((x.get('label') or '').split(':')[0])] += 1
        sim_out = [o for side in ('home', 'away') for o in ((pkg.get('expectation') or {}).get('injuries_out') or {}).get(side) or []]
        for o in sim_out:
            n = IS.norm(o.get('name'))
            st = (live.get(n) or {}).get('status')
            if st and st.lower() == 'out':
                if props.get(n):
                    benign.append({'player': o.get('name'), 'live_status': st, 'kalshi_live_props': props.get(n, 0), 'why': 'sim + live report agree out; Kalshi props still listed (void if DNP)'})
            elif props.get(n) or st:
                out.append({'player': o.get('name'), 'sim': 'out', 'live_status': st or 'not on report', 'kalshi_live_props': props.get(n, 0), 'why': 'sim has him out but the live report / Kalshi say he may play'})
        for r in (pkg.get('box_home') or []) + (pkg.get('box_away') or []):
            st = (live.get(IS.norm(r.get('name'))) or {}).get('status')
            if st and st.lower() == 'out' and ((r.get('min') or 0) > 5):
                out.append({'player': r['name'], 'sim': f'plays {r.get('min')} min', 'live_status': st, 'why': 'live report has him out but the sim plays him'})
        pkg['injury_check'] = {'fetched_at': IS.fetch().get('fetched_at'), 'source': 'ESPN injury report'}
    except Exception as e:
        pkg['injury_check'] = {'error': f'{type(e).__name__}: {e}'}
    pkg['data_conflicts'] = out
    if benign:
        pkg['data_conflicts_benign'] = benign

# =============================================================================
# SECTION injury_prone  (from sub_bots/injury_prone.py)
# =============================================================================
"""injury_prone.py - Line Bookie injury-prone tracker (2026-10-30).
Flag + risk note only, NOT a fixed rule, except the MANUAL block list (The owner's personal list): block-listed
players are excluded from combo legs and flagged on any prop.
Score (0-10, adaptive to recent history): days seen on the live ESPN injury feed in the last 30 days
(+1 per distinct day, max 6) + soft-tissue (hamstring/calf/groin/adductor/quad/achilles/strain) entries (+1.5 each, max 4)
+ current status (Out +2, Day-To-Day/Questionable +1). Tier: >=6 high, >=3 elevated, else low.
State: state\\injury_prone.json {block_list:{name:{why,added}}, history:{norm_name:{days:{date:{status,short,soft}}}}, updated}
CLI:
  python injury_prone.py update            ingest the cached live injury feed (read-only feed, writes state only)
  python injury_prone.py check NAME [...]   score + flags for players
  python injury_prone.py block NAME --why ".."   add to manual block list
  python injury_prone.py list               block list + high/elevated players
"""
import json, os, re, sys, datetime as dt
from pathlib import Path
injury_prone_ST = ROOT / 'state' / 'injury_prone.json'
SOFT = re.compile('hamstring|calf|groin|adductor|quad|achilles|strain|soft.tissue', re.I)
injury_prone_SEED = {'Mitchell Robinson': {'why': 'The owner personal block list (injury-prone, 2026-10-30)', 'added': '2026-10-30'}}

def injury_prone_norm(s):
    return re.sub('[^a-z]', '', (s or '').lower().replace('jr.', '').replace(' jr', ''))

def injury_prone_load():
    try:
        s = json.loads(injury_prone_ST.read_text(encoding='utf-8'))
    except Exception:
        s = {}
    s.setdefault('block_list', {})
    s.setdefault('history', {})
    for k, v in injury_prone_SEED.items():
        s['block_list'].setdefault(k, v)
    return s

def injury_prone_save(s):
    s['updated'] = dt.datetime.now().astimezone().isoformat(timespec='seconds')
    tmp = injury_prone_ST.with_suffix('.tmp')
    tmp.write_text(json.dumps(s, indent=1), encoding='utf-8')
    os.replace(tmp, injury_prone_ST)

def _feed():
    sys.path.insert(0, str(ROOT / 'basketball' / 'micro'))
    import injury_sync as IS
    return IS.fetch(ttl=60)

def update(s=None, feed=None):
    s = s or injury_prone_load()
    feed = feed or _feed()
    day = (feed.get('fetched_at') or dt.datetime.now().isoformat())[:10]
    n = 0
    for team, pl in (feed.get('teams') or {}).items():
        for name, v in pl.items():
            if str(v.get('status') or '').strip().lower() in ('', 'null', 'none', 'available', 'active', 'probable'):
                continue
            h = s['history'].setdefault(injury_prone_norm(name), {'name': name, 'team': team, 'days': {}})
            h['team'] = team
            h['days'][day] = {'status': v.get('status'), 'short': (v.get('short') or '')[:200], 'soft': bool(SOFT.search(v.get('short') or ''))}
            n += 1
    s['last_feed_day'] = day
    injury_prone_save(s)
    return n

def score(name, s=None, live=None):
    s = s or injury_prone_load()
    k = injury_prone_norm(name)
    blocked = next((b for b in s['block_list'] if injury_prone_norm(b) == k), None)
    h = s['history'].get(k) or {}
    cut = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    days = {d: v for d, v in (h.get('days') or {}).items() if d >= cut}
    soft = sum((1 for v in days.values() if v.get('soft')))
    last_feed = s.get('last_feed_day') or dt.date.today().isoformat()
    cur = (live or {}).get('status') if live else days[max(days)]['status'] if days and max(days) >= last_feed else None
    sc = min(6, len(days)) + min(4, 1.5 * soft) + (2 if (cur or '').lower() == 'out' else 1 if cur else 0)
    try:
        pass
        g = get(name) or {}
        if 'injury_prone_star_potential' in (g.get('tags') or []):
            sc = max(sc, 3)
    except Exception:
        pass
    sc = round(min(10, sc), 1)
    tier = 'blocked' if blocked else 'high' if sc >= 6 else 'elevated' if sc >= 3 else 'low'
    note = []
    if blocked:
        note.append(f'BLOCK LIST: {s['block_list'][blocked]['why']} -> no combo legs; flag any prop')
    if tier in ('high', 'elevated'):
        note.append(f'injury-prone {tier} ({len(days)} days on report/30d, {soft} soft-tissue); size down or pass, not a rule')
    return {'player': name, 'score': sc, 'tier': tier, 'blocked': bool(blocked), 'days_30': len(days), 'soft_tissue': soft, 'current': cur, 'note': '; '.join(note)}

def pkg_flags(names):
    """For packets/pre-bet review: flags for any player that is blocked or elevated+."""
    s = injury_prone_load()
    out = [score(n, s) for n in names]
    return [o for o in out if o['tier'] != 'low']

def injury_prone_cli():
    a = sys.argv[1:]
    cmd = a[0] if a else 'list'
    if cmd in ('-h', '--help', 'help'):
        print(__doc__)
        sys.exit(0)
    s = injury_prone_load()
    if cmd == 'update':
        print(json.dumps({'ingested': update(s)}))
    elif cmd == 'check':
        print(json.dumps([score(n, s) for n in a[1:]], indent=1))
    elif cmd == 'block':
        why = a[a.index('--why') + 1] if '--why' in a else 'The owner block list'
        nm = ' '.join((x for x in a[1:a.index('--why')] if x)) if '--why' in a else ' '.join(a[1:])
        s['block_list'][nm] = {'why': why, 'added': dt.date.today().isoformat()}
        injury_prone_save(s)
        print(f'blocked {nm}')
    else:
        print(json.dumps({'block_list': s['block_list'], 'flagged': [score(v['name'], s) for v in s['history'].values() if score(v['name'], s)['tier'] != 'low']}, indent=1))

# =============================================================================
# SECTION player_tags  (from sub_bots/player_tags.py)
# =============================================================================
"""player_tags.py - The owner's qualitative player tags (2026-10-30). Inform shading/skips in the pre-bet review, outcome-graded
like learn rules (via learn.py tag with rule id 'tag:<tag>'), NEVER override sim edge / adaptive bar / risk limits.
State: state\\player_tags.json {players:{name:{tags:[..], said_as, verify, team, notes, src}}}
Injury link: tags never_bet / block_list / injury_prone_star_potential are mirrored into injury_prone.py's block list
(never_bet, block_list) or read by injury_prone.score (injury_prone_star_potential -> elevated floor).
CLI: python player_tags.py set "Name" tag1,tag2 [--team T] [--said "as said"] [--verify] [--note ".."]
     python player_tags.py get "Name" [...] | list | sync
"""
import json, os, re, sys, datetime as dt
from pathlib import Path
player_tags_ST = ROOT / 'state' / 'player_tags.json'
KNOWN = ['unorthodox', 'same_type_as', 'injury_prone_star_potential', 'can_explode_cant_carry', 'streaky', 'pass_first', 'inconsistent', 'never_bet', 'block_list', 'unfamiliar', 'elite_defender', 'good_threes', 'role_changed', 'focal_point_doubled', 'not_score_first', 'possible_star', 'distributor_team', 'health_managed', 'reduced_role', 'wild_card']
player_tags_SKIP = {'never_bet', 'block_list', 'unfamiliar'}
SHADE = {'inconsistent', 'streaky', 'can_explode_cant_carry', 'unorthodox', 'reduced_role', 'health_managed', 'wild_card'}

def player_tags_norm(s):
    return re.sub('[^a-z]', '', (s or '').lower())

def player_tags_load():
    try:
        return json.loads(player_tags_ST.read_text(encoding='utf-8'))
    except Exception:
        return {'players': {}}

def player_tags_save(s):
    s['updated'] = dt.datetime.now().astimezone().isoformat(timespec='seconds')
    t = player_tags_ST.with_suffix('.tmp')
    t.write_text(json.dumps(s, indent=1), encoding='utf-8')
    os.replace(t, player_tags_ST)

def set_tags(name, tags, team=None, said=None, verify=False, note=None, src='owner_said 2026-10-30', s=None):
    s = s or player_tags_load()
    p = s['players'].setdefault(name, {'tags': []})
    for t in tags:
        if t and t not in p['tags']:
            p['tags'].append(t)
    if team:
        p['team'] = team
    if said:
        p['said_as'] = said
    if verify:
        p['verify'] = True
    if note:
        p['notes'] = (p.get('notes', '') + ' | ' + note).strip(' |')
    p['src'] = src
    return s
ARCH = ('talented', 'skillful', 'transitioning')

def set_arch(name, kind, scope=None, note=None, s=None):
    """archetype axis: {type, scope (e.g. shooting), note}. Open for expansion; grade picks with learn.py tag --rules arch:<type>."""
    s = s or player_tags_load()
    p = s['players'].setdefault(name, {'tags': []})
    p['archetype'] = {'type': kind, 'scope': scope, 'note': note}
    return s

def get(name, s=None):
    s = s or player_tags_load()
    k = player_tags_norm(name)
    for n, p in s['players'].items():
        if player_tags_norm(n) == k or player_tags_norm(p.get('said_as')) == k:
            t = p['tags']
            base = [x.split(':')[0] for x in t]
            adv = 'SKIP (' + ','.join(sorted(player_tags_SKIP & set(base))) + ')' if player_tags_SKIP & set(base) else 'shade harder (' + ','.join(sorted(SHADE & set(base))) + ')' if SHADE & set(base) else 'info'
            return {'player': n, 'tags': t, 'archetype': p.get('archetype'), 'advice': adv, 'verify': p.get('verify', False), 'notes': p.get('notes')}
    return None

def flags(names):
    s = player_tags_load()
    return [g for g in (get(n, s) for n in names) if g]

def sync():
    """Mirror never_bet/block_list tags into injury_prone's manual block list."""
    pass
    s = player_tags_load()
    ip = injury_prone_load()
    n = 0
    for name, p in s['players'].items():
        if {'never_bet', 'block_list'} & set(p['tags']) and name not in ip['block_list']:
            ip['block_list'][name] = {'why': 'player_tags: ' + ','.join(p['tags']), 'added': dt.date.today().isoformat()}
            n += 1
    injury_prone_save(ip)
    return n

def player_tags_cli():
    a = sys.argv[1:]
    c = a[0] if a else 'list'
    if c in ('-h', '--help', 'help'):
        print(__doc__)
        sys.exit(0)

    def opt(k, d=None):
        return a[a.index(k) + 1] if k in a else d
    if c == 'set':
        s = set_tags(a[1], a[2].split(','), opt('--team'), opt('--said'), '--verify' in a, opt('--note'))
        player_tags_save(s)
        print(json.dumps(get(a[1], s)))
    elif c == 'arch':
        s = set_arch(a[1], a[2], opt('--scope'), opt('--note'))
        player_tags_save(s)
        print(json.dumps(get(a[1], s)))
    elif c == 'get':
        print(json.dumps([get(n) for n in a[1:]], indent=1))
    elif c == 'sync':
        print(json.dumps({'added_to_block_list': sync()}))
    else:
        print(json.dumps(player_tags_load(), indent=1))

# =============================================================================
# SECTION bet_card  (from sub_bots/bet_card.py)
# =============================================================================
"""bet_card.py - 'bet sent' ticket card (single or multi-leg parlay) in the Line Bookie card style.
    python bet_card.py <receipt_or_ticket.json> [out.png]
Ticket json: {id, legs:[{game, market, side, price_c}], count, price_c (combined), stake_usd, status, why}
Built 2026-10-27 for the live test night; outputs to logs\\bet_cards\\."""
import json, os, sys
from datetime import datetime
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
OUT = ROOT / 'logs' / 'bet_cards'
WIND = 'C:\\Windows\\Fonts'
BG = (10, 12, 16)
PANEL = (18, 22, 28)
LINE = (46, 52, 62)
WHITE = (246, 247, 249)
MUTED = (156, 164, 176)
GOLD = (226, 192, 118)
GREEN = (88, 200, 140)
RED = (230, 96, 96)

def F(sz, bold=False):
    for n in ('segoeuib.ttf', 'arialbd.ttf') if bold else ('segoeui.ttf', 'arial.ttf'):
        try:
            return ImageFont.truetype(os.path.join(WIND, n), sz)
        except OSError:
            pass
    try:                                            # any OS: the bundled font (assets/fonts)
        return ImageFont.truetype(str(ROOT / 'assets' / 'fonts' / ('BarlowCondensed-Bold.ttf' if bold else 'BarlowCondensed-Medium.ttf')), sz)
    except OSError:
        pass
    try:
        return ImageFont.load_default(sz)
    except TypeError:
        return ImageFont.load_default()

def render(t, out=None):
    legs = t.get('legs') or []
    parlay = len(legs) > 1
    W = 900
    H = 330 + 96 * len(legs) + (60 if t.get('why') else 0)
    im = Image.new('RGB', (W, H), BG)
    d = ImageDraw.Draw(im)
    d.text((40, 32), 'LINE BOOKIE', font=F(22, True), fill=GOLD)
    d.text((W - 40, 32), ('PARLAY ' if parlay else '') + 'BET SENT', font=F(22, True), fill=WHITE, anchor='ra')
    d.text((40, 66), t.get('when') or datetime.now().strftime('%b %d, %Y  %I:%M %p ET'), font=F(18), fill=MUTED)
    y = 110
    for i, l in enumerate(legs):
        d.rounded_rectangle((32, y, W - 32, y + 84), 12, fill=PANEL, outline=LINE)
        d.text((52, y + 12), (f'LEG {i + 1}  ' if parlay else '') + str(l.get('game', '')), font=F(18, True), fill=MUTED)
        d.text((52, y + 42), f'{l.get('market', '')}  -  {str(l.get('side', '')).upper()}', font=F(24, True), fill=WHITE)
        if l.get('price_c') is not None:
            d.text((W - 52, y + 42), f'{l['price_c']}c', font=F(24, True), fill=GOLD, anchor='ra')
        y += 96
    n = float(t.get('count') or 0)
    pc = t.get('price_c')
    stake = t.get('stake_usd') if t.get('stake_usd') is not None else n * (pc or 0) / 100
    payout = n * 1.0
    d.line((32, y + 6, W - 32, y + 6), fill=LINE, width=2)
    y += 24
    cols = [('PRICE' if not parlay else 'COMBINED', f'{pc}c' if pc is not None else '-'), ('CONTRACTS', f'{n:g}'), ('STAKE', f'${stake:.2f}'), ('PAYS', f'${payout:.2f}'), ('STATUS', str(t.get('status', '')).upper())]
    cw = (W - 64) / len(cols)
    for j, (k, v) in enumerate(cols):
        x = 32 + cw * j + cw / 2
        d.text((x, y), k, font=F(16, True), fill=MUTED, anchor='ma')
        c = GREEN if k == 'STATUS' and v in ('FILLED', 'WON') else RED if k == 'STATUS' and v in ('LOST', 'CANCELED', 'ERROR') else WHITE
        d.text((x, y + 26), v, font=F(28, True), fill=c, anchor='ma')
    y += 84
    if t.get('why'):
        d.text((40, y), str(t['why'])[:110], font=F(16), fill=MUTED)
    d.text((W / 2, H - 28), f'id {t.get('id', '')}', font=F(14), fill=LINE, anchor='ma')
    kind = 'receipt_sheet' if str(t.get('status') or '').upper() in ('FILLED', 'PARTIAL', 'RESTING', 'SENT', 'WON', 'LOST', 'CANCELED', 'ERROR') else 'proposal_sheet'
    if out:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
    else:
        out = cards_path(t, kind)
    im.save(out)
    cards_record(out, t, kind)
    return str(out)

_MON = {m: i for i, m in enumerate(('JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'), 1)}

def cards_game(t):
    """(YYYYMMDD, 'AWAY_at_HOME' | 'MULTI_GAME') for a ticket/receipt; legs' 'game' text first, then the ticker date."""
    games, day = [], None
    for l in t.get('legs') or []:
        m = re.search('([A-Z]{2,4})\\s*(?:@|_at_|\\bat\\b|vs\\.?)\\s*([A-Z]{2,4})', str(l.get('game') or ''))
        if m:
            games.append(f'{m.group(1)}_at_{m.group(2)}')
        d = re.search('-(\\d\\d)([A-Z]{3})(\\d\\d)', str(l.get('ticker') or ''))
        if d and not day and d.group(2) in _MON:
            day = f'20{d.group(1)}{_MON[d.group(2)]:02d}{d.group(3)}'
    g = set(games)
    return (day or datetime.now().strftime('%Y%m%d'), games[0] if len(g) == 1 else 'MULTI_GAME' if g else 'UNKNOWN_GAME')

def _cards_root():
    return Path(os.environ.get('LB_CARDS_ROOT') or os.environ.get('LB_ROOT') or ROOT)

def cards_path(t, kind):
    """2026-11-12 owner: proposal/receipt sheets -> logs\\cards\\<YYYYMMDD>\\<AWAY>_at_<HOME>\\<kind>_<HHMMSS>.png."""
    day, game = cards_game(t)
    d = _cards_root() / 'logs' / 'cards' / day / game
    d.mkdir(parents=True, exist_ok=True)
    base = f'{kind}_{datetime.now():%H%M%S}'
    p, i = d / f'{base}.png', 2
    while p.exists():
        p, i = d / f'{base}_{i}.png', i + 1
    return p

def cards_record(path, t, kind):
    """One logs\\cards.jsonl line per saved card (game, kind, path, packet time). Never raises."""
    try:
        f = _cards_root() / 'logs' / 'cards.jsonl'
        f.parent.mkdir(parents=True, exist_ok=True)
        row = {'at': datetime.now().astimezone().isoformat(timespec='seconds'), 'game': cards_game(t)[1], 'kind': kind, 'path': str(path), 'packet_time': t.get('packet_time') or t.get('packet_made_at'), 'id': t.get('id')}
        with open(f, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(row, default=str) + '\n')
    except Exception:
        pass

def bet_card_cli():
    t = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8-sig'))
    print(render(t, sys.argv[2] if len(sys.argv) > 2 else None))

# =============================================================================
# SECTION slips  (from sub_bots/slips.py)
# =============================================================================
"""slips.py - The owner's real sportsbook slips (FanDuel etc.) as learn-mode STYLE REFERENCES (2026-10-30). Never orders.
State: state\\owner_slips.json. Grading pulls ESPN NBA box scores for the slip date.
  python slips.py list | grade [slip_id] | diff        (diff = slip legs vs betting-dna v1.0 rules)
"""
import json, os, re, sys, unicodedata, urllib.request as U
from pathlib import Path
slips_ST = ROOT / 'state' / 'owner_slips.json'

def nk(s):
    t = unicodedata.normalize('NFKD', s or '')
    t = ''.join((c for c in t if not unicodedata.combining(c))).lower()
    return re.sub('[^a-z]', '', t.replace(' jr', ''))

def L(game, player, stat, line, side='over', note=None):
    return {'game': game, 'player': player, 'stat': stat, 'line': line, 'side': side, 'note': note, 'result': None, 'actual': None}

def ML(game, team):
    return {'game': game, 'player': None, 'stat': 'ml', 'team': team, 'line': None, 'side': 'win', 'result': None, 'actual': None}
slips_SEED = {'slips': [{'id': 'fd_20261030_1', 'book': 'FanDuel', 'date': '2026-10-30', 'type': 'SGP+ 24 legs', 'stake': 3.0, 'to_win': 385.21, 'decimal_odds': 129.4, 'used': True, 'note': 'one HOU@DAL leg not visible on the video', 'legs': [L('NYK@PHI', 'LeBron James', 'pts', 12), L('NYK@PHI', 'LeBron James', 'reb', 5), L('NYK@PHI', 'LeBron James', 'ast', 6), L('NYK@PHI', 'Joel Embiid', 'pts', 15), L('NYK@PHI', 'Joel Embiid', 'reb', 6), L('NYK@PHI', 'Tyrese Maxey', 'pts', 18), L('NYK@PHI', 'Tyrese Maxey', '3pm', 2), L('NYK@PHI', 'Jalen Brunson', 'pts', 19), L('NYK@PHI', 'Jalen Brunson', '3pm', 2), L('NYK@PHI', 'Karl-Anthony Towns', 'pts', 12), L('NYK@PHI', 'Karl-Anthony Towns', 'reb', 8), L('CHI@BOS', 'Jayson Tatum', 'pts', 27.5, 'under'), L('CHI@BOS', 'Jayson Tatum', 'ast', 4), L('CHI@BOS', 'Paul George', 'pts', 14), L('CHI@BOS', 'Derrick White', '3pm', 2), ML('CHI@BOS', 'BOS'), L('HOU@DAL', 'Cooper Flagg', 'pts', 15), L('HOU@DAL', 'Kyrie Irving', 'pts', 15), L('HOU@DAL', 'Kevin Durant', '3pm', 2), L('HOU@DAL', 'Kevin Durant', 'reb', 4), L('HOU@DAL', 'Alperen Sengun', 'reb', 6, note='questionable at slip time'), ML('HOU@DAL', 'HOU'), {'game': 'HOU@DAL', 'player': None, 'stat': 'unknown', 'line': None, 'side': None, 'note': 'not visible', 'result': None, 'actual': None}, ML('DET@BKN', 'DET')]}, {'id': 'fd_20261030_2', 'book': 'FanDuel', 'date': '2026-10-30', 'type': 'SGP+ 25 legs', 'stake': None, 'decimal_odds': 1268.59, 'used': False, 'note': 'no stake entered; 25 legs listed by the owner, 21 itemised here', 'legs': [ML('LAC@MIN', 'MIN'), L('LAC@MIN', 'LaMelo Ball', 'pts', 21), L('LAC@MIN', 'LaMelo Ball', '3pm', 3), L('LAC@MIN', 'LaMelo Ball', 'ast', 6), L('LAC@MIN', 'Rudy Gobert', 'pts', 10), L('LAC@MIN', 'Rudy Gobert', 'reb', 10), L('LAC@MIN', 'Jaden McDaniels', 'pts', 15), L('LAC@MIN', 'Jaden McDaniels', 'reb', 4), L('LAC@MIN', 'Jonathan Kuminga', 'pts', 10), ML('IND@MIA', 'MIA'), L('IND@MIA', 'Giannis Antetokounmpo', 'pts', 30), L('IND@MIA', 'Giannis Antetokounmpo', 'reb', 6), L('IND@MIA', 'Pascal Siakam', 'pts', 15), L('IND@MIA', 'Pascal Siakam', 'reb', 4), L('IND@MIA', 'Bam Adebayo', 'pts', 10), L('IND@MIA', 'Andrew Wiggins', 'pts', 10), L('IND@MIA', 'Klay Thompson', '3pm', 2), L('IND@MIA', 'Davion Mitchell', 'ast', 4), L('LAL@GSW', 'Yaxel Lendeborg', 'pts', 20), L('LAL@GSW', 'Yaxel Lendeborg', '3pm', 2), L('LAL@GSW', 'Stephen Curry', 'pts', 25), L('LAL@GSW', 'Stephen Curry', '3pm', 3), L('LAL@GSW', 'Luka Doncic', 'pts', 34.5, 'under'), L('LAL@GSW', 'Austin Reaves', '3pm', 1)]}]}

def slips_load():
    try:
        return json.loads(slips_ST.read_text(encoding='utf-8'))
    except Exception:
        return slips_SEED

def slips_save(s):
    t = slips_ST.with_suffix('.tmp')
    t.write_text(json.dumps(s, indent=1), encoding='utf-8')
    os.replace(t, slips_ST)

def slips__get(u):
    return json.load(U.urlopen(U.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=20))
KEY = {'pts': 'PTS', 'reb': 'REB', 'ast': 'AST', '3pm': '3PT'}

def boxes(date):
    sb = slips__get(f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={date.replace('-', '')}')
    P, W = ({}, {})
    for ev in sb.get('events', []):
        c = ev['competitions'][0]
        if not c['status']['type'].get('completed'):
            continue
        for t in c['competitors']:
            W[t['team']['abbreviation']] = bool(t.get('winner'))
        sm = slips__get(f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={ev['id']}')
        for tm in sm.get('boxscore', {}).get('players', []):
            for st in tm.get('statistics', []):
                lab = st.get('labels') or []
                for a in st.get('athletes', []):
                    v = dict(zip(lab, a.get('stats') or []))
                    P[nk(a['athlete']['displayName'])] = v
    return (P, W)

def slips__num(v, k):
    if v is None:
        return None
    x = v.get(k)
    if x is None:
        return None
    if k == '3PT':
        x = str(x).split('-')[0]
    try:
        return float(x)
    except ValueError:
        return None
TA = {'NYK': 'NY', 'GSW': 'GS', 'NOP': 'NO', 'SAS': 'SA', 'UTA': 'UTAH', 'WAS': 'WSH'}

def slips_grade(sid=None):
    s = slips_load()
    out = []
    for sl in s['slips']:
        if sid and sl['id'] != sid:
            continue
        P, W = boxes(sl['date'])
        for g in sl['legs']:
            if g['stat'] == 'ml':
                t = TA.get(g['team'], g['team'])
                if t in W:
                    g['result'] = 'won' if W[t] else 'lost'
            elif g['stat'] in KEY and g['player']:
                a = slips__num(P.get(nk(g['player'])), KEY[g['stat']])
                if a is None:
                    if P:
                        g['result'] = 'void/dnp?'
                    continue
                g['actual'] = a
                g['result'] = 'won' if (a >= g['line'] if g['side'] == 'over' else a < g['line']) else 'lost'
        r = [g['result'] for g in sl['legs']]
        sl['graded'] = {'won': r.count('won'), 'lost': r.count('lost'), 'open': sum((1 for x in r if x is None))}
        out.append({sl['id']: sl['graded']})
    slips_save(s)
    return out

def slips_cli():
    a = sys.argv[1:]
    c = a[0] if a else 'list'
    if c == 'grade':
        print(json.dumps(slips_grade(a[1] if len(a) > 1 else None)))
    else:
        s = slips_load()
        slips_save(s)
        print(json.dumps([{k: sl.get(k) for k in ('id', 'type', 'stake', 'decimal_odds', 'used', 'graded')} | {'legs': len(sl['legs'])} for sl in s['slips']], indent=1))

# =============================================================================
# SECTION odds_api  (from sub_bots/odds_api.py)
# =============================================================================
"""odds_api.py - The Odds API (bots\\.env THEODDSAPI_KEY) -> multi-book game lines for a packet (2026-10-26).
Quota-safe: ONE call per sport (all games, h2h+spreads+totals, us region = 3 credits) cached logs\\odds_api\\<sport>.json for
odds_api_cache_min (default 60). Stops below odds_api_min_remaining (default 60) credits. No props (credit cost). Never prints the key."""
import json, os, time
from datetime import datetime
from pathlib import Path
import httpx
odds_api_CACHE = ROOT / 'logs' / 'odds_api'
SPORT = {'nba': 'basketball_nba', 'epl': 'soccer_epl', 'la_liga': 'soccer_spain_la_liga', 'bundesliga': 'soccer_germany_bundesliga', 'ligue_1': 'soccer_france_ligue_one', 'mls': 'soccer_usa_mls', 'serie_a': 'soccer_italy_serie_a'}

def odds_api__key():
    try:
        for ln in (ROOT.parent / '.env').read_text(encoding='utf-8').splitlines():
            if ln.strip().startswith('THEODDSAPI_KEY='):
                return ln.split('=', 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return os.getenv('THEODDSAPI_KEY', '')

def odds_api__tun():
    try:
        pass
        return slate_tunables()
    except Exception:
        return {}

def fetch(sport):
    t = odds_api__tun()
    ttl = int(t.get('odds_api_cache_min') or 60) * 60
    floor = int(t.get('odds_api_min_remaining') or 60)
    odds_api_CACHE.mkdir(parents=True, exist_ok=True)
    f = odds_api_CACHE / f'{sport}.json'
    try:
        c = json.loads(f.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        c = {}
    if c.get('at') and time.time() - c['at'] < ttl:
        return c
    if c.get('remaining') is not None and int(c['remaining']) < floor:
        return dict(c, note=f'quota floor {floor} reached: using cache')
    k = odds_api__key()
    if not k:
        return dict(c, note='no THEODDSAPI_KEY')
    r = httpx.get(f'https://api.the-odds-api.com/v4/sports/{sport}/odds', timeout=20, params={'apiKey': k, 'regions': 'us', 'markets': 'h2h,spreads,totals', 'oddsFormat': 'decimal'})
    if r.status_code != 200:
        return dict(c, note=f'http {r.status_code}')
    c = {'at': time.time(), 'fetched': datetime.now().isoformat(timespec='seconds'), 'remaining': r.headers.get('x-requests-remaining'), 'used': r.headers.get('x-requests-used'), 'events': r.json()}
    tmp = f.with_suffix('.tmp')
    tmp.write_text(json.dumps(c), encoding='utf-8')
    os.replace(tmp, f)
    return c

def odds_api__nv(prices):
    inv = {k: 1 / v for k, v in prices.items() if v}
    s = sum(inv.values())
    return {k: round(v / s, 4) for k, v in inv.items()} if s else {}
NAME_FIX = {'los angeles': 'LA Galaxy', 'la galaxy': 'LA Galaxy', 'lafc': 'Los Angeles FC', 'nyc fc': 'New York City FC'}

def _last(n):
    w = str(n or '').lower().split()
    k = [x for x in w if x not in ('fc', 'sc', 'cf', 'afc')] or w
    return k[-1:] or ['']

def game(g):
    sport = SPORT.get('nba' if g.get('lane') == 'nba' else g.get('league'))
    if not sport:
        return {'note': 'league not covered'}
    c = fetch(sport)
    hn, an = ((g.get('home_name') or g.get('home') or '').replace('_', ' '), (g.get('away_name') or g.get('away') or '').replace('_', ' '))
    hn, an = (NAME_FIX.get(hn.lower().strip(), hn), NAME_FIX.get(an.lower().strip(), an))
    day = str(g.get('tip') or g.get('date') or g.get('kickoff_et') or '')[:10]

    def _near(e):
        if not day:
            return True
        try:
            ct = datetime.fromisoformat(str(e.get('commence_time')).replace('Z', '+00:00')).astimezone()
            return abs((ct.date() - datetime.strptime(day, '%Y-%m-%d').date()).days) <= 1
        except (ValueError, TypeError):
            return True
    ev = next((e for e in c.get('events') or [] if _last(hn)[0] in e.get('home_team', '').lower() and _last(an)[0] in e.get('away_team', '').lower() and _near(e)), None)
    out = {'source': 'the-odds-api.com (us books)', 'fetched': c.get('fetched'), 'quota_remaining': c.get('remaining'), 'note': c.get('note')}
    if not ev:
        out['note'] = (out.get('note') or '') + ' no matching event'
        return out
    H, A = (ev['home_team'], ev['away_team'])
    books = {}
    for b in ev.get('bookmakers') or []:
        row = {}
        for m in b.get('markets') or []:
            oc = {o['name']: o for o in m.get('outcomes') or []}
            if m['key'] == 'h2h':
                nv = odds_api__nv({o: x['price'] for o, x in oc.items()})
                row['ml_home'], row['ml_away'], row['draw'] = (nv.get(H), nv.get(A), nv.get('Draw'))
            elif m['key'] == 'spreads' and H in oc and (A in oc):
                nv = odds_api__nv({H: oc[H]['price'], A: oc[A]['price']})
                row['spread_home'] = oc[H].get('point')
                row['spread_home_cover'] = nv.get(H)
            elif m['key'] == 'totals' and 'Over' in oc and ('Under' in oc):
                nv = odds_api__nv({'o': oc['Over']['price'], 'u': oc['Under']['price']})
                row['total'] = oc['Over'].get('point')
                row['over'] = nv.get('o')
        books[b['key']] = row

    def avg(k):
        v = [r[k] for r in books.values() if isinstance(r.get(k), (int, float))]
        return round(sum(v) / len(v), 4) if v else None
    out.update({'event': f'{A} @ {H}', 'books': len(books), 'fanduel': books.get('fanduel'), 'draftkings': books.get('draftkings'), 'consensus': {k: avg(k) for k in ('ml_home', 'ml_away', 'draw', 'spread_home', 'spread_home_cover', 'total', 'over')}, 'by_book': books, 'vig': 'removed per book (multiplicative), consensus = mean of no-vig books'})
    return out

# =============================================================================
# SECTION packet_nba_extras  (from packet_nba_extras.py)
# =============================================================================
"""packet_nba_extras.py - NBA packet upgrades (2026-10-26). Called from packet_extras.enrich (NBA only). Never raises.
recent_form   per player: last-5/last-10 minutes, usage proxy, reb/blk per 36 (player game_logs) next to sim minutes
team_rates    per team: pace proxy (possessions), pts for/allowed, reb/blk per game, last 10 games
sim_joint     joint odds from the SAME sim runs: team ML + star prop, star prop pairs
sim_bias      flag when sim total / margin differs from the market by >= 4 pts
book_sources  which sportsbooks are in the cross-check (only ESPN pickcenter/DraftKings is wired free today)"""
import json, re
from pathlib import Path
packet_nba_extras_TEAMS = ROOT / 'basketball' / 'data' / 'teams'

def packet_nba_extras__slug(n):
    import unicodedata
    s = unicodedata.normalize('NFKD', str(n or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub('[^a-z0-9]+', '_', s).strip('_')

def _season_start():
    from datetime import date
    d = date.today()
    y = d.year if d.month >= 10 else d.year - 1
    return f'{y}-10-01'

def _logs(team, name):
    try:
        d = json.loads((packet_nba_extras_TEAMS / team / 'players' / f'{packet_nba_extras__slug(name)}.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    logs = sorted([x for x in d.get('game_logs') or [] if isinstance(x, dict) and x.get('min')], key=lambda x: str(x.get('date')), reverse=True)
    start = _season_start()
    cur = [x for x in logs if str(x.get('date') or '') >= start]
    return cur if cur else logs

def _avg(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    return round(sum(xs) / len(xs), 1) if xs else None

def recent_form(pkg, g):
    out = {}
    for side, team in (('home', g.get('home')), ('away', g.get('away'))):
        rows = []
        for r in pkg.get(f'box_{side}') or []:
            if not isinstance(r, dict) or not r.get('name'):
                continue
            L = _logs(team, r['name'])
            l5, l10 = (L[:5], L[:10])
            mins = sum((x.get('min') or 0 for x in l10))
            use = sum(((x.get('fga') or 0) + 0.44 * (x.get('fta') or 0) + (x.get('tov') or 0) for x in l10))
            rows.append({'name': r['name'], 'sim_min': r.get('min'), 'min_l5': _avg([x.get('min') for x in l5]), 'min_l10': _avg([x.get('min') for x in l10]), 'games': len(l10), 'usage_per36': round(use * 36 / mins, 1) if mins else None, 'reb_per36': round(sum((x.get('reb') or 0 for x in l10)) * 36 / mins, 1) if mins else None, 'blk_per36': round(sum((x.get('blk') or 0 for x in l10)) * 36 / mins, 1) if mins else None, 'min_gap': round(r['min'] - _avg([x.get('min') for x in l5]), 1) if l5 and r.get('min') is not None else None})
        out[side] = rows
    pkg['recent_form'] = out
    pkg['recent_form_note'] = "min_gap = sim minutes - last-5 average; |gap| >= 6 = check the sim's rotation"

def team_rates(pkg, g):
    out = {}
    for side, team in (('home', g.get('home')), ('away', g.get('away'))):
        ev = {}
        for f in (packet_nba_extras_TEAMS / str(team) / 'players').glob('*.json'):
            try:
                d = json.loads(f.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            for x in d.get('game_logs') or []:
                if not isinstance(x, dict) or not x.get('event_id'):
                    continue
                e = ev.setdefault(x['event_id'], {'date': x.get('date'), 'score': x.get('score'), 'result': x.get('result'), 'fga': 0, 'fta': 0, 'tov': 0, 'oreb': 0, 'reb': 0, 'blk': 0})
                for k in ('fga', 'fta', 'tov', 'oreb', 'reb', 'blk'):
                    e[k] += x.get(k) or 0
        last = sorted(ev.values(), key=lambda e: str(e['date']), reverse=True)[:10]
        pf, pa = ([], [])
        for e in last:
            m = re.match('(\\d+)-(\\d+)', str(e.get('score') or ''))
            if m:
                a, b = (int(m.group(1)), int(m.group(2)))
                hi, lo = (max(a, b), min(a, b))
                pf.append(hi if e.get('result') == 'W' else lo)
                pa.append(lo if e.get('result') == 'W' else hi)
        out[side] = {'team': team, 'games': len(last), 'pace_poss': _avg([e['fga'] + 0.44 * e['fta'] + e['tov'] - e['oreb'] for e in last]), 'pts_for': _avg(pf), 'pts_allowed': _avg(pa), 'reb_pg': _avg([e['reb'] for e in last]), 'blk_pg': _avg([e['blk'] for e in last])}
    pkg['team_rates'] = out
    pkg['team_rates_note'] = "PARTIAL: sums only tracked players' game logs (last 10), so pace/reb/blk undercount; pts_for/allowed are true team scores. Defense vs position not wired (no free per-position feed)"

def sim_joint(pkg, g):
    pass
    gm = pkg.get('game') or {}
    d = combo_price_load(gm.get('home_name') or g.get('home_name'), gm.get('away_name') or g.get('away_name')) or {}
    pairs, pl, keys = (d.get('pairs') or [], d.get('players') or {}, d.get('keys') or ['pts', 'reb', 'ast', 'tpm', 'stl', 'blk'])
    if not pairs or not pl:
        pkg['sim_joint'] = {'note': 'no per-run player samples'}
        return
    n = len(pairs)
    K = {k: i for i, k in enumerate(keys)}

    def star(side):
        rows = sorted([r for r in pkg.get(f'box_{side}') or [] if isinstance(r, dict)], key=lambda r: -(r.get('pts') or 0))[:3]
        return [(r['name'], bookie_odds_norm(r['name'])) for r in rows if bookie_odds_norm(r['name']) in pl and len(pl[bookie_odds_norm(r['name'])]) == n]

    def legs(nm, nn):
        v = pl[nn]
        mp = sum((x[K['pts']] for x in v)) / n
        t = max(10, int(round(mp / 5.0)) * 5)
        out = [(f'{nm} {t}+ pts', lambda i, j=K['pts'], t=t: v[i][j] >= t)]
        if 'tpm' in K:
            out.append((f'{nm} 3+ threes', lambda i, j=K['tpm']: v[i][j] >= 3))
        return out
    win = {'home': lambda i: pairs[i][0] > pairs[i][1], 'away': lambda i: pairs[i][1] > pairs[i][0]}
    rows = []
    for side in ('home', 'away'):
        for nm, nn in star(side):
            for lab, f in legs(nm, nn):
                p = sum((1 for i in range(n) if win[side](i) and f(i))) / n
                rows.append({'combo': f'{side} ML + {lab}', 'p': round(p, 3)})
    st = star('home')[:2] + star('away')[:2]
    for a in range(len(st)):
        for b in range(a + 1, len(st)):
            la, fa = legs(*st[a])[0]
            lb, fb = legs(*st[b])[0]
            rows.append({'combo': f'{la} + {lb}', 'p': round(sum((1 for i in range(n) if fa(i) and fb(i))) / n, 3)})
    pkg['sim_joint'] = {'runs': n, 'src': d.get('src'), 'combos': rows}

def sim_bias(pkg, g, thr=4.0):
    e = pkg.get('expectation') or {}
    bk = dict(pkg.get('book') or {})
    out = {'threshold_pts': thr, 'flags': []}
    cons = (pkg.get('book_multi') or {}).get('consensus') or {}
    if cons.get('total') is not None:
        bk['total'] = cons['total']
        out['market_source'] = 'odds-api consensus'
    if cons.get('spread_home') is not None:
        bk['spread_home'] = cons['spread_home']
    tot = (e.get('total') or {}).get('mean') if isinstance(e.get('total'), dict) else e.get('total')
    hs, as_ = [(e.get(k) or {}).get('mean') if isinstance(e.get(k), dict) else None for k in ('home_score', 'away_score')]
    if tot is not None and bk.get('total') is not None:
        out['sim_total'], out['market_total'] = (tot, bk['total'])
        d = round(tot - float(bk['total']), 1)
        out['total_diff'] = d
        if abs(d) >= thr:
            out['flags'].append(f'sim total {d:+} vs market: treat totals/team totals/player overs as sim bias, not edge')
    if hs is not None and as_ is not None and (bk.get('spread_home') is not None):
        m = round(hs - as_, 1)
        mk = -float(bk['spread_home'])
        out['sim_margin_home'], out['market_margin_home'] = (m, mk)
        if abs(m - mk) >= thr:
            out['flags'].append(f'sim home margin {m:+} vs market {mk:+}: spread/ML edge may be sim bias')
    out['flagged'] = bool(out['flags'])
    pkg['sim_bias'] = out
DVP_CACHE = ROOT / 'logs' / 'nba_dvp.json'

def _dvp_table():
    """NBA.com leaguedashteamstats MeasureType=Opponent per position (G/F/C), cached 12 h. {team_name: {pos: {...}}}."""
    import time, httpx
    try:
        c = json.loads(DVP_CACHE.read_text(encoding='utf-8'))
        if time.time() - c.get('at', 0) < 12 * 3600:
            return c
    except (OSError, ValueError):
        pass
    H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://www.nba.com/', 'Origin': 'https://www.nba.com', 'Accept': 'application/json'}
    from datetime import date
    y = date.today().year if date.today().month >= 10 else date.today().year - 1
    out = {'at': time.time(), 'season': f'{y}-{str(y + 1)[2:]}', 'teams': {}}
    for pos in ('G', 'F', 'C'):
        p = dict(MeasureType='Opponent', PerMode='PerGame', Season=out['season'], SeasonType='Regular Season', PlayerPosition=pos, LeagueID='00', LastNGames=0, Month=0, OpponentTeamID=0, PaceAdjust='N', Period=0, PlusMinus='N', Rank='N', TeamID=0)
        rs = httpx.get('https://stats.nba.com/stats/leaguedashteamstats', params=p, headers=H, timeout=30).json()['resultSets'][0]
        hd = rs['headers']
        rows = [dict(zip(hd, r)) for r in rs['rowSet']]
        for st in ('OPP_PTS', 'OPP_REB', 'OPP_AST', 'OPP_FG3M', 'OPP_BLK'):
            for i, r in enumerate(sorted(rows, key=lambda r: -(r.get(st) or 0))):
                r[st + '_RANK'] = i + 1
        for r in rows:
            out['teams'].setdefault(r['TEAM_NAME'].lower(), {})[pos] = {k.replace('OPP_', '').lower(): r.get(k) for k in ('GP', 'OPP_PTS', 'OPP_REB', 'OPP_AST', 'OPP_FG3M', 'OPP_BLK', 'OPP_PTS_RANK', 'OPP_REB_RANK', 'OPP_AST_RANK', 'OPP_FG3M_RANK')}
    DVP_CACHE.parent.mkdir(parents=True, exist_ok=True)
    DVP_CACHE.write_text(json.dumps(out), encoding='utf-8')
    return out

def defense_vs_position(pkg, g):
    t = _dvp_table()
    out = {'source': f'stats.nba.com opponent per-game by position, {t.get('season')}', 'rank_note': 'rank 1 = allows the most (of 30)'}
    for side, nm in (('home', g.get('home_name') or g.get('home')), ('away', g.get('away_name') or g.get('away'))):
        last = str(nm or '').replace('_', ' ').lower().split()[-1:] or ['']
        hit = next((v for k, v in t['teams'].items() if last[0] and k.endswith(last[0])), None)
        out[f'{side}_defense'] = hit or 'not found'
    out['read'] = 'away players face home_defense; home players face away_defense'
    pkg['defense_vs_position'] = out
ALTITUDE = {'nuggets': 5280, 'jazz': 4226}

def _team_json(team):
    try:
        return json.loads((packet_nba_extras_TEAMS / str(team) / 'team.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}

def _abbr_map():
    out = {}
    for d in packet_nba_extras_TEAMS.iterdir() if packet_nba_extras_TEAMS.exists() else []:
        t = _team_json(d.name)
        if t.get('abbrev'):
            out[t['abbrev']] = d.name
    return out

def _opp_strength(abbr, amap):
    r = (_team_json(amap.get(abbr, '')) or {}).get('last_season_record') or {}
    w, l = (r.get('wins'), r.get('losses'))
    return round(w / (w + l), 3) if w is not None and l else None

def _team_games(team):
    """{event_id: {margin (team POV), total team minutes, ot}} from every tracked player's log."""
    ev = {}
    for f in (packet_nba_extras_TEAMS / str(team) / 'players').glob('*.json'):
        try:
            d = json.loads(f.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        for x in d.get('game_logs') or []:
            if not isinstance(x, dict) or not x.get('event_id'):
                continue
            e = ev.setdefault(x['event_id'], {'min_sum': 0, 'score': x.get('score'), 'result': x.get('result')})
            e['min_sum'] += x.get('min') or 0
    for e in ev.values():
        m = re.match('(\\d+)-(\\d+)', str(e.get('score') or ''))
        if m:
            a, b = (int(m.group(1)), int(m.group(2)))
            diff = abs(a - b)
            e['margin'] = diff if e.get('result') == 'W' else -diff
        e['ot'] = e['min_sum'] >= 255
    return ev

def _game_ctx(x, tg, amap, med):
    e = tg.get(x.get('event_id'), {})
    mg = e.get('margin')
    mn = x.get('min') or 0
    pf = x.get('pf') or 0
    blow = mg is not None and abs(mg) >= 15
    flags = []
    if blow:
        flags.append('blowout')
    if e.get('ot'):
        flags.append('OT')
    if pf >= 5:
        flags.append('foul_trouble')
    if med and mn < 0.6 * med and (not blow) and (pf < 5):
        flags.append('short_minutes_check_injury_exit')
    return {'date': x.get('date'), 'opp': x.get('opponent'), 'ha': x.get('home_away'), 'margin': mg, 'min': mn, 'pf': pf, 'pts': x.get('pts'), 'opp_win_pct_last_season': _opp_strength(x.get('opponent'), amap), 'flags': flags}

def packet_nba_extras_context(pkg, g):
    amap = _abbr_map()
    out = {'small_sample_note': None, 'teams': {}}
    e = pkg.get('expectation') or {}
    hs = (e.get('home_score') or {}).get('mean') if isinstance(e.get('home_score'), dict) else None
    as_ = (e.get('away_score') or {}).get('mean') if isinstance(e.get('away_score'), dict) else None
    sim_margin = round(hs - as_, 1) if hs is not None and as_ is not None else None
    out['sim_margin_home'] = sim_margin
    out['sim_projects_blowout'] = sim_margin is not None and abs(sim_margin) >= 12
    if out['sim_projects_blowout']:
        out['blowout_note'] = 'sim projects a blowout: star minutes in the sim are already cut; real minutes depend on game script (scale star props down, bench props up)'
    try:
        import injury_sync as IS
    except Exception:
        IS = None
    min_games = 99
    for side, team in (('home', g.get('home')), ('away', g.get('away'))):
        tg = _team_games(team)
        tj = _team_json(team)
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _Z

        def _et(v):
            try:
                return _dt.fromisoformat(str(v).replace('Z', '+00:00')).astimezone(_Z('America/New_York')).date()
            except ValueError:
                return None
        tipd = g['tip'].date() if hasattr(g.get('tip'), 'date') else _et(g.get('tip'))
        prev = sorted([x for x in tj.get('schedule') or [] if x.get('season_type') == 'Regular Season' and _et(x.get('date')) and tipd and (_et(x.get('date')) < tipd)], key=lambda x: x['date'])
        prev_s = prev[-1] if prev else {}
        rest = (tipd - _et(prev_s['date'])).days - 1 if prev_s and tipd else None
        tctx = {'rest_days': rest, 'back_to_back': rest == 0 if rest is not None else None, 'last_game': {'date': str(_et(prev_s.get('date'))), 'home_away': prev_s.get('home_away'), 'opp': prev_s.get('opponent'), 'travel': 'road trip' if prev_s.get('home_away') == 'away' else 'was home'} if prev_s else None, 'altitude_ft': ALTITUDE.get(g.get('home')) if side == 'away' else None, 'out': [], 'usage_redistribution': []}
        live = {}
        if IS:
            try:
                live = {k: str(v.get('status') or '') for k, v in IS.team_live(team).items()}
            except Exception:
                live = {}
        rows = {r['name']: r for r in (pkg.get('recent_form') or {}).get(side) or []}
        for nm, st in live.items():
            if st.lower() in ('out', 'doubtful'):
                L = _logs(team, nm)
                m10 = _avg([x.get('min') for x in L[:10]])
                tctx['out'].append({'name': nm, 'status': st, 'min_l10': m10})
                if m10 and m10 >= 24:
                    tctx['usage_redistribution'].append(f'{nm} ({m10} min) out: his shots/minutes go to teammates; recent logs WITH him understate them')
        for r in pkg.get(f'box_{side}') or []:
            if not isinstance(r, dict) or not r.get('name'):
                continue
            L = _logs(team, r['name'])[:5]
            mins = sorted((x.get('min') or 0 for x in L))
            med = mins[len(mins) // 2] if mins else None
            ctx = [_game_ctx(x, tg, amap, med) for x in L]
            nb = [c['min'] for c in ctx if 'blowout' not in c['flags'] and 'OT' not in c['flags']]
            home = [c['min'] for c in ctx if c['ha'] == 'home']
            away = [c['min'] for c in ctx if c['ha'] == 'away']
            try:
                pj = json.loads((packet_nba_extras_TEAMS / str(team) / 'players' / f'{packet_nba_extras__slug(r['name'])}.json').read_text(encoding='utf-8'))
            except (OSError, ValueError):
                pj = {}
            restr = bool(pj.get('injury_detail') or pj.get('roster_absence')) or str(pj.get('injury_status') or '').lower() not in ('', 'active')
            rf = rows.get(r['name'])
            if rf is not None:
                rf.update(recent_games=ctx, min_l5_clean=_avg(nb), clean_games=len(nb), min_home=_avg(home), min_away=_avg(away), small_sample=len(L) < 5, minutes_restriction_flag=restr, opp_strength_l5=_avg([c['opp_win_pct_last_season'] for c in ctx]), context_flags=sorted({f for c in ctx for f in c['flags']}))
                if rf.get('min_l5_clean') is not None and rf.get('sim_min') is not None:
                    rf['min_gap_clean'] = round(rf['sim_min'] - rf['min_l5_clean'], 1)
            min_games = min(min_games, len(L)) if L else min_games
        out['teams'][side] = tctx
    if min_games < 5:
        out['small_sample_note'] = f'early season: some players have only {min_games} logged games; treat recent averages as noise'
    pkg['context'] = dict(pkg.get('context') or {}, **{'context_tags': out}) if isinstance(pkg.get('context'), dict) else {'context_tags': out}
    pkg['context_tags'] = out
    pkg['context_note'] = 'use min_gap_clean (blowout/OT games removed), not min_gap; read recent_games flags before calling the sim wrong'

def injury_prone(pkg, g):
    """2026-10-30 owner: flag injury-prone / block-listed players before any prop or combo leg (flag + risk note)."""
    pass
    names = [r['name'] for s in ('home', 'away') for r in pkg.get(f'box_{s}') or [] if isinstance(r, dict) and r.get('name')]
    pkg['injury_prone'] = pkg_flags(names)
    try:
        pass
        pkg['player_tags'] = flags(names)
    except Exception as e:
        pkg['player_tags'] = {'error': f'{type(e).__name__}: {e}'}
    pkg['injury_prone_note'] = 'blocked = the owner block list, never a combo leg; high/elevated = size down or pass (risk note, not a rule)'

def player_sliders(pkg, g):
    """2026-10-30 owner: per-player tune sliders (basketball/micro/player_sliders.py). The sim packet already carries
    them when it was built after this change; otherwise compute the same cards from the playbooks (read-only)."""
    have = pkg.get('player_sliders')
    if not (isinstance(have, dict) and any((have.get(s) for s in ('home', 'away')))):
        import sys as _s, os as _o
        _m = _o.path.join(_o.path.dirname(_o.path.abspath(__file__)), 'basketball', 'micro')
        if _m not in _s.path:
            _s.path.insert(0, _m)
        import jgame as _J, player_sliders as _PS
        day = pkg.get('date') or (g or {}).get('date')
        have = {}
        for side in ('home', 'away'):
            fo = pkg.get(side) if isinstance(pkg.get(side), str) else (g or {}).get(side)
            if not fo:
                continue
            rep = _PS.compute(_J.load_playbook(fo), day)
            have[side] = {'back_to_back': rep['back_to_back'], 'players': [{'name': c['name'], 'sliders': {k: v for k, v in c['sliders'].items() if v != 1.0}, 'why': [f'{x['factor']}: {x['why']}' for x in c['factors']]} for c in rep['active']]}
        pkg['player_sliders'] = have
    pkg['player_sliders_note'] = 'multipliers already applied to the blended player rows before the sim ran (minutes renormalised to 240, shares absorbed by teammates); coach sees the same cards'

def narrative_news(pkg, g):
    """2026-10-30 news_intake: verified narrative card for this game (add-only). Unverified items are counted, not shown."""
    import sys as _s, os as _o
    _m = _o.path.join(_o.path.dirname(_o.path.abspath(__file__)), 'basketball', 'micro')
    if _m not in _s.path:
        _s.path.insert(0, _m)
    import news_intake as _NI
    h = pkg.get('home') if isinstance(pkg.get('home'), str) else (g or {}).get('home')
    a = pkg.get('away') if isinstance(pkg.get('away'), str) else (g or {}).get('away')
    if h and a:
        pkg['narrative_news'] = _NI.coach_block(h, a, pkg.get('date') or (g or {}).get('date')) or _NI.coach_block(h, a)

def _bbm():
    import sys as _s, os as _o
    _m = _o.path.join(_o.path.dirname(_o.path.abspath(__file__)), 'basketball', 'micro')
    if _m not in _s.path:
        _s.path.insert(0, _m)

def bb_hard_filter(pkg, g):
    """2026-10-30 hard filter audit: who was removed (out/suspended) + day-to-day bet tags (injury type decides)."""
    _bbm()
    import bb_hard_filter as _HF
    pkg['bb_hard_filter'] = _HF.packet_block(pkg)

def bb_h2h(pkg, g):
    """2026-10-30 head-to-head, most recent meeting weighted highest (adaptive decay, config bb_coach.json)."""
    _bbm()
    import bb_h2h as _H
    pkg['bb_h2h'] = _H.packet_block(pkg)

def game_confidence(pkg, g):
    """2026-10-30 per-game confidence + fade flag (bb_confidence.py); logged for the autopsy. Runs last."""
    _bbm()
    import bb_confidence as _C
    pkg['game_confidence'] = _C.score(pkg, log=True)

def packet_nba_extras_add(pkg, g):
    errs = {}
    for nm, f in (('recent_form', recent_form), ('team_rates', team_rates), ('sim_joint', sim_joint), ('sim_bias', sim_bias), ('defense_vs_position', defense_vs_position), ('context', packet_nba_extras_context), ('injury_prone', injury_prone), ('player_sliders', player_sliders), ('narrative_news', narrative_news), ('bb_hard_filter', bb_hard_filter), ('bb_h2h', bb_h2h), ('game_confidence', game_confidence)):
        try:
            f(pkg, g)
        except Exception as e:
            errs[nm] = f'{type(e).__name__}: {e}'
    bk = pkg.get('book') or {}
    bm = pkg.get('book_multi') or {}
    pkg['book_sources'] = {'wired': [bk.get('source') or 'ESPN pickcenter'] + (['the-odds-api (FanDuel + consensus)'] if bm.get('books') else []), 'odds_api_books': bm.get('books'), 'missing': 'book player props (odds-api credits); off by default'}
    return errs

# =============================================================================
# SECTION context_more  (from sub_bots/context_more.py)
# =============================================================================
"""context_more.py - 'later' context items (2026-10-26). Free sources only, cached, never raises.
NBA:    referees (official.nba.com assignments + basketball-reference referee register), motivation (ESPN scoreboard
        records/streaks/national TV, division rivalry, revenge vs former team), new-rotation flag, coach rotation pattern
Soccer: fixture congestion / cup rotation (ESPN team fixtures, +-4 days), red cards + manager sub pattern (last 3
        matches' ESPN keyEvents), weather at venue (open-meteo geocode + forecast)."""
import json, re, time
from datetime import datetime, timedelta
from pathlib import Path
import httpx
context_more_CACHE = ROOT / 'logs' / 'context_cache'
UA = {'User-Agent': 'Mozilla/5.0'}
context_more_ESPN = 'https://site.api.espn.com/apis/site/v2/sports'

def _cached(name, ttl_h, fn):
    context_more_CACHE.mkdir(parents=True, exist_ok=True)
    f = context_more_CACHE / f'{name}.json'
    try:
        c = json.loads(f.read_text(encoding='utf-8'))
        if time.time() - c['at'] < ttl_h * 3600:
            return c['data']
    except (OSError, ValueError, KeyError):
        pass
    data = fn()
    f.write_text(json.dumps({'at': time.time(), 'data': data}), encoding='utf-8')
    return data

def _txt(h):
    return re.sub('\\s+', ' ', re.sub('<[^>]+>', ' ', h)).strip()

def _ref_assignments():

    def f():
        h = httpx.get('https://official.nba.com/referee-assignments/', headers=UA, timeout=20, follow_redirects=True).text
        out = {}
        for row in re.findall('<tr[^>]*>(.*?)</tr>', h, re.S):
            cells = [_txt(c) for c in re.findall('<td[^>]*>(.*?)</td>', row, re.S)]
            if len(cells) >= 4 and '@' in cells[0]:
                out[cells[0]] = [re.sub('\\s*\\(#\\d+\\)', '', c) for c in cells[1:4] if c]
        return out
    return _cached(f'refs_{datetime.now():%Y%m%d}', 2, f)

def _ref_register():

    def f():
        y = datetime.now().year + (1 if datetime.now().month >= 10 else 0)
        h = httpx.get(f'https://www.basketball-reference.com/referees/{y - 1}_register.html', headers=UA, timeout=25).text
        out = {}
        for row in re.findall('<tr[^>]*>(.*?)</tr>', h, re.S):
            d = {m[0]: _txt(m[1]) for m in re.findall('data-stat="([^"]+)"[^>]*>(.*?)</t[dh]>', row, re.S)}
            if d.get('referee') and d.get('g'):
                out[d['referee']] = {k: d.get(k) for k in ('g', 'pf_per_g', 'pts_per_g', 'pf_per_g_rel', 'pts_per_g_rel', 'fta_per_g_rel', 'home_win_pct', 'home_minus_vis_pts')}
        return out
    return _cached('ref_register', 24, f)

def referees(g):
    try:
        asg = _ref_assignments()

        def words(n):
            return [w for w in str(n or '').replace('_', ' ').lower().split() if len(w) > 3]

        def hit(k, side):
            part = k.lower().split('@')[1 if side == 'home' else 0]
            return any((w in part for w in words(g.get(f'{side}_name')) + words(g.get(side))))
        crew = next((v for k, v in asg.items() if '@' in k and hit(k, 'home') and hit(k, 'away')), None)
        if not crew:
            return {'crew': None, 'note': 'assignments not posted yet (official.nba.com posts ~9 AM ET game day)'}
        reg = _ref_register()
        rows = [dict(name=n, **reg.get(n) or {}) for n in crew]

        def f(k):
            v = [float(r[k]) for r in rows if r.get(k) not in (None, '')]
            return round(sum(v) / len(v), 2) if v else None
        return {'crew': crew, 'per_ref': rows, 'crew_pf_rel': f('pf_per_g_rel'), 'crew_pts_rel': f('pts_per_g_rel'), 'crew_fta_rel': f('fta_per_g_rel'), 'read': 'positive pts_rel/fta_rel = higher-scoring, whistle-heavy crew (overs, FT-heavy scorers, foul-trouble risk for bigs)', 'source': 'official.nba.com + basketball-reference referee register', 'sample_note': 'check per_ref g: under ~15 games per ref = noise'}
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'}
DIVISIONS = [('celtics', 'nets', 'knicks', '76ers', 'raptors'), ('bulls', 'cavaliers', 'pistons', 'pacers', 'bucks'), ('hawks', 'hornets', 'heat', 'magic', 'wizards'), ('nuggets', 'timberwolves', 'thunder', 'trail_blazers', 'jazz'), ('warriors', 'clippers', 'lakers', 'suns', 'kings'), ('mavericks', 'rockets', 'grizzlies', 'pelicans', 'spurs')]
RIVALS = {frozenset(x) for x in [('celtics', 'lakers'), ('knicks', 'nets'), ('lakers', 'clippers'), ('celtics', '76ers'), ('bulls', 'pistons'), ('warriors', 'cavaliers'), ('knicks', 'heat'), ('mavericks', 'spurs'), ('nuggets', 'timberwolves')]}

def motivation(g, pkg):
    out = {}
    try:
        day = g['tip'].strftime('%Y%m%d') if hasattr(g.get('tip'), 'strftime') else str(g.get('tip'))[:10].replace('-', '')
        sb = _cached(f'nba_sb_{day}', 1, lambda: httpx.get(f'{context_more_ESPN}/basketball/nba/scoreboard?dates={day}', timeout=20).json())
        ev = next((e for e in sb.get('events') or [] if str(e.get('id')) == str(g.get('event_id'))), None)
        if ev:
            c = ev['competitions'][0]
            out['national_tv'] = [n for b in c.get('broadcasts') or [] for n in b.get('names') or [] if n in ('ESPN', 'ABC', 'TNT', 'NBC', 'Peacock', 'Prime Video', 'NBA TV', 'Amazon')] or None
            for t in c.get('competitors') or []:
                out[t.get('homeAway')] = {'record': [r.get('summary') for r in t.get('records') or []][:1], 'abbr': t['team'].get('abbreviation')}
    except Exception as e:
        out['espn_error'] = f'{type(e).__name__}: {e}'
    h, a = (g.get('home'), g.get('away'))
    out['division_game'] = any((h in d and a in d for d in DIVISIONS))
    out['rivalry'] = frozenset((h, a)) in RIVALS
    rev = []
    try:
        pass
        for side, team, opp in (('home', h, a), ('away', a, h)):
            oj = _team_json(opp)
            oab = oj.get('abbrev')
            oname = (oj.get('display_name') or '').lower()
            for f in (packet_nba_extras_TEAMS / str(team) / 'players').glob('*.json'):
                try:
                    d = json.loads(f.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                mv = json.dumps(d.get('roster_move') or '').lower()
                if oab and oab.lower() in mv or (oname and oname in mv):
                    rev.append({'side': side, 'name': d.get('name'), 'former_team': oj.get('display_name'), 'move': str(d.get('roster_move'))[:120]})
    except Exception:
        pass
    out['revenge_games'] = rev
    out['note'] = 'streak/standings from ESPN records; tank/playoff stakes matter after ~20 games'
    return out

def rotation(g, pkg):
    """New-rotation flag (players new to the roster / first tracked in 21 days / roster_move set) + coach rotation pattern from logs."""
    pass
    out = {}
    cutoff = (datetime.now() - timedelta(days=21)).date().isoformat()
    for side, team in (('home', g.get('home')), ('away', g.get('away'))):
        new, ev = ([], {})
        for f in (packet_nba_extras_TEAMS / str(team) / 'players').glob('*.json'):
            try:
                d = json.loads(f.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if d.get('on_current_roster') is False:
                continue
            if d.get('roster_move') or str(d.get('first_tracked') or '')[:10] >= cutoff:
                new.append({'name': d.get('name'), 'move': str(d.get('roster_move') or 'new')[:100]})
            for x in (d.get('game_logs') or [])[:5]:
                if isinstance(x, dict) and x.get('event_id'):
                    ev.setdefault(x['event_id'], []).append(x.get('min') or 0)
        full = [v for v in ev.values() if len(v) >= 8 and sum(v) >= 200]
        rots = [sum((1 for m in v if m >= 10)) for v in full]
        tops = [round(sum(sorted(v, reverse=True)[:5]) / max(1, sum(v)), 2) for v in full if sum(v)]
        out[side] = {'new_or_moved': new[:8], 'new_rotation_flag': len(new) >= 2, 'rotation_size_l5': round(sum(rots) / len(rots), 1) if rots else None, 'top5_minutes_share_l5': round(sum(tops) / len(tops), 2) if tops else None, 'games_used': len(full), 'read': 'None = player logs too thin to judge; rotation_size >= 10 or top5 share < 0.62 = coach spreads minutes (fade star minute props)'}
    return out

def _sm(g):
    pass
    return _summary(g) or {}

def _team_ids(sm):
    try:
        return {c['homeAway']: (c['team']['id'], c['team']['displayName']) for c in sm['header']['competitions'][0]['competitors']}
    except (KeyError, IndexError, TypeError):
        return {}

def congestion(g, sm):
    out = {}
    tip = g.get('tip')
    for side, (tid, nm) in _team_ids(sm).items():
        try:
            fx = _cached(f'soc_fx_{tid}', 12, lambda: httpx.get(f'{context_more_ESPN}/soccer/all/teams/{tid}/schedule?fixture=true', timeout=20).json())
            past = _cached(f'soc_res_{tid}', 6, lambda: httpx.get(f'{context_more_ESPN}/soccer/all/teams/{tid}/schedule', timeout=20).json())
            dates = []
            for e in (fx.get('events') or []) + (past.get('events') or []):
                try:
                    dates.append((datetime.fromisoformat(e['date'].replace('Z', '+00:00')), e.get('name'), (e.get('league') or {}).get('abbreviation') or ''))
                except (KeyError, ValueError):
                    continue
            near = [{'date': d.date().isoformat(), 'match': n, 'comp': c, 'days': round((d - tip).total_seconds() / 86400, 1)} for d, n, c in dates if tip and 0.5 < abs((d - tip).total_seconds()) / 86400 <= 4]
            cup = [x for x in near if not any((k in (x['comp'] or '').upper() for k in ('LALIGA', 'EPL', 'PREMIER', 'BUNDES', 'LIGUE', 'SERIE', 'MLS')))]
            out[side] = {'team': nm, 'within_4_days': near, 'congested': bool(near), 'cup_or_europe_nearby': cup, 'rotation_risk': 'high' if cup else 'medium' if near else 'low'}
        except Exception as e:
            out[side] = {'error': f'{type(e).__name__}: {e}'}
    return out

def discipline_subs(g, sm):
    """Red cards + manager sub timing from each team's last 3 completed matches (ESPN keyEvents)."""
    pass
    out = {}
    for side, (tid, nm) in _team_ids(sm).items():
        try:
            past = _cached(f'soc_res_{tid}', 6, lambda: httpx.get(f'{context_more_ESPN}/soccer/all/teams/{tid}/schedule', timeout=20).json())
            done = [e for e in past.get('events') or [] if ((e.get('competitions') or [{}])[0].get('status') or {}).get('type', {}).get('completed')]
            done = sorted(done, key=lambda e: e['date'])[-3:]
            reds, firsts, subs = ([], [], [])
            for e in done:
                lg = (e.get('league') or {}).get('slug') or packet_extras_SOCCER_SLUG.get(g.get('league'), 'all')
                s = _cached(f'soc_sum_{e['id']}', 72, lambda: httpx.get(f'{context_more_ESPN}/soccer/{lg}/summary?event={e['id']}', timeout=20).json())
                mine = [k for k in s.get('keyEvents') or [] if str((k.get('team') or {}).get('displayName')) == nm]
                for k in mine:
                    if 'red' in str((k.get('type') or {}).get('text')).lower():
                        reds.append({'date': e['date'][:10], 'minute': (k.get('clock') or {}).get('displayValue')})
                mins = []
                for k in mine:
                    if (k.get('type') or {}).get('text') == 'Substitution':
                        m = re.match('(\\d+)', str((k.get('clock') or {}).get('displayValue')))
                        if m:
                            mins.append(int(m.group(1)))
                if mins:
                    firsts.append(min(mins))
                    subs.append(len(mins))
            out[side] = {'team': nm, 'matches': len(done), 'red_cards_l3': reds, 'first_sub_avg_min': round(sum(firsts) / len(firsts), 1) if firsts else None, 'subs_per_match': round(sum(subs) / len(subs), 1) if subs else None, 'read': "early first sub (<60') = starters' minutes/props capped; red card last match = suspension check"}
        except Exception as e:
            out[side] = {'error': f'{type(e).__name__}: {e}'}
    return out

def weather(g, sm):
    try:
        v = (sm.get('gameInfo') or {}).get('venue') or {}
        city = (v.get('address') or {}).get('city')
        if not city:
            return {'note': 'no venue city'}
        geo = _cached(f'geo_{re.sub('[^a-z]', '', city.lower())}', 24 * 30, lambda: httpx.get('https://geocoding-api.open-meteo.com/v1/search', params={'name': city, 'count': 1}, timeout=20).json())
        r = (geo.get('results') or [{}])[0]
        if not r.get('latitude'):
            return {'city': city, 'note': 'geocode failed'}
        fc = httpx.get('https://api.open-meteo.com/v1/forecast', timeout=20, params={'latitude': r['latitude'], 'longitude': r['longitude'], 'hourly': 'temperature_2m,precipitation,wind_speed_10m', 'timezone': 'UTC', 'forecast_days': 3}).json()
        tip = g['tip'].astimezone(__import__('zoneinfo').ZoneInfo('UTC')).strftime('%Y-%m-%dT%H:00')
        hh = fc.get('hourly') or {}
        i = (hh.get('time') or []).index(tip) if tip in (hh.get('time') or []) else None
        if i is None:
            return {'city': city, 'note': 'kickoff outside forecast window'}
        w = {'temp_c': hh['temperature_2m'][i], 'precip_mm': hh['precipitation'][i], 'wind_kmh': hh['wind_speed_10m'][i]}
        w['flag'] = ('heavy rain' if w['precip_mm'] >= 2 else '') + (' strong wind' if w['wind_kmh'] >= 30 else '')
        w.update(city=city, venue=v.get('fullName'), source='open-meteo (free)', read=soccer_weather_evidence()['note'])
        return w
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'}

def context_more_add(pkg, g):
    errs = {}
    if g.get('lane') == 'nba':
        for k, f in (('referees', lambda: referees(g)), ('motivation', lambda: motivation(g, pkg)), ('rotation_context', lambda: rotation(g, pkg))):
            try:
                pkg[k] = f()
            except Exception as e:
                errs[k] = f'{type(e).__name__}: {e}'
    else:
        sm = {}
        try:
            sm = _sm(g)
        except Exception as e:
            errs['summary'] = str(e)
        for k, f in (('congestion', lambda: congestion(g, sm)), ('discipline_subs', lambda: discipline_subs(g, sm)), ('weather', lambda: weather(g, sm))):
            try:
                pkg[k] = f()
            except Exception as e:
                errs[k] = f'{type(e).__name__}: {e}'
    return errs

# =============================================================================
# SECTION packet_extras  (from packet_extras.py)
# =============================================================================
"""packet_extras.py - 2026-10-26 packet upgrades (The owner approved all 8 + multi-venue). Called from slate._tag on every packet.
enrich(pkg, g) adds, never raises (each block records its own error):
  lineups       ESPN summary: injuries (NBA) / confirmed XI (soccer) + sim-vs-lineup conflicts (flags only, sim not re-run)
  context       ESPN: last five per team, head-to-head, rest days / back-to-back, ATS / O-U records if listed
  runs          soccer per-run sidecar (sim runs_path) -> exact sim_p for halves / correct score / first scorer / 2+ goals
  unmatched     sim_p filled on unmatched Kalshi markets where the sim has the data
  price_moves   first-seen (open) price per ticker (logs\\kalshi\\price_seen.json) + move vs now on every Kalshi row
  depth         Kalshi order book top 3 levels for markets with edge (|sim - ask| >= depth_edge_c)
  learnings     excerpt of each team LEARNINGS.md (Hypotheses + Projection adjustments)
  venues        Polymarket (gamma public API, read-only) + sportsbook line (ESPN pickcenter, no-vig) per line
  lines         flat table: ticker, kalshi bid/ask, poly_p, book_p, sim_p, open, move, divergence flag
Read-only HTTP GETs, no keys, no orders. Polymarket fetch pattern follows sc_markets.py (gamma events) - the fleet
polymarket_bot.py is a crypto-price reader (asset/threshold parsing), so nothing sports-specific to reuse there."""
import json
import os
import re
import sys
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
KAPI = 'https://api.elections.kalshi.com/trade-api/v2'
GAMMA = 'https://gamma-api.polymarket.com'
packet_extras_ESPN = 'https://site.api.espn.com/apis/site/v2/sports'
packet_extras_SEEN = ROOT / 'logs' / 'kalshi' / 'price_seen.json'
packet_extras_SOCCER_SLUG = {'epl': 'eng.1', 'la_liga': 'esp.1', 'bundesliga': 'ger.1', 'ligue_1': 'fra.1', 'serie_a': 'ita.1', 'mls': 'usa.1'}
DIV = 0.05

def packet_extras__now():
    return datetime.now().astimezone().isoformat(timespec='seconds')

def packet_extras__get(url, timeout=12):
    rq = urllib.request.Request(url, headers={'User-Agent': 'line-bookie/1.0', 'Accept': 'application/json'})
    with urllib.request.urlopen(rq, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))

def packet_extras_norm(s):
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub('[^a-z0-9 ]', '', s).strip()

def packet_extras__tun():
    try:
        t = json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig'))
        return {k: v.get('value') if isinstance(v, dict) and 'value' in v else v for k, v in t.items()}
    except (OSError, ValueError):
        return {}

def _walk(o, fn):
    if isinstance(o, dict):
        if o.get('ticker') and ('yes_ask' in o or 'yes_bid' in o):
            fn(o)
        for v in o.values():
            _walk(v, fn)
    elif isinstance(o, list):
        for v in o:
            _walk(v, fn)

def _summary(g):
    eid = g.get('event_id')
    if not eid:
        return None
    sport = 'basketball/nba' if g.get('lane') == 'nba' else f'soccer/{packet_extras_SOCCER_SLUG.get(g.get('league'), 'all')}'
    return packet_extras__get(f'{packet_extras_ESPN}/{sport}/summary?event={eid}')

def _side_of(team_name, pkg, g, abbr=None):
    if abbr:
        for s in ('home', 'away'):
            a = pkg.get(f'{s}_abbr') or g.get(f'{s}_abbr')
            if isinstance(a, str) and a and (a.upper() == str(abbr).upper()):
                return s
    t = packet_extras_norm(team_name)
    if not t:
        return None
    names = {}
    for s in ('home', 'away'):
        c = [g.get(f'{s}_name') or pkg.get(f'{s}_name') or g.get(s), pkg.get(f'{s}_name'), pkg.get(s) if isinstance(pkg.get(s), str) and len(pkg.get(s)) > 3 else None]
        names[s] = [n for n in (packet_extras_norm(x) for x in c if isinstance(x, str)) if n]
    for s in ('home', 'away'):
        if any((n in t or t in n for n in names[s])):
            return s
    last = [s for s in ('home', 'away') if any((n.split()[-1:] == t.split()[-1:] for n in names[s]))]
    return last[0] if len(last) == 1 else None

def lineups(pkg, g, sm):
    out = {'source': 'ESPN summary', 'at': packet_extras__now(), 'injuries': {}, 'confirmed_xi': {}, 'conflicts': []}
    for blk in sm.get('injuries') or []:
        s = _side_of((blk.get('team') or {}).get('displayName'), pkg, g, (blk.get('team') or {}).get('abbreviation')) or (blk.get('team') or {}).get('abbreviation')
        out['injuries'][s] = [{'name': (i.get('athlete') or {}).get('displayName'), 'status': i.get('status'), 'detail': (i.get('details') or {}).get('type') or i.get('shortComment')} for i in blk.get('injuries') or []]
    for blk in sm.get('rosters') or []:
        s = blk.get('homeAway') or _side_of((blk.get('team') or {}).get('displayName'), pkg, g, (blk.get('team') or {}).get('abbreviation'))
        xi = [(p.get('athlete') or {}).get('displayName') for p in blk.get('roster') or [] if p.get('starter')]
        if xi:
            out['confirmed_xi'][s] = {'formation': blk.get('formation'), 'starters': xi}
    tbl = pkg.get('players_table') or {}
    nba = g.get('lane') == 'nba'
    for s, rows in tbl.items():
        if not isinstance(rows, list):
            continue
        inj = {packet_extras_norm(i['name']): i for i in out['injuries'].get(s) or [] if i.get('name')}
        xi = {packet_extras_norm(n) for n in (out['confirmed_xi'].get(s) or {}).get('starters') or []}
        for r in rows:
            n = packet_extras_norm(r.get('name'))
            mins = (r.get('sim_box_mean') or {}).get('min') if nba else r.get('exp_min')
            flag = None
            st = (inj.get(n) or {}).get('status') or ''
            if st and (mins or 0) >= 8 and (st.lower() in ('out', 'doubtful', 'questionable', 'day-to-day', 'suspension')):
                flag = f'injury report {st} but sim gives {mins} min'
            if xi:
                pst = r.get('p_start')
                if n not in xi and (pst or 0) >= 0.6:
                    flag = f'not in confirmed XI but sim p_start {pst}'
                elif n in xi and pst is not None and (pst < 0.4):
                    flag = f'in confirmed XI but sim p_start {pst}'
            if flag:
                r['lineup_flag'] = flag
                out['conflicts'].append({'side': s, 'name': r.get('name'), 'sim_min': mins, 'flag': flag, 'action': "agent re-weights this player's props/legs (sim not re-run); material = starter or 20+ min"})
    out['material_change'] = any(((c.get('sim_min') or 0) >= 20 or 'XI' in c['flag'] for c in out['conflicts']))
    if not out['confirmed_xi'] and (not nba):
        out['note'] = 'XI not posted yet (ESPN posts ~T-60); packet fires earlier -> re-check before betting'
    pkg['lineup_check'] = out

def packet_extras_context(pkg, g, sm):
    c = {'source': 'ESPN summary', 'last_five': {}, 'head_to_head': [], 'rest': {}, 'ats': {}}
    gd = None
    try:
        gd = datetime.fromisoformat(str((sm.get('header') or {}).get('competitions', [{}])[0].get('date')).replace('Z', '+00:00'))
    except (ValueError, IndexError, TypeError):
        pass
    for blk in sm.get('lastFiveGames') or []:
        s = _side_of((blk.get('team') or {}).get('displayName'), pkg, g, (blk.get('team') or {}).get('abbreviation')) or '?'
        ev = [{'date': e.get('gameDate'), 'vs': (e.get('atVs') or '') + ' ' + ((e.get('opponent') or {}).get('abbreviation') or ''), 'result': e.get('gameResult'), 'score': e.get('score')} for e in blk.get('events') or []]
        c['last_five'][s] = ev
        if ev and gd:
            try:
                last = max((datetime.fromisoformat(x['date'].replace('Z', '+00:00')) for x in ev if x.get('date')))
                rd = (gd.date() - last.date()).days - 1
                c['rest'][s] = {'rest_days': rd, 'back_to_back': rd == 0}
            except ValueError:
                pass
    for blk in sm.get('headToHeadGames') or []:
        c['head_to_head'] += [{'date': e.get('gameDate'), 'score': e.get('score'), 'result_for': (blk.get('team') or {}).get('abbreviation'), 'res': e.get('gameResult')} for e in (blk.get('events') or [])[:5]]
    if sm.get('seasonseries'):
        c['season_series'] = [x.get('summary') for x in sm['seasonseries']]
    for blk in sm.get('againstTheSpread') or []:
        s = _side_of((blk.get('team') or {}).get('displayName'), pkg, g, (blk.get('team') or {}).get('abbreviation')) or '?'
        c['ats'][s] = {r.get('type') or r.get('name'): r.get('summary') for r in blk.get('records') or []}
    pkg['context_extra'] = c

def packet_extras__nv(*odds):
    imp = []
    for o in odds:
        try:
            o = float(o)
        except (TypeError, ValueError):
            return None
        imp.append(100 / (o + 100) if o > 0 else -o / (-o + 100))
    t = sum(imp)
    return [round(x / t, 4) for x in imp] if t else None

def book(pkg, g, sm):
    pcs = sm.get('pickcenter') or []
    if not pcs:
        pkg['book'] = {'source': 'ESPN pickcenter', 'note': 'no odds listed'}
        return
    p = pcs[0]
    h, a = (p.get('homeTeamOdds') or {}, p.get('awayTeamOdds') or {})
    out = {'source': f'ESPN pickcenter ({(p.get('provider') or {}).get('name')})', 'books': len(pcs), 'note': 'single listed book, no-vig; not a multi-book consensus (no free consensus feed wired)', 'details': p.get('details'), 'spread_home': p.get('spread'), 'total': p.get('overUnder')}
    dr = (p.get('drawOdds') or {}).get('moneyLine')
    nv = packet_extras__nv(h.get('moneyLine'), a.get('moneyLine'), dr) if dr is not None else packet_extras__nv(h.get('moneyLine'), a.get('moneyLine'))
    if nv:
        out['ml_novig'] = dict(zip(('home', 'away', 'draw'), nv))
    ou = packet_extras__nv(p.get('overOdds'), p.get('underOdds'))
    out['total_over_novig'] = ou[0] if ou else 0.5 if p.get('overUnder') is not None else None
    sp = packet_extras__nv(h.get('spreadOdds'), a.get('spreadOdds'))
    out['spread_home_cover_novig'] = sp[0] if sp else 0.5 if p.get('spread') is not None else None
    pkg['book'] = out

def packet_extras__jl(x):
    try:
        return json.loads(x) if isinstance(x, str) else x or []
    except ValueError:
        return []

def polymarket(pkg, g):
    out = {'source': 'gamma-api.polymarket.com (public, read-only)', 'markets': [], 'event': None}
    slug = ((pkg.get('market') or {}).get('polymarket') or {}).get('slug')
    hn, an = (packet_extras_norm(g.get('home_name')), packet_extras_norm(g.get('away_name')))
    ev = None
    if slug:
        r = packet_extras__get(f'{GAMMA}/events?slug={slug}')
        ev = r[0] if r else None
    if not ev:
        tag = 'nba' if g.get('lane') == 'nba' else {'epl': 'epl', 'la_liga': 'la-liga', 'bundesliga': 'bundesliga', 'ligue_1': 'ligue-1', 'serie_a': 'serie-a', 'mls': 'mls'}.get(g.get('league'))
        day = str(g.get('tip') or pkg.get('date') or '')[:10]
        for e in packet_extras__get(f'{GAMMA}/events?tag_slug={tag}&closed=false&limit=300') if tag else []:
            t = packet_extras_norm(e.get('title'))
            if hn.split()[-1:] and an.split()[-1:] and (hn.split()[-1] in t) and (an.split()[-1] in t) and (not day or day in (e.get('slug') or '') or day in str(e.get('endDate'))[:10] or (day in str(e.get('startTime'))[:10])):
                ev = e
                break
    if not ev:
        out['note'] = 'no Polymarket event found'
        pkg['polymarket'] = out
        return {}
    out['event'] = ev.get('slug')
    idx = {}
    for m in ev.get('markets') or []:
        if m.get('closed'):
            continue
        oc, pr = (packet_extras__jl(m.get('outcomes')), [float(x) for x in packet_extras__jl(m.get('outcomePrices')) or []])
        q = m.get('question') or ''
        row = {'q': q, 'outcomes': dict(zip(oc, pr)), 'line': m.get('line'), 'type': m.get('sportsMarketType'), 'bid': m.get('bestBid'), 'ask': m.get('bestAsk'), 'liquidity': m.get('liquidityNum')}
        out['markets'].append(row)
        if re.match('^\\s*\\d\\s*[HQ]\\b', q):
            continue
        qn = packet_extras_norm(q)
        yes = row['outcomes'].get('Yes')
        ln = m.get('line')
        mm = re.search('(-?\\d+\\.5)', q)
        ln = float(ln) if ln is not None else float(mm.group(1)) if mm else None
        pm = re.match('^(.+?):\\s*(.+?)\\s+O/U\\s+(-?[\\d.]+)', q)
        if pm and (not pm.group(1).lower().startswith(('spread', 'total'))) and (' vs' not in pm.group(1)):
            stw = pm.group(2).lower()
            st = 'pra' if '+' in stw else 'pts' if 'point' in stw else 'reb' if 'rebound' in stw else 'ast' if 'assist' in stw else 'tpm' if 'three' in stw or '3' in stw else stw
            idx['prop', packet_extras_norm(pm.group(1)), st, float(pm.group(3))] = row['outcomes'].get('Over', yes)
        elif 'o/u' in qn or (row['type'] or '').startswith('total'):
            if ln is not None:
                idx.setdefault(('total', ln), row['outcomes'].get('Over', yes))
        elif 'spread' in qn and ln is not None:
            sm_ = re.search('spread:?\\s*(.+?)\\s*\\((-?[\\d.]+)\\)', q, re.I)
            if sm_ and len(row['outcomes']) == 2:
                named, sl = (packet_extras_norm(sm_.group(1)), float(sm_.group(2)))
                for o, p_ in row['outcomes'].items():
                    idx['spread', packet_extras_norm(o), sl if packet_extras_norm(o) == named else -sl] = p_
        elif yes is not None and ('win' in qn or 'draw' in qn):
            if 'draw' in qn:
                idx['ml', 'draw'] = yes
            else:
                for s, n in (('home', hn), ('away', an)):
                    if n.split()[-1:] and n.split()[-1] in qn:
                        idx['ml', s] = yes
        elif len(row['outcomes']) == 2 and (not yes):
            for o, p_ in row['outcomes'].items():
                s = _side_of(o, pkg, g)
                if s:
                    idx['ml', s] = p_
    out['indexed'] = len(idx)
    pkg['polymarket'] = out
    return idx

def _runs(pkg):
    src = pkg.get('sim_source') or (pkg.get('coverage') or {}).get('sim_source')
    try:
        d = json.loads(Path(src).read_text(encoding='utf-8')) if src else {}
        rp = d.get('runs_path')
        if rp and Path(rp).exists():
            return json.loads(Path(rp).read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        pass
    return None

def _soccer_p(u, pkg, R, inv):
    """sim P(YES) for one unmatched soccer market from per-run rows (or score_dist for full-time score)."""
    tk = u['ticker']
    ser = u.get('series') or ''
    tail = tk.rsplit('-', 1)[-1]
    suf = re.sub('^KX[A-Z0-9]*?(1H|2H|SCORE|FIRSTGOAL)', '\\1', ser) if re.search('(1H|2H|SCORE|FIRSTGOAL)', ser) else ser
    st = u.get('strike')
    runs = (R or {}).get('runs')

    def frac(fn):
        if not runs:
            return None
        return round(sum((1 for r in runs if fn(r))) / len(runs), 4)
    m = re.fullmatch('([A-Z]+)(\\d+)([A-Z]+)(\\d+)', tail)
    if suf in ('SCORE', '1HSCORE') and m:
        a1, g1, a2, g2 = (m.group(1), int(m.group(2)), m.group(3), int(m.group(4)))
        s1 = inv.get(a1)
        s2 = inv.get(a2)
        if not (s1 and s2):
            return (None, 'abbr not mapped')
        hg, ag = (g1, g2) if s1 == 'home' else (g2, g1)
        if suf == 'SCORE':
            sd = pkg.get('sim_score_dist') or {}
            if isinstance(sd, dict) and sd:
                tot = sum(sd.values())
                return (round(sd.get(f'{hg}-{ag}', 0) / tot, 4), 'score_dist')
            return (frac(lambda r: r[0] == hg and r[1] == ag), 'runs')
        return (frac(lambda r: r[2] == hg and r[3] == ag), 'runs')
    half = '1H' if suf.startswith('1H') else '2H' if suf.startswith('2H') else None
    if half:
        H = (lambda r: (r[2], r[3])) if half == '1H' else lambda r: (r[0] - r[2], r[1] - r[3])
        kind = suf[2:]
        team = next((inv[a] for a in sorted(inv, key=len, reverse=True) if tail.startswith(a)), None)
        if kind == '':
            if tail in ('TIE', 'DRAW'):
                return (frac(lambda r: H(r)[0] == H(r)[1]), 'runs')
            return (frac(lambda r: H(r)[0] > H(r)[1] if team == 'home' else H(r)[1] > H(r)[0]), 'runs') if team else (None, 'team?')
        if kind == 'TOTAL' and st is not None:
            return (frac(lambda r: sum(H(r)) > st), 'runs')
        if kind == 'SPREAD' and team and (st is not None):
            return (frac(lambda r: (H(r)[0] - H(r)[1] if team == 'home' else H(r)[1] - H(r)[0]) > st), 'runs')
        if kind == 'BTTS':
            return (frac(lambda r: H(r)[0] > 0 and H(r)[1] > 0), 'runs')
    if suf == 'FIRSTGOAL':
        if tail == 'NOGOAL':
            return (frac(lambda r: r[0] + r[1] == 0), 'runs')
        nm = packet_extras_norm((u.get('label') or '').split(':')[0])
        return (frac(lambda r: bool(r[4]) and r[4] != 'OG' and (packet_extras_norm(r[4].split('|', 1)[1]) == nm)), 'runs')
    return (None, 'no sim stat')

def unmatched(pkg, g, R):
    un = pkg.get('unmatched_markets') or []
    inv = {v: k for k, v in ((pkg.get('kalshi') or {}).get('kalshi_abbr') or {}).items()}
    n = 0
    for u in un:
        if g.get('lane') == 'nba':
            u['sim_p'] = None
            u['sim_note'] = 'sim keeps final score + player totals only (no quarter/half split)'
            continue
        try:
            p, how = _soccer_p(u, pkg, R, inv)
        except Exception as e:
            p, how = (None, type(e).__name__)
        u['sim_p'] = p
        u['sim_note'] = how if p is not None else how if R else f'{how}; no per-run sidecar for this sim (pre-upgrade sim)'
        n += p is not None
    if R and g.get('lane') != 'nba':
        runs = R['runs']
        for side, rows in (pkg.get('players_table') or {}).items():
            for r in rows if isinstance(rows, list) else []:
                k = r.get('kalshi')
                if not isinstance(k, dict):
                    continue
                nm = r.get('name')
                for x in k.get('goal') or []:
                    if x.get('sim_p') is None:
                        thr = int(float(x.get('strike') or 0.5) + 0.5) or 1
                        x['sim_p'] = round(sum((1 for rr in runs if (rr[5].get(side, {}).get(nm) or [0])[0] >= thr)) / len(runs), 4)
                        x['sim_note'] = 'runs'
                for x in k.get('first_goal') or []:
                    if x.get('sim_p') is None:
                        x['sim_p'] = round(sum((1 for rr in runs if rr[4] == f'{side}|{nm}')) / len(runs), 4)
                        x['sim_note'] = 'runs'
    pkg['unmatched_sim'] = {'priced': n, 'of': len(un), 'runs_sidecar': bool(R)}

def price_moves(pkg):
    try:
        seen = json.loads(packet_extras_SEEN.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        seen = {}
    now = packet_extras__now()

    def fn(o):
        t = o['ticker']
        if t not in seen:
            seen[t] = {'yes_bid': o.get('yes_bid'), 'yes_ask': o.get('yes_ask'), 'at': now}
        op = seen[t]
        o['open'] = op
        try:
            o['move_c'] = (o.get('yes_ask') or 0) - (op.get('yes_ask') or 0) if op.get('yes_ask') is not None and o.get('yes_ask') is not None else None
        except TypeError:
            o['move_c'] = None
        o['now_at'] = now
    _walk(pkg, fn)
    packet_extras_SEEN.parent.mkdir(parents=True, exist_ok=True)
    tmp = packet_extras_SEEN.with_suffix('.tmp')
    tmp.write_text(json.dumps(seen), encoding='utf-8')
    os.replace(tmp, packet_extras_SEEN)

def _book(t):
    d = packet_extras__get(f'{KAPI}/markets/{t}/orderbook?depth=3', timeout=8)
    ob = d.get('orderbook_fp') or d.get('orderbook') or {}

    def lv(k):
        xs = ob.get(k) or ob.get(k + '_dollars') or []
        out = []
        for p, s in xs:
            p = float(p)
            p = p * 100 if p <= 1 and '.' in str(p) else p
            out.append([int(round(p)), float(s)])
        return sorted(out, key=lambda x: -x[0])[:3]
    yb, nb = (lv('yes'), lv('no'))
    return {'yes_bids': yb, 'yes_asks': [[100 - p, s] for p, s in nb]}

def depth(pkg, edge_c=3, cap=60):
    cands = []

    def fn(o):
        sp = o.get('sim_p')
        if not isinstance(sp, (int, float)):
            return
        ya, yb = (o.get('yes_ask'), o.get('yes_bid'))
        e = max(sp * 100 - ya if ya else -99, (1 - sp) * 100 - (100 - yb) if yb else -99)
        if e >= edge_c:
            cands.append((e, o))
    _walk(pkg, fn)
    cands.sort(key=lambda x: -x[0])
    sel = cands[:cap]
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda c: _safe(_book, c[1]['ticker']), sel))
    for (e, o), r in zip(sel, res):
        o['depth'] = r
        o['edge_c'] = round(e, 1)
    pkg['depth_info'] = {'markets_with_edge': len(cands), 'fetched': len(sel), 'edge_c': edge_c, 'levels': 3}

def _safe(f, *a):
    try:
        return f(*a)
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'}

def learnings(pkg):
    out = {}
    for s, p in (pkg.get('team_learnings') or {}).items():
        try:
            txt = Path(p).read_text(encoding='utf-8')
        except (OSError, TypeError):
            continue
        ex = {}
        for sec in ('Hypotheses', 'Projection adjustments vs sim'):
            m = re.search('^## ' + re.escape(sec) + '\\s*\\n(.*?)(?=^## |\\Z)', txt, re.S | re.M)
            ls = [l.strip() for l in (m.group(1) if m else '').splitlines() if l.strip() and (not l.strip().startswith('('))]
            ex[sec] = ls[-15:] or ['(none yet)']
        out[s] = ex
    pkg['learnings_excerpt'] = out

def packet_extras__classify(o, pkg, g):
    t = o['ticker']
    ser = t.split('-')[0]
    lab = o.get('label') or o.get('yes_sub_title') or o.get('line') or ''
    side = o.get('team') or (o.get('side') if o.get('side') in ('home', 'away') else None) or _side_of(lab or o.get('side_label') or '', pkg, g)
    if ser.endswith('GAME'):
        return ('ml', 'draw' if t.endswith(('-TIE', '-DRAW')) else side)
    st = o.get('strike') if o.get('strike') is not None else o.get('floor_strike')
    if ser.endswith('SPREAD') and '1H' not in ser and ('2H' not in ser):
        return ('spread', side, st)
    if ser.endswith('TOTAL') and (not ser.endswith('TEAMTOTAL')) and ('1H' not in ser) and ('2H' not in ser):
        return ('total', st)
    return None

def lines(pkg, g, pidx):
    bk = pkg.get('book') or {}
    rows = []
    seen = set()

    def fn(o):
        t = o['ticker']
        if t in seen:
            return
        seen.add(t)
        c = packet_extras__classify(o, pkg, g)
        poly = book_p = None
        if c and c[0] == 'ml':
            poly = pidx.get(('ml', c[1]))
            book_p = (bk.get('ml_novig') or {}).get(c[1])
        elif c and c[0] == 'total' and (c[1] is not None):
            poly = pidx.get(('total', float(c[1])))
            if bk.get('total') is not None and abs(float(bk['total']) - float(c[1])) < 0.01:
                book_p = bk.get('total_over_novig')
        elif c and c[0] == 'spread' and (c[2] is not None):
            nm = packet_extras_norm(g.get(f'{c[1]}_name') or '')
            poly = next((v for k, v in pidx.items() if k[0] == 'spread' and abs(k[2] + float(c[2])) < 0.01 and nm.split()[-1:] and (nm.split()[-1] in k[1])), None)
            sh = bk.get('spread_home')
            if sh is not None and c[1] == 'home' and (abs(-float(sh) - float(c[2])) < 0.01):
                book_p = bk.get('spread_home_cover_novig')
        else:
            lab = packet_extras_norm((o.get('label') or '').split(':')[0])
            mm = re.search(':\\s*(\\d+)\\+', o.get('label') or '')
            if lab and mm:
                ln = float(mm.group(1)) - 0.5
                ser = t.split('-')[0]
                st = next((v for k_, v in (('PTS', 'pts'), ('REB', 'reb'), ('AST', 'ast'), ('3PT', 'tpm'), ('PRA', 'pra')) if ser.endswith(k_)), None)
                poly = next((v for k, v in pidx.items() if k[0] == 'prop' and k[3] == ln and (st is None or k[2] == st) and k[1] and (k[1] == lab or (k[1].split()[-1:] == lab.split()[-1:] and k[1][:1] == lab[:1]))), None)
        o['poly_p'] = poly
        o['book_p'] = book_p
        mid = (o['yes_bid'] + o['yes_ask']) / 200 if o.get('yes_bid') is not None and o.get('yes_ask') is not None else None
        ps = {'kalshi_mid': mid, 'poly': poly, 'book': book_p, 'sim': o.get('sim_p')}
        av = {k: v for k, v in ps.items() if isinstance(v, (int, float))}
        div = None
        if len(av) >= 2:
            k1 = max(av, key=av.get)
            k2 = min(av, key=av.get)
            if av[k1] - av[k2] >= DIV:
                div = f'{k1} {av[k1]:.2f} vs {k2} {av[k2]:.2f}'
        o['divergence'] = div
        rows.append({'ticker': t, 'label': o.get('label') or o.get('title'), 'kalshi_bid': o.get('yes_bid'), 'kalshi_ask': o.get('yes_ask'), 'poly_p': poly, 'book_p': book_p, 'sim_p': o.get('sim_p'), 'open_ask': (o.get('open') or {}).get('yes_ask'), 'open_at': (o.get('open') or {}).get('at'), 'move_c': o.get('move_c'), 'depth': o.get('depth'), 'divergence': div})
    _walk({k: v for k, v in pkg.items() if k not in ('lines', 'unmatched_markets')}, fn)
    _walk(pkg.get('unmatched_markets') or [], fn)
    pkg['lines'] = rows
    pkg['venue_coverage'] = {'lines': len(rows), 'with_poly': sum((r['poly_p'] is not None for r in rows)), 'with_book': sum((r['book_p'] is not None for r in rows)), 'with_sim': sum((r['sim_p'] is not None for r in rows)), 'divergent': sum((bool(r['divergence']) for r in rows)), 'threshold': DIV}

def enrich(pkg, g):
    errs = {}
    t = packet_extras__tun()
    sm = None
    try:
        sm = _summary(g)
    except Exception as e:
        errs['espn'] = f'{type(e).__name__}: {e}'
    if sm:
        for name, f in (('lineups', lineups), ('context', packet_extras_context), ('book', book)):
            try:
                f(pkg, g, sm)
            except Exception as e:
                errs[name] = f'{type(e).__name__}: {e}'
    R = None
    if g.get('lane') != 'nba':
        try:
            R = _runs(pkg)
        except Exception as e:
            errs['runs'] = str(e)
    pkg['sim_runs_info'] = {'soccer_runs': len(R['runs']) if R else 0, 'keys': (R or {}).get('keys')} if g.get('lane') != 'nba' else {'nba': 'per-run player samples already in sim.json player_runs (combo_price.load)'}
    for name, f in (('unmatched', lambda: unmatched(pkg, g, R)), ('price_moves', lambda: price_moves(pkg)), ('depth', lambda: depth(pkg, int(t.get('depth_edge_c', 3)), int(t.get('depth_max_markets', 60)))), ('learnings', lambda: learnings(pkg))):
        try:
            f()
        except Exception as e:
            errs[name] = f'{type(e).__name__}: {e}'
    pidx = {}
    try:
        pidx = polymarket(pkg, g)
    except Exception as e:
        errs['polymarket'] = f'{type(e).__name__}: {e}'
    try:
        lines(pkg, g, pidx)
    except Exception as e:
        errs['lines'] = f'{type(e).__name__}: {e}'
    try:
        pass
        pkg['book_multi'] = game(g)
    except Exception as e:
        errs['odds_api'] = f'{type(e).__name__}: {e}'
    try:
        pass
        errs.update({f'ctx_{k}': v for k, v in context_more_add(pkg, g).items()})
    except Exception as e:
        errs['context_more'] = f'{type(e).__name__}: {e}'
    if g.get('lane') == 'nba':
        try:
            pass
            errs.update({f'nba_{k}': v for k, v in packet_nba_extras_add(pkg, g).items()})
        except Exception as e:
            errs['nba_extras'] = f'{type(e).__name__}: {e}'
    pkg['rfq_quote'] = {'how': "write a {type:'quote', id, legs:[{ticker, side}]} request to order_intake (comms\\orders); receipt carries combo ticker + combo bid/ask + best RFQ maker price; counts toward the weekly cap", 'auto_in_packet': False}
    try:
        pass
        pkg['your_history'] = history_block(pkg)
    except Exception as e:
        errs['your_history'] = f'{type(e).__name__}: {e}'
    try:
        coach_first(pkg)
    except Exception as e:
        errs['coach_first'] = f'{type(e).__name__}: {e}'
    pkg['extras_errors'] = errs
    pkg['extras_at'] = packet_extras__now()
    return pkg
TOP_KEYS = ['coach_first', 'game_confidence', 'coach_mode', 'coached_game', 'coached_mc', 'cards', 'id', 'decision', 'decision_owner', 'game', 'game_key']

def coach_first(pkg, top=6):
    """Coach-led packet (2026-10-30). The coached game (Grok vs Gork, coaches game-planned against the sim)
    is read FIRST; the raw 1000-run sim stays below as the scouting baseline. Adds a summary + reorders keys.
    Removes nothing."""
    _sk = str(pkg.get('sector') or '').lower() == 'soccer' or str(pkg.get('game_key') or '').startswith('soccer:')
    if _sk and isinstance(pkg.get('coach_first'), dict) and ('coach_mode' not in pkg['coach_first']):
        try:
            pass
            teams = tuple((x for x in (pkg.get('home_abbr'), pkg.get('away_abbr'), pkg.get('home'), pkg.get('away')) if x))
            names = tuple((r.get('name') for s in ('home', 'away') for r in pkg.get(f'box_{s}') or [] if isinstance(r, dict)))
            pkg['coach_first']['model_scoreboard'] = model_scoreboard_brief('soccer', teams, names)
        except Exception as e:
            pkg['coach_first']['model_scoreboard'] = {'error': f'{type(e).__name__}: {e}'}
        return pkg
    cg, mc = (pkg.get('coached_game') or {}, pkg.get('coached_mc') or {})
    on = pkg.get('coach_mode', 'on') != 'off' and bool(cg or mc)

    single = cg.get('layer') == 'COACHED_GAME'

    def sheet(side):
        # 2026-11-12: the coached read is the ONE coached game (integer box); coached MC only for old packets
        sim = {r.get('name'): r for r in pkg.get(f'box_{side}') or [] if isinstance(r, dict)}
        src = (cg.get(f'lines_{side}') or []) if (single or not mc) else (mc.get(f'box_{side}') or [])
        rows = sorted((r for r in src if isinstance(r, dict)), key=lambda r: -(r.get('pts') or 0))[:top]
        out = []
        for r in rows:
            s = sim.get(r.get('name')) or {}
            out.append({'name': r.get('name'), **{k: r.get(k) for k in ('min', 'pts', 'reb', 'ast', 'tpm')}, 'vs_sim': {k: round((r.get(k) or 0) - (s.get(k) or 0), 1) if s else None for k in ('min', 'pts', 'reb', 'ast')}})
        return out
    exp = pkg.get('expectation') or {}

    def _m(x):
        return x.get('mean') if isinstance(x, dict) else x
    pkg['coach_first'] = {'read_order': ('1) the ONE coached game (this block, coached_game: integer final, pregame plans, every timeout revision) 2) raw 1000-sim MC below' if single else '1) coach game (this block, coached_game, coached_mc) 2) raw sim below') + ' (expectation, box_*, score_pairs) 3) market + context. Bet off the coached read; note any coach-vs-sim or sim-vs-market disagreement.', 'coach_layer': 'COACHED_GAME (one game)' if single else ('COACHED_MC' if mc else None), 'coach_identity': cg.get('coach_identity'), 'timeout_calls': len(cg.get('timeout_calls') or []) if single else None, 'coach_mode': 'on' if on else 'off', 'matchup': (cg.get('sides') or {}).get('matchup') and {'grok': (cg.get('sides') or {}).get('grok'), 'gork': (cg.get('sides') or {}).get('gork')}, 'coached_game_final': cg and {'home': cg.get('home_score'), 'away': cg.get('away_score'), 'winner': cg.get('winner')}, 'coached_mc': mc and {'win_prob_home': mc.get('win_prob_home'), 'margin': _m(mc.get('margin_home_minus_away')), 'total': _m(mc.get('total'))}, 'raw_sim': {'win_prob_home': exp.get('win_prob_home'), 'margin': _m(exp.get('margin_home_minus_away')), 'total': _m(exp.get('total'))}, 'coach_vs_sim': (mc and exp) and {'win_prob_home_delta': round((mc.get('win_prob_home') or 0) - (exp.get('win_prob_home') or 0), 3) if mc.get('win_prob_home') is not None and exp.get('win_prob_home') is not None else None}, 'prop_sheet': {'home': sheet('home'), 'away': sheet('away'), 'source': 'coached_game.lines (one game)' if (single or not mc) else 'coached_mc.box'} if (mc or cg) else None, 'note': None if on else 'coach mode off or no coached game: read the raw sim'}
    if isinstance(pkg.get('game_confidence'), dict):
        gc = pkg['game_confidence']
        pkg['coach_first']['confidence'] = {k: gc.get(k) for k in ('score', 'fade', 'fade_cut', 'pick', 'read')}
    try:
        pass
        lab = str((pkg.get('game') or {}).get('label') or pkg.get('label') or '')
        teams = tuple((x.strip().split()[0] for x in lab.split(' @ '))) if ' @ ' in lab else ()
        sport = 'soccer' if _sk or 'soccer' in str(pkg.get('kind') or pkg.get('what') or '').lower() else 'nba'
        names = tuple((r.get('name') for s in ('home', 'away') for r in pkg.get(f'box_{s}') or [] if isinstance(r, dict)))
        pkg['coach_first']['model_scoreboard'] = model_scoreboard_brief(sport, teams, names)
    except Exception as e:
        pkg['coach_first']['model_scoreboard'] = {'error': f'{type(e).__name__}: {e}'}
    items = list(pkg.items())
    pkg.clear()
    for k in TOP_KEYS:
        for kk, v in items:
            if kk == k:
                pkg[kk] = v
    for kk, v in items:
        if kk not in pkg:
            pkg[kk] = v
    return pkg

def packet_extras_cli():
    pass
    p = Path(sys.argv[1])
    d = json.loads(p.read_text(encoding='utf-8'))
    g = next((x for x in slate_games() if x['key'] == sys.argv[2]), {'key': sys.argv[2]})
    enrich(d, g)
    o = p.with_name(p.stem + '.extras_test.json')
    o.write_text(json.dumps(d, indent=1, default=str), encoding='utf-8')
    print(json.dumps({k: d.get(k) for k in ('extras_errors', 'venue_coverage', 'unmatched_sim', 'depth_info', 'sim_runs_info')}, default=str))
    print(json.dumps((d.get('lineup_check') or {}).get('conflicts'), default=str)[:800])
    print(json.dumps(d.get('book'), default=str)[:500])
    print(json.dumps(d.get('context_extra'), default=str)[:600])
    print(json.dumps({'poly': (d.get('polymarket') or {}).get('event'), 'n': len((d.get('polymarket') or {}).get('markets') or []), 'idx': (d.get('polymarket') or {}).get('indexed')}))

# =============================================================================
# SECTION lineup_lock  (from sub_bots/lineup_lock.py)
# =============================================================================
"""lineup_lock.py - 2026-10-26: fresh player settings before every sim + lineup lock after the packet.

ROOT CAUSE (why sims kept running on stale player settings): the basketball updater (basketball\\micro\\updater.py,
status / depth / recent_minutes / roles + per-game pretip 90..0 min and lineups 35..0 min) and the soccer updater
(soccer\\micro\\sc_updater.py, injuries / mdsquads / roles + lineups 75..0 min with auto re-run) only run as daemon threads
INSIDE the Line Bookie menu (line_bookie.py). The headless cadence loop never started them and its warm-up only re-pulled
the injury feed, so whenever the menu was closed (all of 2026-10-26) rosters/roles/minutes/lineups were never refreshed.
Fix: cadence.run() starts updater.Background (it also drives the soccer updater every 10 min), warm-up forces a refresh
for both teams and logs what changed, and a 'lineup' step polls confirmed lineups and re-sims on a material change.

refresh(g)            warm-up: force-refresh both teams, log changes -> logs\\warmup_refresh.jsonl
confirmed(g)          {"status": "confirmed"|"projected", ...} (NBA pretip.json via lineups job; soccer ESPN XI)
diff(g, packet_path)  material differences between the confirmed lineup and what the packet's sim assumed
stamp(path, **kw)     atomic rewrite of a packet with extra fields (lineup_status ...)"""
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
BB = ROOT / 'basketball' / 'micro'
SC = ROOT / 'soccer' / 'micro'
for _p in (BB, SC):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))
lineup_lock_LOG = ROOT / 'logs' / 'warmup_refresh.jsonl'
_last_poll = {}

def lineup_lock__now():
    return datetime.now().astimezone()

def lineup_lock__jl(row):
    lineup_lock_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(lineup_lock_LOG, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, default=str) + '\n')

def lineup_lock__fp(paths):
    out = {}
    for p in paths:
        try:
            out[str(p.relative_to(ROOT))] = hashlib.md5(p.read_bytes()).hexdigest()[:10]
        except (OSError, ValueError):
            pass
    return out

def _nba_snap(g):
    import injury_sync as IS
    st = {}
    for t in (g['home'], g['away']):
        try:
            st.update({f'{t}:{k}': v.get('status') for k, v in IS.team_live(t).items()})
        except Exception:
            pass
    files = [f for t in (g['home'], g['away']) for f in (ROOT / 'basketball' / 'data' / 'teams' / t).glob('*.json')]
    return (st, lineup_lock__fp(files))

def _soccer_files(g):
    lg = g.get('league')
    out = []
    for t in (g['home'], g['away']):
        d = SC.parent / 'data' / str(lg) / str(t)
        out += list(d.glob('*.json')) if d.exists() else []
    return out

REFRESH_TIMEOUT_S = 300                     # cap on one data-refresh subprocess (was 25 min, inside the tick)
_REFRESH_RUNNING = {}
_REFRESH_LOCK = __import__('threading').Lock()
_REFRESH_LANE_LOCKS = {}
_REFRESH_HALT = __import__('threading').Event()   # set on stop: queued/background refreshes start nothing new
_SOCCER_JOB_LAST = {}
_ATEXIT_DATA_STOP = []
SOCCER_JOB_REUSE_S = 10 * 60
_DATA_CHILD_MARKERS = ('updater.py', 'nba_refresh.py', 'team_tracker.py')


def _stop_data_children(grace=5.0):
    """On a stop: end the data-updater processes this loop started (and their own children), so nothing keeps
    running after 'stopped'. Only updater-type processes are touched; returns how many were stopped."""
    try:
        import psutil
        me = psutil.Process()
        kids = [c for c in me.children(recursive=True)
                if any(m in ' '.join(c.cmdline() or []) for m in _DATA_CHILD_MARKERS)]
    except Exception as ex:
        lb_warn('stop data children', ex)
        return 0
    for c in kids:
        try:
            c.terminate()
        except Exception:
            pass
    try:
        _gone, alive = psutil.wait_procs(kids, timeout=grace)
        for c in alive:
            try:
                c.kill()
            except Exception:
                pass
    except Exception as ex:
        lb_warn('stop data children wait', ex)
    return len(kids)


def _refresh_timeout_s():
    try:
        return max(30, int(os.environ.get('LB_REFRESH_TIMEOUT_S') or REFRESH_TIMEOUT_S))
    except ValueError:
        return REFRESH_TIMEOUT_S


def refresh_bg(g):
    """Run refresh(g) on a background thread (one per game at a time) so the scheduler tick and the heartbeat
    keep going while the data updaters run. Returns at once with what it did."""
    import threading
    k = g.get('key')
    with _REFRESH_LOCK:
        th = _REFRESH_RUNNING.get(k)
        if th is not None and th.is_alive():
            return {'status': 'already_running', 'key': k}

        lane_lock = _REFRESH_LANE_LOCKS.setdefault(g.get('lane') or '?', threading.Lock())

        def _run():
            try:
                with lane_lock:            # one refresh per lane at a time: the updaters share the same data files
                    if not _REFRESH_HALT.is_set():
                        refresh(g)
            except Exception as ex:
                lb_warn(f'background refresh {k}', ex)
            finally:
                with _REFRESH_LOCK:
                    _REFRESH_RUNNING.pop(k, None)
        th = threading.Thread(target=_run, name=f'lb_refresh_{k}', daemon=True)
        _REFRESH_RUNNING[k] = th
        th.start()
    return {'status': 'started_in_background', 'key': k, 'timeout_s': _refresh_timeout_s()}


def refresh(g):
    """Warm-up (T-180): force the sim's own updaters for both teams; log what changed. Never raises."""
    row = {'key': g['key'], 'at': lineup_lock__now().isoformat(timespec='seconds'), 'jobs': {}}
    try:
        if g['lane'] == 'nba':
            import updater as UP
            s0, f0 = _nba_snap(g)
            teams = f'{g['home']},{g['away']}'
            for job, kw in (('pretip', {'teams': teams}), ('recent_minutes', {}), ('roles_trigger', {'tries': 1})):
                if _REFRESH_HALT.is_set():
                    row['jobs'][job] = {'ok': False, 'msg': 'stopped'}
                    continue
                ok, msg = UP.run_job(job, quiet=True, **kw)
                row['jobs'][job] = {'ok': ok, 'msg': str(msg)[:200]}
            s1, f1 = _nba_snap(g)
            row['status_changes'] = {k: [s0.get(k), s1.get(k)] for k in set(s0) | set(s1) if s0.get(k) != s1.get(k)}
            row['files_changed'] = sorted((k for k in set(f0) | set(f1) if f0.get(k) != f1.get(k)))
        else:
            f0 = lineup_lock__fp(_soccer_files(g))
            for job in ('injuries', 'mdsquads'):
                if _REFRESH_HALT.is_set():
                    row['jobs'][job] = {'ok': False, 'msg': 'stopped'}
                    continue
                last = _SOCCER_JOB_LAST.get(job)
                if last and time.time() - last < SOCCER_JOB_REUSE_S:
                    row['jobs'][job] = {'ok': True, 'msg': 'reused: ran for another game in the last 10 min'}
                    continue
                r = subprocess.run([sys.executable, str(SC / 'sc_updater.py'), '--job', job], cwd=str(SC), capture_output=True, text=True, timeout=_refresh_timeout_s())
                row['jobs'][job] = {'ok': r.returncode == 0, 'msg': (r.stdout or r.stderr or '')[-200:]}
                if r.returncode == 0:
                    _SOCCER_JOB_LAST[job] = time.time()
            f1 = lineup_lock__fp(_soccer_files(g))
            row['files_changed'] = sorted((k for k in set(f0) | set(f1) if f0.get(k) != f1.get(k)))
    except Exception as e:
        row['error'] = f'{type(e).__name__}: {e}'
    lineup_lock__jl(row)
    return row

def confirmed(g, poll=True):
    """Poll (rate-limited 4 min) and read the confirmed lineup."""
    k = g['key']
    if g['lane'] == 'nba':
        import updater as UP
        teams = f'{g['home']},{g['away']}|{g.get('event_id')}'
        if poll and time.time() - _last_poll.get(k, 0) > 240:
            _last_poll[k] = time.time()
            try:
                UP.run_job('lineups', teams=teams, quiet=True, tries=1)
            except Exception:
                pass
        out = {'status': 'confirmed', 'teams': {}}
        day = g['tip'].strftime('%Y-%m-%d')
        for t in (g['home'], g['away']):
            try:
                d = json.loads((ROOT / 'basketball' / 'data' / 'teams' / t / 'pretip.json').read_text(encoding='utf-8'))
            except (OSError, ValueError):
                d = {}
            ok = d.get('game_date') == day and str(d.get('lineup_status', '')).lower() == 'confirmed'
            out['teams'][t] = {'starters': list((d.get('starters') or {}).keys()), 'inactive': d.get('inactive') or [], 'status': d.get('lineup_status') if d.get('game_date') == day else 'none'}
            if not ok:
                out['status'] = 'projected'
        return out
    pass
    f = g.get('raw') or {}

    def _job_lineups():
        try:
            env = dict(os.environ, SC_NO_AUTORERUN='1')
            subprocess.run([sys.executable, '-c', 'import sys,sc_updater as U;U.job_lineups(*sys.argv[1:5])', str(f.get('league')), str(f.get('event')), str(f.get('home')), str(f.get('away'))], cwd=str(SC), env=env, capture_output=True, timeout=120)
        except Exception:
            pass
    if poll and time.time() - _last_poll.get(k, 0) > 240:
        _last_poll[k] = time.time()
        _job_lineups()
    sm = _summary(g) or {}
    xi = {}
    for blk in sm.get('rosters') or []:
        s = [(p.get('athlete') or {}).get('displayName') for p in blk.get('roster') or [] if p.get('starter')]
        if len(s) >= 10:
            xi[blk.get('homeAway')] = s
    if len(xi) == 2 and f.get('league') and f.get('event'):

        def _has(club):
            try:
                d = json.loads((SC.parent / 'data' / str(f.get('league')) / str(club) / 'pretip.json').read_text(encoding='utf-8'))
                return str(d.get('event_id')) == str(f.get('event')) and len(d.get('xi') or []) >= 10
            except (OSError, ValueError):
                return False
        miss = [c for c in (f.get('home'), f.get('away')) if not _has(c)]
        if miss:
            _job_lineups()
            lineup_lock__jl({'key': k, 'at': lineup_lock__now().isoformat(timespec='seconds'), 'pretip_sync': miss, 'after': [c for c in miss if not _has(c)]})
    return {'status': 'confirmed' if len(xi) == 2 else 'projected', 'xi': xi}

def _resolve_packet(packet_path):
    """Packet may already be in comms\\done\\packets (chair moved it) -> fall back there."""
    p = Path(packet_path)
    if not p.exists():
        alt = p.parent.parent / 'done' / 'packets' / p.name
        if alt.exists():
            return alt
    return p

def diff(g, packet_path, st):
    """-> list of material conflicts between confirmed lineup and the packet's sim."""
    pass
    try:
        pkg = json.loads(_resolve_packet(packet_path).read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return [{'flag': 'packet unreadable'}]
    out = []
    if g['lane'] == 'nba':
        for side, t in (('home', g['home']), ('away', g['away'])):
            info = st['teams'].get(t) or {}
            starters = {packet_extras_norm(n) for n in info.get('starters') or []}
            inactive = {packet_extras_norm(n if isinstance(n, str) else (n or {}).get('name')) for n in info.get('inactive') or []}
            rows = [r for r in pkg.get(f'box_{side}') or [] if isinstance(r, dict) and r.get('name')]
            for r in rows:
                n = packet_extras_norm(r['name'])
                m = r.get('min') or 0
                if n in inactive and m >= 10:
                    out.append({'side': side, 'name': r['name'], 'sim_min': m, 'flag': 'inactive but simmed'})
                elif starters and n in starters and (m < 18):
                    out.append({'side': side, 'name': r['name'], 'sim_min': m, 'flag': 'confirmed starter, sim gave < 18 min'})
            simmed = {packet_extras_norm(r['name']) for r in rows}
            for n in starters - simmed:
                out.append({'side': side, 'name': n, 'sim_min': 0, 'flag': 'confirmed starter not in sim box'})
        return out
    if all(((pkg.get('lineups') or {}).get(s) for s in ('home', 'away'))):
        return []
    for side, rows in (pkg.get('players_table') or {}).items():
        xi = {packet_extras_norm(n) for n in (st.get('xi') or {}).get(side) or []}
        if not xi or not isinstance(rows, list):
            continue
        for r in rows:
            n = packet_extras_norm(r.get('name'))
            ps = r.get('p_start')
            if ps is None:
                continue
            if n not in xi and ps >= 0.6:
                out.append({'side': side, 'name': r.get('name'), 'p_start': ps, 'flag': 'not in confirmed XI'})
            elif n in xi and ps < 0.4:
                out.append({'side': side, 'name': r.get('name'), 'p_start': ps, 'flag': 'in confirmed XI, sim had him on the bench'})
    return out

def injury_conflicts(g, packet_path):
    """NBA: live injury status vs sim minutes. Out/Doubtful >= 5 min -> zero; DTD/Questionable >= 24 min -> x0.75."""
    if g.get('lane') != 'nba':
        return []
    pass
    try:
        pkg = json.loads(_resolve_packet(packet_path).read_text(encoding='utf-8'))
        import injury_sync as IS
        live = {}
        for t in (g['home'], g['away']):
            live.update({packet_extras_norm(k): str(v.get('status') or '').lower() for k, v in IS.team_live(t).items()})
    except Exception:
        return []
    out = []
    for side in ('home', 'away'):
        for r in pkg.get(f'box_{side}') or []:
            if not isinstance(r, dict) or not r.get('name'):
                continue
            s = live.get(packet_extras_norm(r['name'])) or ''
            m = float(r.get('min') or 0)
            if s in ('out', 'doubtful') and m >= 5:
                out.append({'side': side, 'name': r['name'], 'status': s, 'sim_min': m, 'scaled_min': 0, 'action': 'zero'})
            elif s in ('day-to-day', 'day to day', 'questionable') and m >= 24:
                out.append({'side': side, 'name': r['name'], 'status': s, 'sim_min': m, 'scaled_min': round(m * 0.75, 1), 'action': 'scale'})
    return out

def lineup_lock_stamp(path, **kw):
    try:
        p = Path(path)
        d = json.loads(p.read_text(encoding='utf-8'))
        d.update(kw)
        readiness_attach(d)
        tmp = p.with_suffix('.tmp')
        tmp.write_text(json.dumps(d, indent=1, default=str), encoding='utf-8')
        os.replace(tmp, p)
    except (OSError, ValueError, TypeError) as ex:
        lb_warn(f'lineup stamp {path}', ex)

def _cm():
    try:
        pass
        return 'on' if coach_mode_on() else 'off'
    except Exception:
        return 'on'

def packet_update(g, old_packet, st, conflicts, new_packet=None, note=''):
    """Small follow-up packet in comms\\inbox (lineup confirmed after the packet went out)."""
    stamp_ = lineup_lock__now().strftime('%Y%m%d_%H%M%S')
    p = Path(P.comms_inbox) / f'line_bookie - packet_update_{g['key'].replace(':', '_')}_{stamp_}.json'
    d = {'kind': 'packet_update', 'game_key': g['key'], 'lineup_status': st.get('status'), 'lineup': st, 'conflicts': conflicts, 'material': bool(conflicts), 'coach_mode': _cm(), 'supersedes': old_packet, 'new_packet': new_packet, 'note': note, 'at': lineup_lock__now().isoformat(timespec='seconds')}
    base = readiness_json(new_packet or old_packet)
    for key in ('readiness_sources', 'bet_probability_layer', 'coach_status', 'coach_failed', 'prediction_lock'):
        if key in base:
            d[key] = base[key]
    if conflicts and not new_packet:
        d['readiness_hard_failures'] = ['material_lineup_change_requires_resim']
    readiness_attach(d)
    lb_envelope(d, kind='packet_update', severity='high' if conflicts else 'low', summary=f"{g.get('label') or g['key']}: lineup {st.get('status')}" + (f', {len(conflicts)} material conflicts' if conflicts else ''), dedupe_key=f"line_bookie:packet_update:{g['key']}:{st.get('status')}")
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(d, indent=1, default=str), encoding='utf-8')
    os.replace(tmp, p)
    return str(p)

# =============================================================================
# SECTION model_scoreboard  (from model_scoreboard.py)
# =============================================================================
"""model_scoreboard.py - shared autopsy shape for ALL sports/domains (2026-10-30). NBA wired first; soccer adapter
included; weather = template stub (domain field ready). Never places, edits or deletes anything outside state\\ / comms\\inbox.

ONE SHARED SCHEMA per graded game (state\\autopsy_rows.jsonl rebuilt each run):
  {sport, domain, game_key, day, home, away, tagged, actual{home,away}, sim{win_p_home, home, away}, coach{home, away},
   players:[{name, side, stat, sim, coach, actual}]}
OUTPUTS
  state\\model_scoreboard.json   sim vs coach vs actual: winner / spread / total / player lines, ratio by sport + overall,
                                plus coached tagged vs untagged (needs ~30 graded games each to mean anything)
  state\\bias_store.json         ONE store keyed sport:domain:kind:subject -> {n, mean_err, sd, t, significant}
                                kinds: sim_team_margin, coach_team_margin, sim_home_margin, player_stat (actual - sim)
  comms\\inbox\\line_bookie - day_learning_<day>.json   REQUIRED end-of-day learning packet: proposed learning +
                                choices [tune_system, leave_as_is, update_learnings]
CLI: python model_scoreboard.py build | show | day_learning [YYYY-MM-DD] | brief
"""
import glob, json, math, os, statistics as stt, datetime as dt
from pathlib import Path
ROWS, SB, BS = (ROOT / 'state' / 'autopsy_rows.jsonl', ROOT / 'state' / 'model_scoreboard.json', ROOT / 'state' / 'bias_store.json')
model_scoreboard_INBOX = ROOT / 'comms' / 'inbox'
MIN_N, T_SIG = (5, 2.0)

def model_scoreboard__wj(p, o):
    t = p.with_suffix(p.suffix + '.tmp')
    t.write_text(json.dumps(o, indent=1, default=str), encoding='utf-8')
    os.replace(t, p)

def _autopsies():
    fs = glob.glob(str(ROOT / 'comms' / 'done' / 'packets' / '*autopsy_*.json')) + glob.glob(str(model_scoreboard_INBOX / '*autopsy_*.json'))
    return sorted(set(fs))

def _pkt(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except Exception:
        pass
    p = Path(path)
    alt = p.parent / 'packets' / p.name
    try:
        return json.loads(alt.read_text(encoding='utf-8'))
    except Exception:
        return {}

def model_scoreboard__num(x):
    return x.get('mean') if isinstance(x, dict) else x

def plusminus_grade(packet, actual, *, completed=False):
    """Retrospective settled-game measurement; not individual impact or a tuning rule."""
    out = {'schema': 'line-bookie-plusminus-grade/v1', 'status': 'pending',
           'automatic_dial_weight': 0, 'layers': {}, 'game_key': packet.get('game_key'),
           'prediction_lock_sha256': (packet.get('prediction_lock') or {}).get('sha256'),
           'note': 'Actual minus predicted pm; lineup/team-margin context, not causal individual impact. Legacy forecasts are not proven premarket.'}
    if completed is not True:
        return out
    def pm_value(row):
        for key in ('pm', '+/-', 'plusminus', 'plus_minus', 'plusMinus'):
            raw = row.get(key)
            if raw is not None and not isinstance(raw, bool):
                value = autopsy_layers__num(raw)
                if value is not None and math.isfinite(value):
                    return value
        return None
    comparison = autopsy_layers_build(packet, actual)
    truth = comparison['layers']['actual']
    legacy_truth = any(row.get('pm') is None and isinstance(row.get('+/-'), (int, float))
                       for side in ('home', 'away') for row in truth.get(side) or [])
    out['truth_status'] = 'legacy_numeric_alias_signs_unverified' if legacy_truth else 'canonical_or_raw_signed_values'
    if legacy_truth:
        out['truth_warning'] = 'Legacy numeric +/- was parsed by split("-")[0], which discarded negatives. Available pairs are censored diagnostics, NOT validation. Do not reconstruct signs or aggregate these as a calibrated grade.'
    out['accounting_lineage'] = 'not_proven_premarket_or_post_accounting_fix'
    for layer in ('raw_mc', 'coached_mc', 'one_coached_game'):
        predictions = comparison['layers'][layer]
        rows, missing = [], 0
        for side in ('home', 'away'):
            real = autopsy_layers__index(truth.get(side) or [])
            for pred in predictions.get(side) or []:
                act = real.get(_name(pred))
                if not act or act.get('dnp'):
                    missing += 1; continue
                pv, av = pm_value(pred), pm_value(act)
                if pv is None or av is None or not math.isfinite(pv) or not math.isfinite(av):
                    missing += 1; continue
                rows.append({'name': _name(pred), 'side': side, 'predicted': pv, 'actual': av, 'error': av - pv})
        es = [row['error'] for row in rows]
        out['layers'][layer] = {'n': len(es), 'missing_or_dnp': missing, 'players': rows,
                               'bias_actual_minus_model': sum(es) / len(es) if es else None,
                               'mae': sum(abs(e) for e in es) / len(es) if es else None,
                               'rmse': math.sqrt(sum(e*e for e in es) / len(es)) if es else None,
                               'illustration_only': layer == 'one_coached_game'}
    out['status'] = ('legacy_truth_unverified' if legacy_truth else 'graded') if any(v['n'] for v in out['layers'].values()) else 'missing_pm'
    return out


def plusminus_grade_from_autopsy(autopsy, packet=None):
    """Offline rebuild from persisted evidence even when an inbox packet was moved."""
    stored = autopsy.get('plusminus_grade')
    if isinstance(stored, dict) and stored.get('schema') == 'line-bookie-plusminus-grade/v1':
        return stored
    sva = autopsy.get('sim_vs_actual') or {}
    final = sva.get('final') or {}
    completed = final.get('home') is not None and final.get('away') is not None
    pkt = dict(packet or {}, game_key=autopsy.get('game_key'))
    pkt['coached_mc'] = dict(pkt.get('coached_mc') or {})
    pkt['coached_game'] = dict(pkt.get('coached_game') or {})
    comp = (autopsy.get('layer_comparison') or {}).get('layers') or {}
    for layer, target, prefix in (('raw_mc', pkt, 'box_'), ('coached_mc', pkt.setdefault('coached_mc', {}), 'box_'), ('one_coached_game', pkt.setdefault('coached_game', {}), 'lines_')):
        for side in ('home', 'away'):
            if not target.get(prefix + side) and (comp.get(layer) or {}).get(side):
                target[prefix + side] = comp[layer][side]
    truth = dict(sva.get('actual_box') or (comp.get('actual') or {}))
    for side in ('home', 'away'):
        matches = [row for row in autopsy.get('players_sim_vs_actual') or [] if row.get('side') == side]
        if not pkt.get('box_' + side):
            pkt['box_' + side] = [dict(row.get('sim') or {}, name=row.get('name')) for row in matches]
        if not pkt['coached_game'].get('lines_' + side):
            pkt['coached_game']['lines_' + side] = [dict(row.get('coached') or {}, name=row.get('name')) for row in matches]
        if not isinstance(truth.get(side), list):
            truth[side] = [dict(row.get('actual') or {}, name=row.get('name')) for row in matches]
    grade = plusminus_grade(pkt, truth, completed=completed)
    grade['evidence_source'] = 'persisted_autopsy_and_packet_only'
    return grade


def plusminus_scoreboard(rows):
    """Deduplicate settled games; retain missingness and separate each forecast layer."""
    games = {}
    for row in rows:
        grade = row.get('plusminus_grade') or {}
        if row.get('sport') == 'nba' and row.get('game_key') and grade.get('status') in ('graded', 'missing_pm', 'legacy_truth_unverified'):
            games[row['game_key']] = grade
    result = {'settled_games': len(games), 'graded_games': sum(g.get('status') == 'graded' for g in games.values()),
              'missing_pm_games': sum(g.get('status') == 'missing_pm' for g in games.values()),
              'legacy_truth_unverified_games': sum(g.get('status') == 'legacy_truth_unverified' for g in games.values()),
              'with_prediction_lock': sum(bool(g.get('prediction_lock_sha256')) for g in games.values()),
              'automatic_dial_weight': 0, 'tuning_authorized': False, 'layers': {},
              'note': 'Retrospective measurement, not proof of pretip provenance, corrected accounting or causal impact. Legacy sign-censored actuals excluded from aggregate metrics. No dial change.'}
    for layer in ('raw_mc', 'coached_mc', 'one_coached_game'):
        es = [p['error'] for g in games.values() if g.get('status') == 'graded' for p in (g.get('layers', {}).get(layer, {}).get('players') or [])]
        result['layers'][layer] = {'n': len(es), 'bias_actual_minus_model': sum(es)/len(es) if es else None,
                                   'mae': sum(abs(e) for e in es)/len(es) if es else None,
                                   'rmse': math.sqrt(sum(e*e for e in es)/len(es)) if es else None,
                                   'illustration_only': layer == 'one_coached_game'}
    return result


def adapt(a, f):
    """autopsy packet -> shared row (None if not gradeable)."""
    name = os.path.basename(f)
    sport = 'nba' if 'autopsy_nba' in name else 'soccer' if 'autopsy_soccer' in name else 'weather' if 'weather' in name else 'other'
    if sport == 'weather':
        return None
    sva = a.get('sim_vs_actual') or {}
    fin, sim, cg = (sva.get('final') or {}, sva.get('sim') or {}, sva.get('coached_game_final') or {})
    if fin.get('home') is None:
        return None
    if sport == 'nba':
        wp = sim.get('win_prob_home')
        sh, sa = (model_scoreboard__num(sim.get('home_score')), model_scoreboard__num(sim.get('away_score')))
        ch, ca = (cg.get('home_score'), cg.get('away_score'))
    else:
        hw, aw = (sim.get('home_win'), sim.get('away_win'))
        wp = hw / (hw + aw) if hw is not None and aw else None
        g = sim.get('goals') or {}
        sh, sa = (g.get('home'), g.get('away'))
        ch, ca = (cg.get('home'), cg.get('away'))
    pk = _pkt(a.get('packet') or '') if a.get('packet') else {}
    mc = pk.get('coached_mc') or {}
    cmc = {'home': model_scoreboard__num(mc.get('home_score')), 'away': model_scoreboard__num(mc.get('away_score'))} if mc else {'home': None, 'away': None}
    mcbox = {r.get('name'): r for s_ in ('box_home', 'box_away') for r in mc.get(s_) or [] if isinstance(r, dict)}
    tagged = bool(pk.get('player_tags')) or bool((pk.get('coached_game') or {}).get('player_profiles'))
    lab = a.get('label') or ''
    home, away = (lab.split(' @ ')[1].split()[0], lab.split(' @ ')[0]) if ' @ ' in lab else (None, None)
    players = []
    for r in a.get('players_sim_vs_actual') or []:
        act = r.get('actual') or {}
        if act.get('dnp'):
            continue
        for st in ('pts', 'reb', 'ast', 'tpm'):
            av = act.get('3pt') if st == 'tpm' else act.get(st)
            s_ = (r.get('sim') or {}).get(st)
            c_ = (r.get('coached') or {}).get(st)
            if av is not None and s_ is not None:
                players.append({'name': r.get('name'), 'side': r.get('side'), 'stat': st, 'sim': s_, 'coach': c_, 'coach_mc': (mcbox.get(r.get('name')) or {}).get(st), 'actual': av})
    day = (a.get('created') or '')[:10]
    pm_grade = plusminus_grade_from_autopsy(a, pk) if sport == 'nba' else {'status': 'not_nba', 'automatic_dial_weight': 0}
    return {'plusminus_grade': pm_grade, 'sport': sport, 'domain': 'sports', 'game_key': a.get('game_key'), 'day': day, 'home': home, 'away': away, 'tagged': tagged, 'coach_mode': a.get('coach_mode'), 'actual': {'home': fin.get('home'), 'away': fin.get('away')}, 'sim': {'win_p_home': wp, 'home': sh, 'away': sa}, 'coach': {'home': ch, 'away': ca}, 'coach_mc': cmc, 'players': players}

def _ratio(rows, ck='coach'):
    sc = {k: {'sim': 0, 'coach': 0, 'tie': 0} for k in ('winner', 'spread', 'total', 'player_lines')}
    for r in rows:
        A, S, C = (r['actual'], r['sim'], r.get(ck) or {})
        am = A['home'] - A['away']
        if C.get('home') is None or S.get('home') is None:
            continue
        sw = (S['win_p_home'] or 0.5) > 0.5 if S.get('win_p_home') is not None else S['home'] > S['away']
        cw = C['home'] > C['away']
        aw = am > 0

        def mark(k, se, ce):
            sc[k]['sim' if se < ce else 'coach' if ce < se else 'tie'] += 1
        mark('winner', 0 if sw == aw else 1, 0 if cw == aw else 1)
        mark('spread', abs(S['home'] - S['away'] - am), abs(C['home'] - C['away'] - am))
        mark('total', abs(S['home'] + S['away'] - (A['home'] + A['away'])), abs(C['home'] + C['away'] - (A['home'] + A['away'])))
        for p in r['players']:
            if p.get(ck) is not None:
                mark('player_lines', abs(p['sim'] - p['actual']), abs(p[ck] - p['actual']))
    for k, v in sc.items():
        n = v['sim'] + v['coach']
        v['ratio_sim_coach'] = f'{round(100 * v['sim'] / n)}-{round(100 * v['coach'] / n)}' if n else None
        v['n'] = n
    return sc

def model_scoreboard__stat(xs):
    n = len(xs)
    m = stt.mean(xs) if xs else 0.0
    sd = stt.stdev(xs) if n > 1 else 0.0
    t = m / (sd / math.sqrt(n)) if n > 1 and sd > 0 else 0.0
    return {'n': n, 'mean_err': round(m, 2), 'sd': round(sd, 2), 't': round(t, 2), 'significant': n >= MIN_N and abs(t) >= T_SIG}

def biases(rows):
    acc = {}

    def add(key, v):
        acc.setdefault(key, []).append(v)
    for r in rows:
        A, S, C = (r['actual'], r['sim'], r['coach'])
        am = A['home'] - A['away']
        base = f'{r['sport']}:{r['domain']}'
        if S.get('home') is not None:
            e = am - (S['home'] - S['away'])
            add(f'{base}:sim_home_margin:all', e)
            if r['home']:
                add(f'{base}:sim_team_margin:{r['home']}', e)
            if r['away']:
                add(f'{base}:sim_team_margin:{r['away']}', -e)
        if C.get('home') is not None:
            e = am - (C['home'] - C['away'])
            if r['home']:
                add(f'{base}:coach_team_margin:{r['home']}', e)
            if r['away']:
                add(f'{base}:coach_team_margin:{r['away']}', -e)
        for p in r['players']:
            add(f'{base}:player_stat:{p['name']}|{p['stat']}', p['actual'] - p['sim'])
    out = {k: model_scoreboard__stat(v) for k, v in acc.items()}
    return out

def model_scoreboard_build():
    rows = []
    for f in _autopsies():
        try:
            a = json.loads(Path(f).read_text(encoding='utf-8'))
            r = adapt(a, f)
            if r:
                rows.append(r)
        except Exception:
            continue
    ROWS.write_text(''.join((json.dumps(r, default=str) + '\n' for r in rows)), encoding='utf-8')
    by = {}
    for r in rows:
        by.setdefault(r['sport'], []).append(r)
    sb = {'built_at': dt.datetime.now().astimezone().isoformat(timespec='seconds'), 'games': len(rows), 'overall': _ratio(rows), 'by_sport': {s: _ratio(v) for s, v in by.items()}, 'sim_vs_coached_mc': {'overall': _ratio(rows, 'coach_mc'), 'by_sport': {s: _ratio(v, 'coach_mc') for s, v in by.items()}, 'why': 'fair test: coached Monte Carlo MEAN vs sim MEAN (the single coached game is one noisy sample)'}, 'coached_tagged_vs_untagged': {'tagged': {'n': sum((1 for r in rows if r['tagged'])), 'score': _ratio([r for r in rows if r['tagged']])}, 'untagged': {'n': sum((1 for r in rows if not r['tagged'])), 'score': _ratio([r for r in rows if not r['tagged']])}, 'needs': '~30 graded games per group before reading anything into it'}, 'note': 'ratio_sim_coach = share of games/lines where the sim (left) or the coached game (right) was closer to real.'}
    sb['plusminus'] = plusminus_scoreboard(rows)
    model_scoreboard__wj(SB, sb)
    bs = biases(rows)
    for _f in glob.glob(str(ROOT / 'state' / 'extra_patterns' / '*.json')):
        try:
            bs.update(json.loads(Path(_f).read_text(encoding='utf-8')).get('patterns') or {})
        except Exception:
            pass
    model_scoreboard__wj(BS, {'built_at': sb['built_at'], 'min_n': MIN_N, 't_sig': T_SIG, 'patterns': bs, 'significant': sorted([k for k, v in bs.items() if v['significant']], key=lambda k: -abs(bs[k]['t']))})
    try:
        import sys as _s
        _s.path.insert(0, str(ROOT / 'basketball' / 'micro'))
        import player_sliders as _PS
        sb['player_sliders_grade'] = _PS.grade()
        model_scoreboard__wj(SB, sb)
    except Exception as _e:
        sb['player_sliders_grade'] = {'error': type(_e).__name__}
    try:
        import sys as _s
        _s.path.insert(0, str(ROOT / 'basketball' / 'micro'))
        import news_intake as _NI
        ng = _NI.grade(rows)
        sb['narrative_grade'] = {k: v for k, v in ng.items() if k != 'patterns'}
        bsd = json.loads(BS.read_text(encoding='utf-8'))
        bsd['patterns'].update(ng['patterns'])
        bsd['significant'] = sorted([k for k, v in bsd['patterns'].items() if v.get('significant')], key=lambda k: -abs(bsd['patterns'][k]['t']))
        model_scoreboard__wj(BS, bsd)
        model_scoreboard__wj(SB, sb)
    except Exception as _e:
        sb['narrative_grade'] = {'error': type(_e).__name__}
    return sb

def model_scoreboard_brief(sport=None, teams=(), players=()):
    """Compact block for packets / pre-bet review / learn mode."""
    try:
        sb = json.loads(SB.read_text(encoding='utf-8'))
        bs = json.loads(BS.read_text(encoding='utf-8'))
    except Exception:
        return {'note': 'no scoreboard yet (python model_scoreboard.py build)'}
    pat = bs.get('patterns', {})
    keys = []
    for k in pat:
        sp, _, kind, subj = k.split(':', 3)
        if sport and sp != sport:
            continue
        if kind.endswith('team_margin') and subj in teams or (kind == 'player_stat' and subj.split('|')[0] in players) or kind == 'sim_home_margin':
            keys.append(k)
    return {'sim_vs_coach': (sb.get('by_sport') or {}).get(sport) if sport else sb.get('overall'), 'overall': sb.get('overall'), 'games': sb.get('games'), 'patterns': {k: pat[k] for k in sorted(keys, key=lambda k: -abs(pat[k]['t']))[:12]}, 'how': 'ratio = sim-left vs coach-right closer to real. mean_err = actual minus model (+ = model too low). significant = n>=5 and |t|>=2; small n is a hint, not a rule.'}

def day_learning(day=None):
    """REQUIRED end-of-day learning packet. Always written (even when nothing is significant)."""
    day = day or (dt.datetime.now() - dt.timedelta(hours=6)).strftime('%Y-%m-%d')
    sb = model_scoreboard_build()
    bs = json.loads(BS.read_text(encoding='utf-8'))
    today = [json.loads(l) for l in ROWS.read_text(encoding='utf-8').splitlines() if l.strip() and json.loads(l).get('day') == day]
    _hit = lambda k: ':narrative:' in k and k.split(':')[2].endswith('_out')
    _old = lambda k: k.endswith(':before')
    sig = [k for k in bs.get('significant', []) if not _hit(k) and (not _old(k))][:5]
    hit_scores = {k: bs['patterns'][k] for k in bs.get('significant', []) if _hit(k)}
    if sig:
        k = sig[0]
        v = bs['patterns'][k]
        prop = f'Pattern {k}: model off by {v['mean_err']:+} on average over {v['n']} games (t={v['t']}). Consider a correction or a learning note.'
    else:
        o = sb['overall']
        prop = f'No significant bias yet ({sb['games']} graded games). Sim vs coach: winner {o['winner']['ratio_sim_coach']}, spread {o['spread']['ratio_sim_coach']}, total {o['total']['ratio_sim_coach']}. Keep collecting.'
    pkt = {'kind': 'day_learning', 'from': 'line_bookie', 'day': day, 'required': True, 'games_today': len(today), 'proposed_learning': prop, 'evidence': {'significant_patterns': {k: bs['patterns'][k] for k in sig}, 'scoreboard_overall': sb['overall'], 'tagged_vs_untagged': sb['coached_tagged_vs_untagged'], 'narrative_hit_scores': hit_scores}, 'choices': ['tune_system', 'leave_as_is', 'update_learnings'], 'how': 'Agent: send this to the owner with the 3 choices. update_learnings -> append to LEARNINGS / betting-dna (backup first). tune_system -> code_requests (The owner OK). leave_as_is -> log it. Move this packet to done when answered.', 'decision': None, 'created': dt.datetime.now().astimezone().isoformat(timespec='seconds')}
    f = model_scoreboard_INBOX / f'line_bookie - day_learning_{day}.json'
    lb_envelope(pkt, kind='day_learning', severity='medium', summary=f'day learning {day}: {str(prop)[:160]}', dedupe_key=f'line_bookie:day_learning:{day}')
    model_scoreboard__wj(f, pkt)
    return {'file': str(f), 'proposed_learning': prop}

def model_scoreboard_cli():
    import sys
    a = sys.argv[1:]
    c = a[0] if a else 'show'
    if c in ('-h', '--help'):
        print(__doc__)
    elif c == 'build':
        sb = model_scoreboard_build()
        print(json.dumps({'games': sb['games'], 'overall': sb['overall'], 'by_sport': sb['by_sport']}, indent=1))
    elif c == 'day_learning':
        print(json.dumps(day_learning(a[1] if len(a) > 1 else None), indent=1))
    elif c == 'brief':
        print(json.dumps(model_scoreboard_brief(a[1] if len(a) > 1 else None), indent=1))
    else:
        print(SB.read_text(encoding='utf-8') if SB.exists() else 'no scoreboard yet')

# =============================================================================
# SECTION tg_notify  (from sub_bots/tg_notify.py)
# =============================================================================
"""tg_notify.py - Line Bookie Telegram alerts (2026-10-26; events added 2026-10-28).
Same notifier + same chat as before (bots\\.env X_NOTIFY_TELEGRAM_TOKEN or TELEGRAM_TOKEN + TELEGRAM_CHAT_ID).
Outbound only. Never prints secrets, never raises. Off switch: config\\bookie_tunables.json telegram_one_liner = false.
Every attempt -> logs\\tg_notify.jsonl.
Events: order placed/filled/resting/error (order_alert), engine cash transfers + later fills (watch, throttled),
autopsy P/L (cadence), night close (CLI: python tg_notify.py night "<summary>" | python tg_notify.py send "<text>")."""
import html, json, os, sys, time
from datetime import datetime
from pathlib import Path
ENV = ROOT.parent / '.env'
tg_notify_LOG = ROOT / 'logs' / 'tg_notify.jsonl'
tg_notify_STATE = ROOT / 'logs' / 'tg_notify_state.json'
TRANSFERS = ROOT / 'logs' / 'kalshi' / 'transfers.jsonl'
WATCH_EVERY_S = 60

def _env():
    out = {}
    try:
        for ln in ENV.read_text(encoding='utf-8').splitlines():
            if '=' in ln and (not ln.lstrip().startswith('#')):
                k, v = ln.split('=', 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out

def tg_notify__on():
    try:
        pass
        return slate_tunables().get('telegram_one_liner', True) is not False
    except Exception:
        return True

def tg_notify__h(v):
    return html.escape(str(v), quote=False)

def fmt(emoji, title, sentence='', fields=None):
    """Phone-readable HTML: emoji + bold title, plain sentence, short labeled lines. No raw JSON."""
    out = [f'{emoji} <b>{tg_notify__h(title)}</b>']
    if sentence:
        out.append(tg_notify__h(sentence))
    rows = [(k, v) for k, v in fields or [] if v not in (None, '')]
    if rows:
        out.append('')
        out += [f'<b>{tg_notify__h(k)}:</b> {tg_notify__h(v)}' for k, v in rows]
    return '\n'.join(out)

def _plain_to_html(text):
    t = str(text).strip()
    if t.lower().startswith('line bookie'):
        t = t[len('line bookie'):].lstrip(' :-')
    return fmt('🏀', 'Line Bookie', t[:1].upper() + t[1:] if t else '')

def send(text, dry=False, html_ready=False):
    msg = str(text) if html_ready else _plain_to_html(text)
    row = {'at': datetime.now().isoformat(timespec='seconds'), 'text': msg[:300], 'dry': dry}
    try:
        e = _env()
        tok = e.get('X_NOTIFY_TELEGRAM_TOKEN') or e.get('TELEGRAM_TOKEN') or os.getenv('TELEGRAM_TOKEN', '')
        chat = e.get('TELEGRAM_CHAT_ID') or os.getenv('TELEGRAM_CHAT_ID', '')
        row['creds'] = bool(tok and chat)
        if dry or not tg_notify__on() or (not row['creds']):
            row['sent'] = False
            row['why'] = 'dry' if dry else 'off' if not tg_notify__on() else 'no creds'
        else:
            import httpx
            r = httpx.post(f'https://api.telegram.org/bot{tok}/sendMessage', data={'chat_id': chat, 'text': msg[:3500], 'parse_mode': 'HTML', 'disable_web_page_preview': 'true'}, timeout=15)
            row['sent'] = r.status_code == 200
            row['http'] = r.status_code
    except Exception as ex:
        row['sent'] = False
        row['error'] = type(ex).__name__
    try:
        tg_notify_LOG.parent.mkdir(parents=True, exist_ok=True)
        with tg_notify_LOG.open('a', encoding='utf-8') as f:
            f.write(json.dumps(row) + '\n')
    except OSError:
        pass
    return row

def _st():
    try:
        return json.loads(tg_notify_STATE.read_text(encoding='utf-8'))
    except Exception:
        return {}

def tg_notify__save(s):
    try:
        s['filled_ids'] = (s.get('filled_ids') or [])[-300:]
        tmp = tg_notify_STATE.with_suffix('.tmp')
        tmp.write_text(json.dumps(s), encoding='utf-8')
        os.replace(tmp, tg_notify_STATE)
    except Exception:
        pass

def _usd(c):
    try:
        return f'${int(c) / 100:.2f}'
    except Exception:
        return '?'

def tg_notify__side(side):
    return {'YES': 'Yes', 'NO': 'No'}.get((side or '').upper(), side or '')

def order_alert(rc):
    """One readable alert per order receipt. Never raises."""
    try:
        rc = rc or {}
        st = rc.get('status') or '?'
        if (rc.get('type') or (rc.get('received') or {}).get('type')) == 'read' and st == 'ok':
            return None
        tk = rc.get('combo_ticker') or rc.get('ticker') or ('combo' if rc.get('legs') else str(rc.get('id') or '?'))
        side = tg_notify__side(rc.get('side'))
        n, p = (rc.get('count'), rc.get('limit_price_cents'))
        f = [('Market', tk), ('Side', side), ('Contracts', n), ('Price', f'{p}¢' if p is not None else None)]
        if n and p is not None:
            try:
                f.append(('Cost', _usd(int(n) * int(p))))
            except Exception:
                pass
        dry = ' (dry run, no money used)' if rc.get('dry_run') else ''
        if st == 'filled':
            msg = fmt('✅', 'Bet filled' + dry, 'Your order went through in full.', f)
            oid = ((rc.get('result') or {}).get('order') or {}).get('order_id')
            if oid:
                s = _st()
                s.setdefault('filled_ids', []).append(oid)
                tg_notify__save(s)
        elif st in ('resting', 'accepted'):
            msg = fmt('📝', 'Bet placed' + dry, 'The order is in and waiting for a match.', f)
        elif st in ('error', 'rejected', 'refused'):
            why = str(rc.get('reason') or rc.get('error') or 'unknown reason')[:160]
            sent = "Kalshi didn't take this order because there wasn't enough cash." if 'insufficient' in why.lower() else "Kalshi didn't take this order."
            msg = fmt('⚠️', "Bet didn't go through", sent, f + [('Severity', 'Medium'), ('Reason', why)])
        else:
            msg = fmt('ℹ️', 'Order update' + dry, f'Status is now {st}.', f)
        if rc.get('projection_sheet'):
            try:
                import sys
                from pathlib import Path as _P
                root = str(_P(__file__).resolve().parents[1])
                if root not in sys.path:
                    sys.path.insert(0, root)
                pass
                extra = format_text(rc.get('projection_sheet'), include_readiness=False)
                if extra:
                    msg = msg + '\n\n' + extra
            except Exception:
                pass
        header = readiness_telegram_text(rc.get('readiness_card') or (rc.get('projection_sheet') or {}).get('readiness_card'))
        return send(tg_notify__h(header) + '\n\n' + msg, html_ready=True)
    except Exception:
        return None

def _watch_transfers(s):
    try:
        if not TRANSFERS.exists():
            return
        size = TRANSFERS.stat().st_size
        pos = s.get('xfer_pos')
        if pos is None or pos > size:
            s['xfer_pos'] = size
            return
        with TRANSFERS.open('r', encoding='utf-8') as f:
            f.seek(pos)
            chunk = f.read()
            s['xfer_pos'] = f.tell()
        for ln in chunk.splitlines():
            try:
                t = json.loads(ln)
            except ValueError:
                continue
            if t.get('dry_run') or 'from_engine' not in t:
                continue
            if t.get('status') == 'sent':
                send(fmt('💸', 'Cash moved', f'Moved {_usd(t.get('cents'))} inside your Kalshi account so the next bet can go in. Nothing was deposited or withdrawn.', [('From engine', t.get('from_engine')), ('To engine', t.get('to_engine')), ('For', t.get('ticker'))]), html_ready=True)
            elif t.get('status') == 'error':
                send(fmt('🚨', 'Cash move failed', f"Couldn't move {_usd(t.get('cents'))} between Kalshi engines, so that bet may not go in.", [('Severity', 'High'), ('From engine', t.get('from_engine')), ('To engine', t.get('to_engine')), ('Reason', str(t.get('error'))[:120])]), html_ready=True)
    except Exception:
        pass

def _fill_price_c(f):
    """Fill price in cents for the filled side; new API sends *_price_dollars strings, old sends ints."""
    side = 'yes' if (f.get('side') or '').lower() == 'yes' else 'no'
    v = f.get(f'{side}_price')
    if v is None:
        d = f.get(f'{side}_price_dollars')
        try:
            v = round(float(d) * 100) if d is not None else None
        except (TypeError, ValueError):
            v = None
    return v if v is not None else '?'

def _watch_fills(s):
    try:
        from kalshi_client import client
        now_ts = int(time.time())
        since = int(s.get('fills_ts') or now_ts)
        r = client.get('/portfolio/fills', {'min_ts': since, 'limit': 100}) or {}
        seen = set(s.get('filled_ids') or [])
        agg = {}
        for f in r.get('fills') or []:
            oid = f.get('order_id')
            if not oid or oid in seen:
                continue
            a = agg.setdefault(oid, {'tk': f.get('ticker') or f.get('market_ticker'), 'side': (f.get('side') or '').upper(), 'n': 0, 'p': _fill_price_c(f)})
            try:
                a['n'] += float(f.get('count') or f.get('count_fp') or 0)
            except (TypeError, ValueError):
                pass
        for oid, a in agg.items():
            send(fmt('✅', 'Bet filled', 'A waiting order just matched.', [('Market', a['tk']), ('Side', tg_notify__side(a['side'])), ('Contracts', f'{round(a['n'], 2):g}'), ('Price', f'{a['p']}¢')]), html_ready=True)
            s.setdefault('filled_ids', []).append(oid)
        s['fills_ts'] = now_ts
    except Exception:
        pass

def watch():
    """Call every tick; runs at most once per WATCH_EVERY_S. Never raises."""
    try:
        s = _st()
        if time.time() - float(s.get('watch_at') or 0) < WATCH_EVERY_S:
            return
        s['watch_at'] = time.time()
        _watch_transfers(s)
        _watch_fills(s)
        tg_notify__save(s)
    except Exception:
        pass

def night_close(summary):
    try:
        pass
        n, by = refusals_today()
        if n:
            summary = f'{summary}\nRisk limits refused {n} bet(s) today: ' + ', '.join((f'{k} {v}' for k, v in sorted(by.items(), key=lambda x: -x[1])))
    except Exception:
        pass
    from datetime import timedelta
    day = (datetime.now() - timedelta(hours=6)).strftime('%Y-%m-%d')
    st = _st()
    if st.get('night_sent_day') == day and os.getenv('LB_NIGHT_FORCE') != '1':
        row = {'at': datetime.now().isoformat(timespec='seconds'), 'text': f'night close for {day} already sent', 'sent': False, 'why': 'already_sent'}
        try:
            with tg_notify_LOG.open('a', encoding='utf-8') as f:
                f.write(json.dumps(row) + '\n')
        except OSError:
            pass
        return row
    try:
        pass
        rows = pass_grading_grade()
        tn = [r for r in rows if str(r.get('decided') or '').startswith(day)]
        summary = f"{summary}\nTonight's passes: " + summary_text(tn)
        allt = _agg(rows)
        if allt['n']:
            summary += f'\nAll-time passes {allt['won']}-{allt['lost']}, shadow ${allt['shadow_pnl_usd']:+.2f}.'
    except Exception:
        pass
    try:
        pass
        n_g = parlay_ledger_grade()
        rep = report()
        if rep.get('graded'):
            summary = f'{summary}\nCombos/bets graded (all-time): {rep['wins']}-{rep['graded'] - rep['wins']}, P/L ${rep['pnl_usd']:+.2f}, joint_p Brier {rep['brier_joint_p']} (+{n_g} new).'
    except Exception:
        pass
    try:
        pass
        summary = f'{summary}\n' + nightly(day=day)['line']
    except Exception:
        pass
    try:
        pass
        if learn_cfg()['enabled']:
            scan()
            summary = f'{summary}\n' + learn_grade()['line']
    except Exception:
        pass
    try:
        pass
        dl = day_learning(day)
        summary = f'{summary}\nLearning packet: {dl['proposed_learning']} Choices: tune / leave / update learnings.'
    except Exception as e:
        summary = f'{summary}\n⚠️ NO LEARNING PRODUCED ({type(e).__name__}: {e}). Fix before the next slate.'
    r = send(fmt('🌙', "Tonight's wrap-up", str(summary)), html_ready=True)
    if r.get('sent'):
        st = _st()
        st['night_sent_day'] = day
        tg_notify__save(st)
    return r

def tg_notify_cli():
    a = sys.argv[1:]
    if len(a) >= 2 and a[0] in ('send', 'night'):
        txt = ' '.join(a[1:])
        r = night_close(txt) if a[0] == 'night' else send(txt)
        print(json.dumps({'sent': r.get('sent'), 'http': r.get('http'), 'why': r.get('why')}))
    else:
        print('usage: python tg_notify.py send "<text>" | night "<summary>"')

# =============================================================================
# SECTION autopsy  (from autopsy.py)
# =============================================================================
"""autopsy.py - post-game autopsy for Line Bookie (2026-10-26). Fired by cadence 'settle' after LEARNINGS stubs.

run(g, packet_path) -> autopsy packet in comms\\inbox\\line_bookie - autopsy_<game>_<stamp>.json (+ relay event):
  final + box (ESPN), every logged agent ticket for the game graded (leg hit/miss from Kalshi result, margin vs
  line, CLV = pre-tip yes_bid/ask snapshot vs entry, never settlement 99/1), sim vs actual (score, player stats, minutes), coached game vs
  reality, and the agent's tasks: fill LEARNINGS stubs, update hypotheses, emit tune requests to Code Tuner
  (bots\\bot_logs\\code_requests.json rows: id, bot=line_bookie, target sim|coach|matcher|skill, description,
  reasoning, data_backing, proposed_change, priority). Never raises; returns {"done", "path"}.
    python autopsy.py <game_key> [packet.json] [day]     run by hand
    Off-slate games fall back to include_recent fixtures, then the packet.
"""
import json, os, sys
from datetime import datetime
from pathlib import Path
import httpx
sys.path.insert(0, str(ROOT))
autopsy_API = 'https://api.elections.kalshi.com/trade-api/v2'

def _mk(tk):
    try:
        r = httpx.get(f'{autopsy_API}/markets/{tk}', timeout=15)
        return (r.json() or {}).get('market') or {} if r.status_code == 200 else {}
    except Exception:
        return {}

def autopsy__c(m, k):
    v = m.get(k + '_dollars')
    try:
        return int(round(float(v) * 100)) if v not in (None, '') else int(m[k]) if isinstance(m.get(k), (int, float)) else None
    except (TypeError, ValueError):
        return None

def _snap_close(l):
    """Pre-tip close in the side's cents. A settlement 99/1 book is not a close."""
    bid, ask = (l.get('close_yes_bid_c'), l.get('close_yes_ask_c'))
    if bid is None and ask is None:
        return None
    try:
        bid = None if bid is None else float(bid)
        ask = None if ask is None else float(ask)
    except (TypeError, ValueError):
        return None
    if bid is not None and ask is not None:
        if bid >= 99 and ask >= 99 or (bid <= 0 and ask <= 1):
            return None
        mid = (bid + ask) / 2.0
    else:
        mid = bid if bid is not None else ask
        if mid is None or mid >= 99 or mid <= 0:
            return None
    if (l.get('side') or 'yes') == 'no':
        mid = 100 - mid
    return int(round(mid))

def _trade_close(tk, tip, side='yes'):
    """Fallback close (2026-10-27): last Kalshi trade printed before tip, in the side's cents. Public, read-only.
    Used only when the tip-6..tip-1 snapshot is missing (bookie down, ticket logged late)."""
    if not tk or tip is None:
        return None
    try:
        ts = int(tip.timestamp()) if hasattr(tip, 'timestamp') else int(datetime.fromisoformat(str(tip)).timestamp())
        r = httpx.get(f'{autopsy_API}/markets/trades', params={'ticker': tk, 'max_ts': ts, 'limit': 1}, timeout=15)
        tr = ((r.json() or {}).get('trades') or [None])[0] if r.status_code == 200 else None
        if not tr:
            return None
        y = autopsy__c(tr, 'yes_price')
        if y is None or y >= 99 or y <= 0:
            return None
        return 100 - y if (side or 'yes') == 'no' else y
    except Exception:
        return None

def grade_ticket(t, tip=None, trade_close=None):
    trade_close = trade_close or _trade_close
    legs = []
    for l in t.get('legs') or []:
        m = _mk(l.get('ticker'))
        res = (m.get('result') or '').lower()
        hit = None if res not in ('yes', 'no') else res == (l.get('side') or 'yes')
        entry = l.get('entry_price_c')
        close = _snap_close(l)
        src = 'pre_tip_snapshot' if close is not None else None
        if close is None:
            close = trade_close(l.get('ticker'), tip, l.get('side') or 'yes')
            src = 'last_trade_pre_tip' if close is not None else None
        clv = close - entry if close is not None and entry is not None else None
        legs.append(dict(l, kalshi_result=res or m.get('status'), hit=hit, close_c=close, close_src=src, clv_c=clv))
    if not legs:
        return dict(t, graded_legs=[], won=None, legs_missed=0, pnl_usd=None)
    hits = [x['hit'] for x in legs]
    won = None if any((h is None for h in hits)) else all(hits)
    stake = t.get('stake_usd') or 0
    payout = round((t.get('count') or 0) * 1.0, 2) if won else 0.0
    return dict(t, graded_legs=legs, won=won, legs_missed=sum((1 for h in hits if h is False)), pnl_usd=round(payout - stake, 2) if won is not None else None)

def _unfilled_cancelled(t):
    """2026-10-31 chair fix: a live ticket logged as 'resting' whose order was later cancelled with 0 fills never
    risked money. Grading it as won/lost polluted the real-bet record (bet_win_rate_by_type). True only when a
    cancel receipt for that order shows reduced_by >= the ticket count."""
    if (t.get('status') or '') != 'resting':
        return False
    try:
        oid = None
        for line in open(ROOT / 'logs' / 'kalshi' / 'agent_exec.jsonl', encoding='utf-8'):
            if t.get('id') and t['id'] in line and ('"order_id"' in line):
                r = json.loads(line)
                if r.get('packet_id') == t['id'] and r.get('order_id'):
                    oid = r['order_id']
        if not oid:
            return False
        for d in ('relay', '_archive', 'done'):
            for f in (ROOT / 'comms' / d).rglob('*receipt_*.json'):
                try:
                    txt = f.read_text(encoding='utf-8')
                    if oid not in txt or '"cancel"' not in txt:
                        continue
                    rc = json.loads(txt)
                    if rc.get('type') == 'cancel' and rc.get('status') == 'ok' and ((rc.get('result') or {}).get('order_id') == oid):
                        return float((rc.get('result') or {}).get('reduced_by') or 0) >= float(t.get('count') or 0) > 0
                except Exception:
                    continue
    except Exception:
        return False
    return False

def _coached_final(cm):
    """Coached single game final. NBA coached_game stores plain numbers (home_score, away_score); soccer may use final or {mean}."""
    if not cm:
        return {'home_score': None, 'away_score': None}
    if cm.get('final'):
        return cm.get('final')

    def _v(x):
        return x.get('mean') if isinstance(x, dict) else x
    out = {k: _v(cm.get(k)) for k in ('home_score', 'away_score')}
    for k in ('total', 'margin_home_minus_away', 'winner', 'overtimes', 'provider', 'fouled_out', 'quarters'):
        if cm.get(k) is not None:
            out[k] = _v(cm.get(k))
    if cm.get('lines_home') or cm.get('lines_away'):
        out['box'] = {'home': cm.get('lines_home'), 'away': cm.get('lines_away')}
    return out

def autopsy__packet_for(g, packet_path):
    for p in [packet_path] + [str(x) for x in sorted((ROOT / 'comms').rglob('line_bookie - *.json'), key=os.path.getmtime, reverse=True)]:
        try:
            d = json.loads(Path(p).read_text(encoding='utf-8'))
            if d.get('game_key') == g['key'] and d.get('kind') == 'game_package':
                return (p, d)
        except Exception:
            continue
    return (None, {})

def _learn_paths(LN, g, pkt):
    """2026-10-31 chair fix: packets made before the folder cleanup carry legacy teams/ paths (archived).
    Resolve the live notebook paths via learnings.paths_for(g); fall back to the packet field."""
    try:
        return LN.paths_for(g)
    except Exception:
        return pkt.get('team_learnings')

def attach_analysis(out, pkt, fin, graded):
    """Add layer comparison and forward grading without writing inbox/relay files."""
    out['plusminus_grade'] = plusminus_grade(pkt or {}, fin or {}, completed=(fin or {}).get('completed') is True)
    adopted = (pkt or {}).get('adopted_projection')
    try:
        pass
        if not adopted:
            adopted = adoption_load((pkt or {}).get('dir') or (pkt or {}).get('packet_dir'))
    except Exception:
        adopted = adopted or None
    try:
        pass
        out['layer_comparison'] = autopsy_layers_build(pkt, fin, graded, adopted=adopted)
    except Exception as ex:
        out['layer_comparison'] = {'error': f'{type(ex).__name__}: {ex}', 'caveats': ['layer comparison unavailable']}
    try:
        pass
        out['forward_grade'] = forward_grading_evaluate_from_autopsy(pkt, fin, graded)
    except Exception as ex:
        out['forward_grade'] = {'error': f'{type(ex).__name__}: {ex}', 'status': 'unavailable'}
    try:
        pass
        out['layer_eval'] = layer_eval_evaluate_from_autopsy(pkt, fin, graded, adopted=adopted if 'adopted' in locals() else None)
    except Exception as ex:
        out['layer_eval'] = {'error': f'{type(ex).__name__}: {ex}', 'status': 'unavailable'}
    try:
        pass
        out['context_ablation'] = summary_for_packet(pkt)
    except Exception as ex:
        out['context_ablation'] = {'error': f'{type(ex).__name__}: {ex}'}
    return out

def autopsy_run(g, packet_path=None):
    try:
        pass
        fin = final(g)
        if not fin.get('completed'):
            return {'done': False, 'why': 'not final'}
        pp, pkt = autopsy__packet_for(g, packet_path)
        picked = tickets_for(g, pkt)
        voided = [t for t in picked['live'] if _unfilled_cancelled(t)]
        graded = [grade_ticket(t, g.get('tip')) for t in picked['live'] if t not in voided]
        _clv = [x['clv_c'] for t in graded for x in t.get('graded_legs') or [] if x.get('clv_c') is not None]
        tests = picked['test']
        exp = pkt.get('expectation') or {}
        coach_on = pkt.get('coach_mode', 'on') != 'off' and bool(pkt.get('coached_match') or pkt.get('coached_game'))
        cm = pkt.get('coached_match') or pkt.get('coached_game') or {} if coach_on else {}
        sim_vs = {'final': {'home': fin.get('home'), 'away': fin.get('away')}, 'sim': {k: exp.get(k) for k in ('home_win', 'draw', 'away_win', 'goals', 'btts', 'over25', 'top_scores', 'win_prob_home', 'home_score', 'away_score')}, **({} if not coach_on else {'coached_game_final': None}), '_cgf': _coached_final(cm), 'actual_box': fin.get('box')}
        pv = []
        actual = {LN_norm(r.get('name')): r for side in (fin.get('box') or {}).values() for r in side or []}
        for side, rows in (pkt.get('players_table') or {}).items():
            for r in rows:
                a = actual.get(LN_norm(r['name']))
                if a:
                    pv.append({'name': r['name'], 'side': side, 'sim': {**(r.get('sim_box_mean') or {}), **(r.get('sim_mean') or {k: r.get(k) for k in ('g', 'a', 'sh', 'sot', 'exp_min')})}, **({'coached': r.get('coached_game_line')} if coach_on else {}), 'actual': a})
        if coach_on:
            sim_vs['coached_game_final'] = sim_vs.pop('_cgf')
        else:
            sim_vs.pop('_cgf', None)
        key = g['key'].replace(':', '_')
        out = {'kind': 'autopsy', 'from': 'line_bookie', 'game_key': g['key'], 'label': g.get('label'), 'created': datetime.now().astimezone().isoformat(timespec='seconds'), 'packet': pp, 'coach_mode': 'on' if coach_on else 'off', 'sim_source': pkt.get('sim_source') or (pkt.get('coverage') or {}).get('sim_source') or pkt.get('packet_dir'), 'sim_vs_actual': sim_vs, 'players_sim_vs_actual': pv, 'tickets_graded': graded, 'tickets_void': [dict(t, void_reason='cancelled unfilled') for t in voided], 'summary': {'tickets': len(graded), 'won': sum((1 for t in graded if t['won'])), 'lost': sum((1 for t in graded if t['won'] is False)), 'ungraded': sum((1 for t in graded if t['won'] is None)), 'test_skipped': len(tests), 'test_ids': [t.get('id') for t in tests], 'clv_legs': len(_clv), 'avg_clv_c': round(sum(_clv) / len(_clv), 2) if _clv else None, 'pnl_usd_if_live': round(sum((t['pnl_usd'] or 0 for t in graded)), 2)}, 'learnings': _learn_paths(True, g, pkt), 'agent_tasks': [t for t in ['Fill the results stub in BOTH team LEARNINGS.md files: what hit, what missed, why (loss category: sim_wrong / late_news / price_chase / combo_leg_bust / variance).', 'Update Hypotheses with evidence counts and Projection adjustments vs sim (active y/n).', "Emit tune requests to Code Tuner: append rows to bots\\bot_logs\\code_requests.json {id, bot: 'line_bookie', target: sim|coach|matcher|skill, description, reasoning, data_backing, proposed_change, priority, resolved: false}.", 'Coach plan vs reality: compare coached_game levers/rules to the actual game flow; note in Coach notes.', 'CLV: legs with clv_c < 0 mean you paid more than the closing price; note price_chase.'] if coach_on or not t.startswith('Coach plan')], 'code_requests_file': str(ROOT.parent / 'bot_logs' / 'code_requests.json')}
        attach_analysis(out, pkt, fin, graded)
        try:
            pass
            out['pass_grade'] = next((r for r in pass_grading_grade() if r.get('game_key') == g['key']), None)
        except Exception:
            out['pass_grade'] = None
        sm_ = out.get('summary') if isinstance(out.get('summary'), dict) else {}
        lb_envelope(out, kind='autopsy', severity='medium', summary=f"autopsy {g.get('label') or g['key']}: {sm_.get('won', 0)}-{sm_.get('lost', 0)} on {sm_.get('tickets', 0)} tickets", dedupe_key=f"line_bookie:autopsy:{g['key']}")
        name = f'line_bookie - autopsy_{key}_{datetime.now():%Y%m%d_%H%M%S}.json'
        for d in (ROOT / 'comms' / 'inbox', ROOT / 'comms' / 'relay'):
            d.mkdir(parents=True, exist_ok=True)
        dst = ROOT / 'comms' / 'inbox' / name
        tmp = dst.with_suffix('.tmp')
        tmp.write_text(json.dumps(out, indent=1, default=str), encoding='utf-8')
        os.replace(tmp, dst)
        ev = ROOT / 'comms' / 'relay' / f'event_autopsy_{key}_{datetime.now():%Y%m%d_%H%M%S}.json'
        tmp = ev.with_suffix('.tmp')
        tmp.write_text(json.dumps(lb_envelope({'kind': 'autopsy_event', 'game_key': g['key'], 'path': str(dst), **(out['summary'] if isinstance(out.get('summary'), dict) else {})}, severity='low', summary=out.get('summary_text') or f"autopsy event {g['key']}", dedupe_key=f"line_bookie:autopsy_event:{g['key']}"), default=str), encoding='utf-8')
        os.replace(tmp, ev)
        return {'done': True, 'path': str(dst), 'summary': out['summary']}
    except Exception as e:
        return {'done': False, 'error': f'{type(e).__name__}: {e}'}

def LN_norm(s):
    import unicodedata, re
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub('[^a-z0-9 ]', '', s).strip()

def autopsy_find_game(key, packet_path=None, day=None):
    """Slate lookup that still finds a game after kickoff. Packet fallback if the schedule row is gone."""
    pass
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    g = None
    if day:
        days = [str(day)[:10]]
    else:
        t = datetime.now(ZoneInfo('America/New_York'))
        days = [t.date().isoformat(), (t - timedelta(days=1)).date().isoformat()]
    for d in days:
        g = next((x for x in slate_games(d, favorites_only=False, include_recent=True) if x.get('key') == key), None)
        if g:
            return (g, packet_path)
    cands = [packet_path] if packet_path else []
    cands += [str(x) for x in sorted((ROOT / 'comms').rglob('line_bookie - *.json'), key=os.path.getmtime, reverse=True)[:500]]
    for p in cands:
        if not p:
            continue
        try:
            d = json.loads(Path(p).read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            continue
        if d.get('kind') != 'game_package' or d.get('game_key') not in (None, key):
            continue
        if d.get('game_key') and d.get('game_key') != key:
            continue
        g = game_from_packet(d, key)
        if g:
            return (g, packet_path or p)
    return (None, packet_path)

def autopsy_cli():
    key = sys.argv[1]
    packet = sys.argv[2] if len(sys.argv) > 2 else None
    day = sys.argv[3] if len(sys.argv) > 3 else None
    g, packet = autopsy_find_game(key, packet, day)
    print(json.dumps(autopsy_run(g, packet) if g else {'error': 'game not on slate'}, indent=1, default=str))

# =============================================================================
# SECTION packet_readiness -- frozen evidence, no network or forecast mutation
# =============================================================================
READINESS_SCHEMA = 'line-bookie-readiness/v1'
READINESS_DEFAULTS = {'team_data': 60.0, 'injury': 6.0, 'lineup': 24.0,
                      'weather_forecast': 6.0, 'weather_obs': 1.5, 'schedule': 36.0, 'model_data': 60.0, 'understat_current': 72, 'model_squad': 60.0}

def readiness_json(path):
    try:
        obj = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}

def readiness_ref(path, kind, side, fields, source=None, mode=None):
    """Only embedded source timestamps count. Touching/copying a file cannot renew it."""
    p = Path(path); d = readiness_json(p)
    stamp = next((d.get(k) for k in fields if d.get(k)), None)
    src = d.get('source') or d.get('sources') or source
    return {'kind': kind, 'side': side, 'source': src, 'as_of': stamp,
            'path': str(p), 'sha256': (hash_file(p) or {}).get('sha256'),
            'mode': mode}

def readiness_capture(lane, home, away, league=None, away_league=None, event=None, day=None):
    """Capture inputs when sim runs, NEVER re-read refreshed files to bless an old forecast."""
    root = Path(os.environ.get('LB_ROOT') or ROOT)
    refs = []
    for side, club, lg in [('home', home, league), ('away', away, away_league or league)]:
        base = root / 'basketball' / 'data' / 'teams' / club if lane == 'nba' else root / 'soccer' / 'data' / str(lg) / club
        refs.append(readiness_ref(base / 'team.json', 'team_data', side,
                    ('roster_last_synced',), 'ESPN roster + player season stats'))
        refs.append(readiness_ref(base / 'team.json', 'schedule', side, ('schedule_last_synced',), 'ESPN team schedule'))
        if lane == 'nba':
            refs.append(readiness_ref(root / 'basketball/data/injury_live.json', 'injury', side, ('fetched_at',)))
            pt = readiness_json(base / 'pretip.json')
            same = (event is not None and str(pt.get('event_id')) == str(event)) and (not day or pt.get('game_date') == str(day)[:10])
            refs.append(readiness_ref(base / ('pretip.json' if same else 'depth.json'), 'lineup', side,
                         ('fetched_at',), mode=pt.get('lineup_status') if same else 'projected_depth_not_confirmed'))
        else:
            if (base / 'squad_current.json').exists():
                refs.append(readiness_ref(base / 'squad_current.json', 'model_squad', side, ('built',)))
            refs.append(readiness_ref(base / 'injuries_live.json', 'injury', side, ('synced',)))
            pt = readiness_json(base / 'pretip.json')
            same = event is not None and str(pt.get('event_id')) == str(event) and bool(pt.get('xi'))
            refs.append(readiness_ref(base / 'pretip.json', 'lineup', side, ('fetched_at', 'synced', 'pulled'),
                         mode='confirmed' if same else 'missing_current_event'))
            if not same:
                refs[-1]['as_of'] = None
                refs[-1]['source'] = None
            # Current-season model feeds are distinct from frozen prior-season training data.
            from zoneinfo import ZoneInfo
            today = datetime.now(ZoneInfo('America/New_York'))
            year = today.year if today.month >= 7 else today.year - 1
            season = str(today.year) if lg == 'mls' else f'{year}-{str(year + 1)[-2:]}'
            shared = root / 'soccer/data/_shared'
            refs.append(readiness_ref(shared / f'matches_{lg}_{season}.json', 'model_data', side, ('fetched',), 'ESPN current-season match statistics'))
            us = {'epl': 'EPL', 'la_liga': 'La_liga', 'bundesliga': 'Bundesliga', 'ligue_1': 'Ligue_1', 'serie_a': 'Serie_A'}.get(lg)
            settings = readiness_json(root / 'soccer/config/settings.json')
            # sc_common.source_on reads settings.json; omitted data_sources defaults to off.
            if us and (settings.get('data_sources') or {}).get('understat', False):
                refs.append(readiness_ref(shared / f'understat_{us}_{year}.json', 'understat_current', side, ('fetched',), 'Understat current-season xG'))
    return refs

def soccer_weather_evidence(root=None):
    root = Path(root or os.environ.get('LB_ROOT') or ROOT)
    p = root / 'soccer/config/weather_cal.json'; d = readiness_json(p)
    buckets = d.get('buckets') or {}
    if not buckets:
        return {'status': 'unknown', 'source': str(p), 'note': 'Soccer weather calibration unavailable; no weather-based under narrative is supported.'}
    wind, rain, snow = (buckets.get(k) or {} for k in ('wind', 'rain', 'snow'))
    note = (f"Soccer weather calibration: wind n={wind.get('n')} shrunk ratio={wind.get('shrunk')}; "
            f"rain n={rain.get('n')} ratio={rain.get('shrunk')} (slightly MORE goals in this sample, not an under rule); "
            f"snow n={snow.get('n')} ratio={snow.get('shrunk')} is capped/small-sample, not reliable evidence. "
            "Wind is the only supported negative-goal signal here. Calibration bucket caps are not the engine's applied effect: "
            "sc_wx.cal excludes n<20 and clamps eligible effects to +/-3%. No new adjustment is applied by this note.")
    return {'status': 'calibration_disclosed', 'source': str(p), 'built': d.get('built'),
            'sha256': (hash_file(p) or {}).get('sha256'), 'buckets': buckets, 'note': note, 'automatic_adjustment': 0}

def readiness_lane(packet):
    key = str(packet.get('game_key') or '')
    if key.startswith('nba:') or packet.get('sector') in ('nba', 'basketball'): return 'nba'
    if key.startswith('soccer:') or packet.get('sector') == 'soccer': return 'soccer'
    if key.startswith('weather:') or packet.get('sector') == 'weather': return 'weather'
    return None

def readiness_sim_counts(packet):
    """Serialized completed run counts only; never guess from requested options."""
    def obj(value): return value if isinstance(value, dict) else {}
    def count(value):
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None
    def first(*values): return next((n for n in (count(v) for v in values) if n is not None), None)
    cg = obj(packet.get('coached_game') or packet.get('coached_match'))
    raw = first(obj(packet.get('expectation')).get('sims'), packet.get('sims'), obj(packet.get('sim')).get('sims'), obj(packet.get('sim_runs_info')).get('sims'))
    coached = first(obj(packet.get('coached_mc')).get('sims'), obj(cg.get('mc')).get('sims'), obj(cg.get('coached_sim')).get('sims'))
    featured = 1 if any(cg.get(k) is not None for k in ('home_score', 'final', 'match')) and cg.get('ok') is not False else None
    return {'raw_mc': raw, 'coached_mc': coached, 'featured_game': featured,
            'status': 'reported' if raw is not None else 'unknown_not_inferred',
            'note': 'MC sample counts as serialized; injury mixtures may use per-scenario minimums. Featured game is illustration only.'}

def readiness_weather_lane(tunables):
    def value(key, default):
        v = tunables.get(key, default)
        return v.get('value', default) if isinstance(v, dict) else v
    enabled = value('lane_weather', True) is True      # public build: weather lane ON (labeled example lane); tickets still need your confirmation
    cadence = value('cadence_enabled', False) is True
    return {'enabled': enabled, 'status': 'ON' if enabled else 'OFF', 'cadence_enabled': cadence,
            'note': 'Configured lane status only; not evidence a process is running or forecast/station data is fresh.'}


LOTTERY_LANE_VALUES = ('off', 'bot_tiny', 'separate')
LOTTERY_LANE_DEFAULT = 'off'   # public default
ADOPT_RAW_WEIGHT = 0.7
ADOPT_MARKET_WEIGHT = 0.3
ADOPT_MINUTES_DEVIATION = 0.25
ADOPT_BLOWOUT_MARGIN = 15


def lottery_lane_value(tunables=None):
    """off | bot_tiny | separate. Default bot_tiny matches prior bot-tiny-lottery behavior."""
    if tunables is None:
        try:
            tunables = readiness_json((Path(os.environ.get('LB_ROOT') or ROOT) / 'config' / 'bookie_tunables.json'))
        except Exception:
            tunables = {}
    raw = tunables.get('lottery_lane', LOTTERY_LANE_DEFAULT) if isinstance(tunables, dict) else LOTTERY_LANE_DEFAULT
    v = raw.get('value', raw) if isinstance(raw, dict) else raw
    v = str(v or LOTTERY_LANE_DEFAULT).strip().lower()
    return v if v in LOTTERY_LANE_VALUES else LOTTERY_LANE_DEFAULT


def _cg(packet):
    return (packet or {}).get('coached_game') or (packet or {}).get('coached_match') or {}


def _coach_identity_map(packet):
    cg = _cg(packet)
    ident = cg.get('coach_identity') or (packet or {}).get('coach_identity') or {}
    return ident if isinstance(ident, dict) else {}


def _fallback_to_label(fb):
    to = str((fb or {}).get('to') or 'xai:grok').lower()
    if 'gork' in to:
        return 'Gork', (to.split(':', 1)[-1] if ':' in to else 'grok-4.7')
    return 'Grok', (to.split(':', 1)[-1] if ':' in to else 'grok-4.7')


def _side_coach_display(packet, side):
    ident = _mapping(_coach_identity_map(packet).get(side))
    team = ident.get('team') or (packet or {}).get(side + '_abbr') or (packet or {}).get(side) or side.upper()
    fb = ident.get('fallback')
    if fb:
        label, model = _fallback_to_label(fb)
        # keep a known model id if the seat already recorded one after the fallback
        model = ident.get('model') or model
        if model in ('grok', 'gork'):
            model = 'grok-4.7'
        return str(team), label, str(model), True
    label = ident.get('label') or (ident.get('persona') or ident.get('provider') or '').title() or 'unknown'
    model = ident.get('model') or 'unknown'
    return str(team), str(label), str(model), False


def _timeout_calls(packet):
    raw = _cg(packet).get('timeout_calls') or []
    return [c for c in raw if isinstance(c, dict)]


def _timeout_fallback_counts(packet):
    counts = {'away': 0, 'home': 0}
    for c in _timeout_calls(packet):
        fb = c.get('fallback') or (c.get('call') or {}).get('fallback')
        if not fb:
            continue
        side = str(c.get('side') or c.get('team_side') or '').lower()
        if side in ('away', 'home'):
            counts[side] += 1
            continue
        # some logs key the side via team / team abbr
        team = str(c.get('team') or c.get('abbr') or '').upper()
        for s in ('away', 'home'):
            ident = _coach_identity_map(packet).get(s) or {}
            if team and team == str(ident.get('team') or (packet or {}).get(s + '_abbr') or '').upper():
                counts[s] += 1
                break
    return counts


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _pregame_fallback_sides(packet):
    sides = set()
    ident = _coach_identity_map(packet)
    for side in ('away', 'home'):
        if _mapping(ident.get(side)).get('fallback'):
            sides.add(side)
    coaches = _mapping(_cg(packet).get('coaches'))
    for side in ('away', 'home'):
        if _mapping(coaches.get(side)).get('fallback'):
            sides.add(side)
    return sides


def _count_list_or_dict(value):
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        return len(value)
    return 0


COACH_FALLBACK_LABEL = 'COACH FAILED - RAW SIM MINUTES'
COACH_FAILURE_POLICY = 'coach failure (pregame / hard_fail) falls back to raw sim minutes, coached box UNRELIABLE; blocks only when raw MC is missing'


def coach_failure_state(packet=None, coached=None, raw_mc=None):
    """ONE source of truth for coach failure (2026-11-13; replaces four independent re-derivations).
    packet=  a game packet (coach_status / coach_failed / coached_game|coached_match layer).
    coached= a coach step result (gameflow / sc_flow output): strict, anything but ok=True is a failure.
    raw_mc=  True/False when the caller knows whether the raw MC exists; else read from the packet.
    Policy (2026-11-13): a failed pregame coach / hard_fail does NOT block when raw MC exists: minutes come
    from the raw sim, labeled COACH FAILED - RAW SIM MINUTES, coached box UNRELIABLE. Block only if raw MC missing."""
    p = packet if isinstance(packet, dict) else {}
    strict = coached is not None or packet is None
    layer = (coached if isinstance(coached, dict) else {}) if strict else _cg(p)
    layer = layer if isinstance(layer, dict) else {}
    out = {'mode': 'on', 'failed': False, 'hard_fail': False, 'reasons': [], 'pregame_failures': 0, 'timeout_failures': 0,
           'total_failures': 0, 'raw_mc_present': None, 'blocks': False, 'reliability': 'RELIABLE', 'reliability_reasons': [],
           'use_minutes': 'coached_check', 'label': None, 'deadline_reached': bool(layer.get('deadline_reached'))}
    if p.get('coach_mode') == 'off':
        out['mode'] = 'off'
        return out
    reasons = out['reasons']
    if not strict:
        st = _mapping(p.get('coach_status')).get('status')
        if p.get('coach_failed') is True or st in ('failed', 'failed_raw_fallback'):
            reasons.append('coach_status_failed')
    if strict and layer.get('ok') is not True:
        reasons.append('coach_step_not_ok_or_missing')
    elif not strict and layer.get('ok') is False:
        reasons.append('coach_step_not_ok')
    coaches = _mapping(layer.get('coaches'))
    hard = bool(layer.get('hard_fail')) or any(_mapping(v).get('hard_fail') for v in coaches.values())
    if hard:
        reasons.append('pregame_hard_fail')
    to = layer.get('timeout_coach_failures')
    cf = layer.get('coach_failures')
    if cf and cf is not to:
        reasons.append('pregame_coach_failures')
        out['pregame_failures'] = _count_list_or_dict(cf)
    for ck in ('coaches', 'coaching'):
        ch = layer.get(ck)
        if isinstance(ch, dict) and any(isinstance(v, dict) and v.get('ok') is False for v in ch.values()):
            reasons.append(ck + '_side_not_ok')
    out['timeout_failures'] = _count_list_or_dict(to)
    out['total_failures'] = out['pregame_failures'] + out['timeout_failures']
    out['failed'] = bool(reasons)
    out['hard_fail'] = hard
    if raw_mc is None and not strict:
        raw_mc = readiness_sim_counts(p).get('raw_mc') is not None
    out['raw_mc_present'] = raw_mc
    out['blocks'] = out['failed'] and raw_mc is not True
    rr = out['reliability_reasons']
    if out['timeout_failures'] >= 2:
        rr.append('timeout_coach_failures>=2')
    if hard:
        rr.append('pregame_hard_fail')
    elif out['failed']:
        rr.append('pregame_coach_failed')
    view = {'coached_game': layer}
    fb_sides = set(_pregame_fallback_sides(view)) | {s for s, n in _timeout_fallback_counts(view).items() if n}
    if fb_sides >= {'away', 'home'}:
        rr.append('fallbacks_on_both_sides')
    if out['deadline_reached']:
        rr.append('coach_deadline_reached')
    if rr:
        out.update(reliability='UNRELIABLE', use_minutes='raw_mc')
    if out['failed']:
        out['label'] = COACH_FALLBACK_LABEL
    return out


def count_coach_failures(packet):
    """Pregame + timeout coach_failure events (not fallbacks that succeeded). Reads coach_failure_state."""
    return coach_failure_state(packet)['total_failures']


def _timeout_failure_count(packet):
    return _count_list_or_dict(_cg(packet).get('timeout_coach_failures'))


def coaches_header_line(packet):
    """One-line coach identity the agent should read first on the readiness card / packet header."""
    packet = packet or {}
    lane = readiness_lane(packet)
    if lane == 'weather' or packet.get('coach_mode') == 'off':
        label = 'not_applicable_weather' if lane == 'weather' else 'disabled'
        return f'coaches: {label}; fallbacks: none; coach_failures: 0'
    ident = _coach_identity_map(packet)
    if not ident and not _cg(packet):
        return f'coaches: unknown; fallbacks: none; coach_failures: {count_coach_failures(packet)}'
    parts = []
    for side in ('away', 'home'):
        team, label, model, _fb = _side_coach_display(packet, side)
        parts.append(f'{side.upper()}={team} {label} ({model})')
    # fallbacks: none | AWAY pregame x1, HOME timeout x2
    fb_bits = []
    pre = _pregame_fallback_sides(packet)
    to_counts = _timeout_fallback_counts(packet)
    for side in ('away', 'home'):
        chunks = []
        if side in pre:
            chunks.append('pregame x1')
        if to_counts.get(side):
            chunks.append(f"timeout x{to_counts[side]}")
        if chunks:
            fb_bits.append(side.upper() + ' ' + '/'.join(chunks))
    fb_text = ', '.join(fb_bits) if fb_bits else 'none'
    return 'coaches: ' + ', '.join(parts) + f'; fallbacks: {fb_text}; coach_failures: {count_coach_failures(packet)}'


def coached_box_reliability(packet):
    """RELIABLE vs UNRELIABLE for minutes/roles use of the one coached game. Reads coach_failure_state."""
    st = coach_failure_state(packet)
    return {'status': st['reliability'], 'reasons': list(st['reliability_reasons']), 'use_minutes': st['use_minutes'], 'label': st['label']}


def minutes_deviation_explained(packet, player):
    """True when a minutes gap is explained by foul trouble or a blowout logged in the coached game."""
    if not player:
        return False
    cg = _cg(packet)
    name = str(player).strip().lower()
    fouled = cg.get('fouled_out') or []
    if isinstance(fouled, dict):
        fouled = list(fouled.keys()) + [x for row in fouled.values() if isinstance(row, list) for x in row]
    for item in fouled:
        label = item.get('player') if isinstance(item, dict) else item
        if str(label).strip().lower() == name:
            return True
    blob = json.dumps({
        'timeout_calls': cg.get('timeout_calls'),
        'pregame_plans': cg.get('pregame_plans'),
        'notes': cg.get('notes'),
        'decision_log': cg.get('decision_log'),
    }, default=str).lower()
    if name in blob and any(tok in blob for tok in ('foul_trouble', 'fouled out', 'fouled_out', 'sit foul', 'in foul trouble')):
        return True
    try:
        hs, aws = float(cg.get('home_score')), float(cg.get('away_score'))
        if abs(hs - aws) >= ADOPT_BLOWOUT_MARGIN:
            return True
    except (TypeError, ValueError):
        pass
    return False


def market_pull(raw_p, market_p, raw_weight=ADOPT_RAW_WEIGHT, market_weight=ADOPT_MARKET_WEIGHT, sim_bias=None):
    """Blend raw MC probability toward a market-implied probability. 0.7 / 0.3 default; no scoreboard weight variable exists."""
    try:
        raw_p = float(raw_p)
    except (TypeError, ValueError):
        return {'adopted_p': None, 'error': 'raw_p_missing', 'raw_weight': raw_weight, 'market_weight': market_weight, 'sim_bias': sim_bias}
    if market_p is None:
        return {'adopted_p': raw_p, 'raw_p': raw_p, 'market_p': None, 'raw_weight': raw_weight, 'market_weight': market_weight, 'sim_bias': sim_bias, 'note': 'no market probability; raw MC kept'}
    try:
        market_p = float(market_p)
    except (TypeError, ValueError):
        return {'adopted_p': raw_p, 'raw_p': raw_p, 'market_p': None, 'raw_weight': raw_weight, 'market_weight': market_weight, 'sim_bias': sim_bias, 'note': 'invalid market probability; raw MC kept'}
    w_raw, w_mkt = float(raw_weight), float(market_weight)
    total = w_raw + w_mkt
    if total <= 0:
        w_raw, w_mkt, total = ADOPT_RAW_WEIGHT, ADOPT_MARKET_WEIGHT, 1.0
    adopted = (w_raw * raw_p + w_mkt * market_p) / total
    return {'adopted_p': adopted, 'raw_p': raw_p, 'market_p': market_p, 'raw_weight': w_raw / total, 'market_weight': w_mkt / total, 'sim_bias': sim_bias}


def adopt_player_leg(raw_p, market_p, coached_minutes=None, raw_mean_minutes=None, *, explained=False, unreliable=False, sim_bias=None):
    """Adopted probability for one player leg, with the minutes/roles check and market pull."""
    pulled = market_pull(raw_p, market_p, sim_bias=sim_bias)
    adopted = pulled.get('adopted_p')
    out = dict(pulled, unreliable=bool(unreliable), minutes_check='skipped_unreliable' if unreliable else 'applied', drop_from_regular=False, used_minutes='raw_mc' if unreliable else 'coached_check')
    if adopted is None or unreliable:
        return out
    try:
        cmin = float(coached_minutes)
        rmin = float(raw_mean_minutes)
    except (TypeError, ValueError):
        return out
    if rmin == 0:
        return out
    dev = abs(cmin - rmin) / abs(rmin)
    out['minutes_deviation'] = dev
    out['coached_minutes'] = cmin
    out['raw_mean_minutes'] = rmin
    if dev > ADOPT_MINUTES_DEVIATION and not explained:
        if pulled.get('market_p') is not None:
            gap = adopted - pulled['market_p']
            adopted = adopted - 0.5 * gap
            out['adopted_p'] = adopted
            out['minutes_haircut'] = '50pct_of_gap_toward_market'
        out['drop_from_regular'] = True
        out['minutes_check'] = 'deviation_over_25pct'
    elif explained:
        out['minutes_check'] = 'explained_foul_or_blowout'
    return out


def readiness_card(packet, now=None, tunables=None):
    """Re-evaluate frozen evidence at chair time, not a cached green status."""
    now = now or datetime.now(timezone.utc)
    root = Path(os.environ.get('LB_ROOT') or ROOT)
    tun = readiness_json(root / 'config/bookie_tunables.json') if tunables is None else tunables
    lane = readiness_lane(packet)
    errors, checks = list(packet.get('readiness_hard_failures') or []), []
    refs = packet.get('readiness_sources') or []
    if lane == 'weather':
        obs = packet.get('lineup_check') or {}; src = packet.get('sources') or {}
        refs = [{'kind': 'weather_obs', 'side': 'station', 'source': obs.get('source'), 'as_of': obs.get('last_obs_utc')},
                {'kind': 'weather_forecast', 'side': 'station', 'source': 'ensemble' if src.get('ensemble') else ('NWS' if src.get('nws_updated') else None),
                 'as_of': (src.get('ensemble') or {}).get('saved_utc') or src.get('nws_updated')}]
    locked_refs = ((packet.get('prediction_lock') or {}).get('prediction') or {}).get('readiness_sources')
    if locked_refs is not None and locked_refs != packet.get('readiness_sources'):
        errors.append('frozen_source_evidence_changed_since_prediction_lock')
    required = [(k, s) for k in ('team_data', 'injury', 'lineup') for s in ('home', 'away')] if lane in ('nba', 'soccer') else [(k, 'station') for k in ('weather_forecast', 'weather_obs')]
    # Supplemental model/schedule inputs are hard when that producer used them.
    if lane in ('nba', 'soccer'):
        required += [(x['kind'], x['side']) for x in refs if isinstance(x, dict) and x.get('kind') in ('schedule', 'model_data', 'understat_current', 'model_squad') and x.get('side') in ('home', 'away')]
        required = list(dict.fromkeys(required))
    if lane is None:
        errors.append('packet_lane_unknown')
    for kind, side in required:
        row = next((x for x in refs if isinstance(x, dict) and x.get('kind') == kind and x.get('side') == side), {})
        cfg = tun.get('readiness_' + kind + '_max_age_h', {})
        limit = cfg.get('value') if isinstance(cfg, dict) else cfg
        if limit is None: limit = READINESS_DEFAULTS[kind]
        try:
            limit = float(limit)
            if not math.isfinite(limit) or limit <= 0: raise ValueError('bad_window')
            age = (now - chair_gateway_stamp(row.get('as_of'))).total_seconds() / 3600
            status = 'ok' if row.get('source') and -5/3600 <= age <= limit else ('missing_source' if not row.get('source') else 'stale_or_future')
        except (TypeError, ValueError, OverflowError):
            age, status = None, 'missing_or_invalid_as_of_or_window'
        checks.append(dict(row, kind=kind, side=side, status=status, age_h=None if age is None else round(age, 4), max_age_h=limit))
        if status != 'ok': errors.append(f'{side}_{kind}:{status}')
    coach = (packet.get('coach_status') or {}).get('status')
    cstate = coach_failure_state(packet) if lane in ('nba', 'soccer') else None
    coach_fallback = None
    layer = packet.get('bet_probability_layer')
    if lane == 'weather': coach = 'not_applicable_weather'
    elif packet.get('coach_mode') == 'off': coach = 'disabled_explicitly'
    elif cstate and cstate['failed']:
        # 2026-11-13 policy: fall back to labeled raw sim minutes; block only when raw MC is missing
        if cstate['blocks']:
            errors.append('coach_failed_and_raw_mc_missing')
            coach = 'failed'
        else:
            coach = 'failed_raw_fallback'
            coach_fallback = {'label': COACH_FALLBACK_LABEL, 'use_minutes': 'raw_mc', 'coached_box': 'UNRELIABLE', 'reasons': cstate['reasons'], 'policy': COACH_FAILURE_POLICY}
            if layer == 'coached_mc':
                errors.append('coach_failed_bet_layer_must_be_raw_mc')
    elif coach != 'ok':
        errors.append('coach_failed_or_unverified')
        coach = 'unverified'
    allowed = ('raw_mc', 'coached_mc') if lane != 'weather' else ('weather_model_mc',)
    if layer not in allowed: errors.append('bet_probability_layer_missing_or_invalid')
    excluded = []
    for row in readiness_market_rows(packet):
        tk = str(row.get('ticker') or '')
        if lane == 'nba' and readiness_period(tk):
            excluded.append({'ticker': tk, 'sim_p': None, 'status': 'BLOCKED_no_period_sim_probability'})
            if row.get('sim_p') is not None: errors.append('nba_quarter_half_probability_unsupported:' + tk)
        elif row.get('sim_p') is not None and row.get('probability_layer', layer) not in allowed:
            errors.append('market_probability_layer_invalid:' + tk)
    cg = packet.get('coached_game') or packet.get('coached_match') or {}
    dials = {'score_affecting_channels': ['pace', 'efficiency', 'minutes', 'usage', 'play_mix'] if lane == 'nba' else (['attack', 'shape', 'player_instructions', 'minute_rules'] if lane == 'soccer' else []),
             'cosmetic_not_score_effective': ['oreb', 'three_rate'] if lane == 'nba' else [],
             'requested': cg.get('levers'), 'measured_paired_rules_effect': cg.get('rules_effect'),
             'attribution': 'Only measured_paired_rules_effect is paired evidence; enabled channels are not proof that a dial moved the score. Per-dial attribution unavailable.'}
    biases = ([soccer_total_bias_context()] if lane == 'soccer' else
              [{'note': 'Historical player-slider sample skew approximately -1.1 total points. Not a game-specific correction or accuracy guarantee.', 'automatic_adjustment': 0}] if lane == 'nba' else [])
    return {'schema': READINESS_SCHEMA, 'status': 'BLOCKED' if errors else 'READY', 'checked_at': now.isoformat(), 'lane': lane,
            'hard_failures': list(dict.fromkeys(errors)), 'inputs': checks, 'coach': coach,
            'sim_run_counts': readiness_sim_counts(packet), 'weather_lane': readiness_weather_lane(tun),
            'bet_probability_layer': layer, 'layers': {'raw_mc': 'distribution', 'coached_mc': 'distribution_if_present', 'featured_game': 'ILLUSTRATION_ONLY_never_probability'},
            'coach_dials': dials, 'known_biases_disclosed_not_applied': biases,
            'soccer_weather': packet.get('soccer_weather_evidence') or (soccer_weather_evidence() if lane == 'soccer' else None),
            'blocked_markets': excluded, 'order_authorized': False,
            'coaches_line': coaches_header_line(packet),
            'lottery_lane': lottery_lane_value(tun),
            'coached_box_status': (coached_box_reliability(packet).get('status') if lane in ('nba', 'soccer') else None),
            'coach_fallback': coach_fallback}

def readiness_market_rows(packet):
    """Pure traversal of already serialized lines; never resolves markets/samples."""
    def walk(obj):
        if isinstance(obj, dict):
            if obj.get('ticker') and 'sim_p' in obj:
                yield obj
            for k, value in obj.items():
                if k not in ('player_runs', 'score_pairs', 'readiness_card', 'readiness_sources') and isinstance(value, (dict, list)):
                    yield from walk(value)
        elif isinstance(obj, list):
            for value in obj:
                if isinstance(value, (dict, list)):
                    yield from walk(value)
    for key in ('lines', 'game_props', 'kalshi', 'players_table', 'box_home', 'box_away'):
        yield from walk(packet.get(key))

def readiness_period(ticker):
    series = str(ticker).split('-')[0].upper()
    return any(x in series for x in ('1Q', '2Q', '3Q', '4Q', '1H', '2H', 'QUARTER', 'HALF'))

def readiness_time_label(value):
    try:
        from zoneinfo import ZoneInfo
        return chair_gateway_stamp(value).astimezone(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %H:%M ET')
    except (TypeError, ValueError):
        return 'unknown'

def readiness_telegram_text(card):
    """Keep a compact card BEFORE order lines, without duplicating/truncating the receipt."""
    card = card or {}
    rows = ([card['coaches_line']] if card.get('coaches_line') else []) + ['READINESS ' + str(card.get('status', 'UNKNOWN')) + ' | bet layer=' + str(card.get('bet_probability_layer')) + ' | checked=' + readiness_time_label(card.get('checked_at')),
            'Coach=' + str(card.get('coach')) + ' | featured game=ILLUSTRATION ONLY | lottery_lane=' + str(card.get('lottery_lane') or lottery_lane_value()) + ' | coached_box=' + str(card.get('coached_box_status') or 'n/a')]
    n = card.get('sim_run_counts') or {}
    if card.get('coach_fallback'):
        rows.append(f"{card['coach_fallback'].get('label')}: coached box UNRELIABLE, minutes from the raw sim")
    rows.append(f"Sims raw={n.get('raw_mc')} coached={n.get('coached_mc')} featured={n.get('featured_game')} | weather lane={(card.get('weather_lane') or {}).get('status', 'unknown')} (configured)")
    for x in card.get('inputs') or []:
        rows.append(f"{x.get('side')} {x.get('kind')}: {x.get('status')} age={x.get('age_h')}h max={x.get('max_age_h')}h source={str(x.get('source'))[:65]}")
    d = card.get('coach_dials') or {}
    rows.append('Score-capable channels (not per-dial proof): ' + ','.join(d.get('score_affecting_channels') or []) + '; cosmetic: ' + ','.join(d.get('cosmetic_not_score_effective') or []))
    rows.append('Paired rules effect: ' + (str(d.get('measured_paired_rules_effect'))[:160] if d.get('measured_paired_rules_effect') else 'unmeasured; do not infer per-dial benefit'))
    if card.get('lane') == 'soccer':
        bias = next(iter(card.get('known_biases_disclosed_not_applied') or []), {})
        rows.append(f"Historical soccer actual-minus-model bias={bias.get('actual_minus_model_goals')} goals/game n={bias.get('n')}; disclosed, not applied.")
        buckets = (card.get('soccer_weather') or {}).get('buckets') or {}
        if buckets:
            wind, rain, snow = (buckets.get(k) or {} for k in ('wind', 'rain', 'snow'))
            rows.append(f"Soccer weather wind (sole negative-goal signal) ratio={wind.get('shrunk')} n={wind.get('n')}; rain ratio={rain.get('shrunk')} n={rain.get('n')} (not an automatic under); snow n={snow.get('n')} small/capped. Engine requires n>=20, cap +/-3%.")
        else:
            rows.append('Soccer weather calibration unavailable; no weather-based under claim.')
    elif card.get('lane') == 'nba':
        rows.append('Historical NBA slider skew about -1.1 total points; disclosed, not applied.')
    if card.get('hard_failures'): rows.append('BLOCK: ' + '; '.join(card['hard_failures'])[:350])
    if card.get('blocked_markets'): rows.append('Quarter/half markets blocked: no period probability.')
    return '\n'.join(rows)

def readiness_text(card):
    card = card or {}
    out = ([card['coaches_line']] if card.get('coaches_line') else []) + ['READINESS ' + str(card.get('status', 'UNKNOWN')) + ' | bet layer=' + str(card.get('bet_probability_layer')) + ' | checked=' + readiness_time_label(card.get('checked_at')),
           'Coach=' + str(card.get('coach')) + ' | featured game=ILLUSTRATION ONLY | lottery_lane=' + str(card.get('lottery_lane') or lottery_lane_value()) + ' | coached_box=' + str(card.get('coached_box_status') or 'n/a')]
    n = card.get('sim_run_counts') or {}
    if card.get('coach_fallback'):
        out.append(f"{card['coach_fallback'].get('label')}: coached box UNRELIABLE, use raw sim minutes ({', '.join(card['coach_fallback'].get('reasons') or [])})")
    out.append(f"Sims raw={n.get('raw_mc')} coached={n.get('coached_mc')} featured={n.get('featured_game')} ({n.get('status')}); weather lane={(card.get('weather_lane') or {}).get('status', 'unknown')} (configured, not process status)")
    for x in card.get('inputs') or []:
        out.append(f"{x.get('side')} {x.get('kind')}: {x.get('status')} age={x.get('age_h')}h max={x.get('max_age_h')}h source={x.get('source')} as_of={readiness_time_label(x.get('as_of'))} mode={x.get('mode')}")
    d = card.get('coach_dials') or {}
    out += ['Score-affecting channels=' + ', '.join(d.get('score_affecting_channels') or []) + '; cosmetic=' + ', '.join(d.get('cosmetic_not_score_effective') or []), d.get('attribution') or '']
    if d.get('measured_paired_rules_effect'): out.append('Measured paired rules effect=' + json.dumps(d['measured_paired_rules_effect']))
    out += [x.get('note', '') for x in card.get('known_biases_disclosed_not_applied') or []]
    if card.get('soccer_weather'): out.append(card['soccer_weather'].get('note', ''))
    if card.get('hard_failures'): out.append('BLOCK: ' + '; '.join(card['hard_failures']))
    if card.get('blocked_markets'): out.append('Quarter/half markets BLOCKED: no period sim probability.')
    return '\n'.join(out)

def readiness_attach(packet, now=None):
    """Producer boundary: place readiness before all content; no send or market lookup."""
    card = readiness_card(packet, now)
    rest = dict(packet); rest.pop('readiness_card', None); rest.pop('readiness_text', None)
    packet.clear(); packet.update({'readiness_card': card, 'readiness_text': readiness_text(card)}); packet.update(rest)
    return packet

def readiness_block(packet, now=None):
    card = readiness_card(packet, now)
    if card['hard_failures']:
        return {'decision': 'BLOCKED', 'status': 'readiness_failed', 'block': '; '.join(card['hard_failures']),
                'readiness_card': card, 'order_authorized': False, 'next_action': 'repair_hard_readiness_failures_before_ticket'}
    return None

# =============================================================================
# SECTION chair_gateway  (from chair_gateway.py)
# =============================================================================
"""Chair sports decision gateway: local JSON in, audited recommendation/block out. NEVER executes."""
import argparse, json, math, hashlib
from pathlib import Path
from datetime import datetime, timezone

def coach_packet_status(coached, enabled=None, raw_mc=None):
    """Enabled coach failure is explicit; deliberate coach-off is not a failure. Reads coach_failure_state.
    A failed coach is labeled COACH FAILED - RAW SIM MINUTES (fallback raw_mc minutes, coached box UNRELIABLE);
    the readiness card blocks it only when the raw MC is missing."""
    enabled = coach_mode_on() if enabled is None else bool(enabled)
    if not enabled:
        return {'coach_mode': 'off', 'coach_failed': False, 'coach_status': {'status': 'disabled'}}
    st = coach_failure_state(coached=coached if isinstance(coached, dict) else {}, raw_mc=raw_mc)
    if not st['failed']:
        return {'coach_mode': 'on', 'coach_failed': False, 'coach_status': {'status': 'ok', 'reason': None}}
    cs = {'status': 'failed', 'reason': 'coach_step_not_ok_or_missing', 'reasons': st['reasons'], 'label': COACH_FALLBACK_LABEL,
          'fallback': 'raw_mc_minutes', 'coached_box': 'UNRELIABLE', 'policy': COACH_FAILURE_POLICY}
    return {'coach_mode': 'on', 'coach_failed': True, 'coach_status': cs}


def coach_failure(packet):
    """Block reason, or None. Reads coach_failure_state: a failed coach blocks ONLY when the raw MC is missing."""
    st = coach_failure_state(packet)
    if st['mode'] == 'off' or not st['blocks']:
        return None
    return 'coach_failed: enabled coach step did not succeed and the raw MC is missing; repair/review before any ticket'


def soccer_total_bias_context():
    """Historical measured context only. No offset/calibration or forecast mutation."""
    rel = 'state/extra_patterns/soccer_mismatch_backtest.json'
    key = 'soccer:sports:sim_total_goals:all:after_mismatch'
    root = Path(os.environ.get('LB_ROOT') or ROOT)
    try:
        doc = json.loads((root / rel).read_text(encoding='utf-8-sig'))
        metric = doc['patterns'][key]
        bias = float(metric['mean_err'])
        if not math.isfinite(bias) or not isinstance(metric.get('n'), int) or metric['n'] <= 0:
            raise ValueError('invalid_metric')
        note = (f"SOCCER TOTALS CONTEXT: historical actual-minus-model {bias:+.3f} goals/game "
                f"(about {bias:+.2f}; n={metric['n']}; built {doc.get('built')}; source {rel}, {key}). "
                "Positive means model under-projection. Consider explicitly when judging totals; "
                "not a per-match correction, calibrated probability or accuracy guarantee. "
                "No automatic offset or goal_scale calibration; sim math unchanged.")
        historical = doc.get('historical_reference') or {}
        historical_metric = (historical.get('patterns') or {}).get(key) or {}
        if historical_metric:
            note += (f" Prior reference {float(historical_metric['mean_err']):+.3f} goals/game, n={historical_metric['n']}"
                     f" (built {historical.get('built')}); separate historical sample, not an automatic correction.")
        caveats = doc.get('caveats') or []
        if caveats: note += ' Rerun caveats: ' + '; '.join(caveats)
        return {'status': 'measured_historical_context', 'source': rel, 'source_key': key,
                'built': doc.get('built'), 'n': metric['n'], 'actual_minus_model_goals': bias,
                't': metric.get('t'), 'automatic_adjustment': 0, 'note': note,
                'historical_reference': historical_metric or None, 'caveats': caveats,
                'sims_per_match': doc.get('sims_per_match')}
    except (OSError, ValueError, KeyError, TypeError):
        return {'status': 'unknown', 'source': rel, 'source_key': key, 'automatic_adjustment': 0,
                'note': 'SOCCER TOTALS CONTEXT: historical bias evidence unavailable; do not assume totals are centered or invent a correction.'}


def chair_gateway_stamp(value):
    t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if t.tzinfo is None:
        raise ValueError('timezone_required')
    return t

def fresh(value, now, seconds, what):
    age = (now - chair_gateway_stamp(value)).total_seconds()
    if not -5 <= age <= seconds:
        raise ValueError(what + '_stale_or_future')

def number(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or (not math.isfinite(x)) or (x < 0):
        raise ValueError('invalid_nonnegative_number')
    return x

def load_context(envelope, now):
    if envelope.get('schema') != 'line-bookie-risk-context/v1':
        raise ValueError('explicit_risk_context_schema_required')
    fresh(envelope.get('at'), now, 120, 'account_snapshot')
    c = dict(envelope['context'])
    c['lottery_lane'] = lottery_lane_value({'lottery_lane': c['lottery_lane']} if c.get('lottery_lane') else None)
    for k in ('cash', 'day_start', 'spent_today', 'lottery_today'):
        number(c[k])
    if c['day_start'] <= 0:
        raise ValueError('positive_day_start_required')
    for k in ('held', 'resting', 'settled_today', 'fill_tickers_today', 'settled_recent', 'nba_packets'):
        if not isinstance(c[k], list):
            raise ValueError('invalid_context_' + k)
    for k in ('held', 'resting'):
        for row in c[k]:
            if not row.get('ticker') or row.get('side') not in ('yes', 'no'):
                raise ValueError('invalid_position')
            number(row['cost'])
    if c['spent_today'] + 1e-09 < sum((x['cost'] for x in c['resting'])):
        raise ValueError('spent_today_missing_resting_cost')
    for row in c['settled_today']:
        if not row.get('ticker') or not isinstance(row.get('won'), bool):
            raise ValueError('invalid_settlement')
    if any((not isinstance(x, bool) for x in c['settled_recent'])):
        raise ValueError('invalid_recent_results')
    if not isinstance(c['nba_slate'], dict):
        raise ValueError('nba_slate_required')
    c['nba_slate'] = {k: chair_gateway_stamp(v) for k, v in c['nba_slate'].items()}
    c['now'] = now
    if not envelope.get('sources'):
        raise ValueError('snapshot_sources_required')
    return c

def chair_gateway_key(legs):
    return tuple(sorted(((x.get('ticker') or x.get('market_ticker'), x.get('side')) for x in legs)))

def execution_evaluate(packet, envelope=None, quotes=(), proposed='PASS', now=None):
    now = now or datetime.now(timezone.utc)
    failure = coach_failure(packet) if readiness_lane(packet) in ('nba', 'soccer') else None
    if failure:
        return {'decision': 'BLOCKED', 'status': 'coach_failed', 'coach_failed': True, 'block': failure, 'readiness_card': readiness_card(packet, now), 'order_authorized': False}
    blocked = readiness_block(packet, now)
    if blocked:
        return blocked
    packet = dict(packet, lines=market_rows(packet))
    if not str(packet.get('game_key', '')).startswith(('nba:', 'soccer:')):
        return {'decision': proposed, 'status': 'weather_unchanged', 'readiness_card': readiness_card(packet, now), 'order_authorized': False}
    failure = coach_failure(packet)
    if failure:
        return {'decision': 'BLOCKED', 'status': 'coach_failed', 'coach_failed': True, 'block': failure, 'readiness_card': readiness_card(packet, now), 'order_authorized': False}
    try:
        fresh(packet.get('made_at') or packet.get('created') or packet.get('at'), now, 300, 'packet')
        context = load_context(envelope or {}, now)
        cfg = risk_limits_load()
        if not cfg or not (cfg.get('master_enabled') or {}).get('value', True):
            raise ValueError('risk_config_missing_or_disabled')
        cache = {}
        for q in quotes:
            try:
                if q.get('type') != 'quote' or q.get('status') != 'quoted' or q.get('dry_run'):
                    continue
                fresh(q.get('at'), now, 60, 'combo_quote')
                if not q.get('collection') or not q.get('combo_ticker'):
                    continue
                ls = q.get('legs') or []
                jp = q.get('joint_p')
                if not isinstance(jp, (float, int)) or not math.isfinite(jp) or (not 0 < jp < 1):
                    continue
                if len(chair_gateway_key(ls)) != len(set(chair_gateway_key(ls))):
                    continue
                m = q.get('combo_market') or {}
                p = m.get('yes_ask')
                if m.get('status') not in ('active', 'open') or not isinstance(p, int) or (not 1 <= p <= 99):
                    continue
                cache[chair_gateway_key(ls)] = q
            except (ValueError, TypeError, KeyError):
                continue
        tun = json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig'))
        value = lambda k, d: (tun.get(k) or {}).get('value', d) if isinstance(tun.get(k), dict) else tun.get(k, d)
        regular = (int(value('regular_combo_min_legs', 2)), int(value('regular_combo_max_legs', 6)))
        by_ticker = {x.get('ticker'): x for x in packet.get('lines') or []}

        def validate(ls):
            if not regular[0] <= len(ls) <= regular[1]:
                raise ValueError('regular_combo_size_outside_2_10')
            q = cache.get(chair_gateway_key(ls))
            if not q:
                raise ValueError('fresh_prevalidated_priced_combo_receipt_missing')
            for leg in ls:
                row = by_ticker.get(leg['ticker'])
                if not row or row.get('status') not in ('open', 'active'):
                    raise ValueError('combo_leg_closed_or_absent')
            return q

        def joint(ls):
            return {'joint_p': validate(ls)['joint_p'], 'unsupported': []}

        def quote(ls):
            q = validate(ls)
            return {'fresh': True, 'status': q['combo_market']['status'], 'price_c': q['combo_market']['yes_ask']}

        def risk(c):
            ls = c.get('legs') or [{'ticker': c['ticker'], 'side': c['side']}]
            taken = {x['ticker'] for x in context['held'] + context['resting']} | set(context['fill_tickers_today'])
            if any((l['ticker'] in taken for l in ls)):
                raise ValueError('duplicate_existing_or_filled_leg')
            req = {'p_model': c['p_model'], 'combo': bool(c.get('combo')), 'sources': ['packet sim_p']}
            check(req, c['price_c'], c['count'], ls, ctx=context)
        result = decision(packet, proposed, risk_check=risk, validate=validate, joint=joint, quote=quote, current=now, regular_range=regular, live=live_reprice)
        result['readiness_card'] = readiness_card(packet, now)
        result['decision'] = 'RECOMMENDATION' if result.get('recommendation') else 'BLOCKED'
        result['confirmation_required'] = False
        result['order_authorized'] = False
        return result
    except (KeyError, TypeError, ValueError) as ex:
        return {'decision': 'BLOCKED', 'status': 'blocked', 'game_key': packet.get('game_key'), 'block': str(ex), 'readiness_card': readiness_card(packet, now), 'order_authorized': False}

def _persist_premarket_adoption(packet):
    """Persist an explicit agent-final box BEFORE any market lookup. Does not invent values."""
    pass
    folder = (packet or {}).get('dir') or (packet or {}).get('packet_dir')
    incoming = (packet or {}).get('adopted_projection') or (packet or {}).get('agent_final')
    order = []
    adopted = None
    if folder and isinstance(incoming, dict) and (incoming.get('status') != 'missing'):
        body = incoming.get('adopted') if isinstance(incoming.get('adopted'), dict) else incoming
        if body:
            lock = ((packet or {}).get('prediction_lock') or {}).get('sha256')
            adopted = adoption_persist(folder, body, source=incoming.get('source') or 'chair_premarket', lock_sha=lock, note='persisted_before_market_lookup')
            order.append('adopted_persist')
    return (folder, adopted, order)

def chair_gateway_evaluate(packet, envelope=None, quotes=(), proposed='PASS', now=None):
    failure = coach_failure(packet) if str(packet.get('game_key', '')).startswith(('nba:', 'soccer:')) else None
    if failure:
        blocked = {'decision': 'BLOCKED', 'status': 'coach_failed', 'coach_failed': True, 'block': failure, 'order_authorized': False, 'next_action': 'repair_failed_coach_before_ticket'}
        blocked['readiness_card'] = readiness_card(packet, now)
        return dict(blocked, execution_readiness=dict(blocked), soccer_totals_context=packet.get('soccer_totals_context') if str(packet.get('game_key', '')).startswith('soccer:') else None)
    blocked = readiness_block(packet, now)
    if blocked:
        if readiness_lane(packet) == 'soccer':
            blocked['soccer_totals_context'] = packet.get('soccer_totals_context') or soccer_total_bias_context()
        return dict(blocked, execution_readiness=dict(blocked))
    try:
        tun = json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        tun = {}
    workflow = {'premarket_persist': False, 'market_lookup_after_adoption': False, 'steps': []}
    try:
        folder, adopted_rev, steps = _persist_premarket_adoption(packet)
        workflow['steps'].extend(steps)
        workflow['adopted_revision'] = adopted_rev
        workflow['premarket_persist'] = bool(adopted_rev)
    except Exception as ex:
        folder, adopted_rev = ((packet or {}).get('dir') or (packet or {}).get('packet_dir'), None)
        workflow['adopted_persist_error'] = str(ex)[:160]
    proposal = sim_proposals_build(packet, tun)
    try:
        pass
        sheet = build_proposal_sheet(packet, proposal)
    except Exception as ex:
        sheet = {'status': 'sheet_unavailable', 'warning': str(ex)[:160], 'regenerate_after_odds': False}
    try:
        pass
        if folder:
            prop_rev = persist_proposal(folder, proposal, source='chair_premarket', lock_sha=((packet or {}).get('prediction_lock') or {}).get('sha256'))
            workflow['proposal_revision'] = prop_rev
            workflow['steps'].append('proposal_persist')
    except Exception as ex:
        workflow['proposal_persist_error'] = str(ex)[:160]
    workflow['steps'].append('market_lookup')
    readiness = execution_evaluate(packet, envelope, quotes, proposed, now)
    workflow['market_lookup_after_adoption'] = True
    if proposal['status'] == 'not_sports':
        readiness = dict(readiness)
        readiness['adoption_workflow'] = workflow
        return readiness
    result = dict(readiness)
    result['readiness_card'] = readiness_card(packet, now)
    result['proposal'] = proposal
    result['execution_readiness'] = readiness
    if proposal['status'] == 'PROPOSED':
        result['decision'] = 'PROPOSED'
        result['status'] = 'proposal_available_market_mapping_and_execution_separate'
        result.pop('block', None)
    try:
        mode = json.loads(((Path(os.environ['LB_ROOT']) if os.environ.get('LB_ROOT') else ROOT) / 'config' / 'chair_workflow.json').read_text(encoding='utf-8-sig')).get('mode')
    except (OSError, ValueError):
        mode = 'suggest_confirm'
    if _kc_confirm.PUBLIC_BUILD:
        mode = 'suggest_confirm'        # public build: the chair only suggests; you confirm each ticket
    public = mode == 'suggest_confirm'
    result['workflow_mode'] = mode
    result['confirmation_required'] = public
    result['execution_readiness']['confirmation_required'] = public
    result['next_action'] = 'request_confirmation_after_market_risk_validation' if public else 'chair_map_locked_predictions_to_markets_then_submit_validated_order_via_existing_order_intake_when_enabled'
    result['order_authorized'] = False
    result['projection_sheet'] = sheet
    try:
        import box_cards as BC
        result['live_proposal_card'] = BC.render_from_chair(packet, result)
    except Exception as ex:
        result['live_proposal_card'] = {'ok': False, 'error': f'{type(ex).__name__}: {ex}'}
    try:
        pass
        loaded = adoption_load(folder) if folder else packet.get('adopted_projection') if packet.get('adopted_projection') else missing('not_supplied')
        result['adopted_projection'] = loaded if loaded else missing('not_supplied')
    except Exception as ex:
        result['adopted_projection'] = {'status': 'missing', 'reason': str(ex)[:160], 'synthesized': False}
    result['adoption_workflow'] = workflow
    if str(packet.get('game_key', '')).startswith('soccer:'):
        result['soccer_totals_context'] = packet.get('soccer_totals_context') or soccer_total_bias_context()
    return result

def chair_gateway_run(packet_path, context_path=None, quotes_path=None, proposed='PASS', log_path=None, now=None):
    now = now or datetime.now(timezone.utc)
    read = lambda p: json.loads(Path(p).read_text(encoding='utf-8-sig'))
    packet = read(packet_path)
    try:
        result = chair_gateway_evaluate(packet, read(context_path) if context_path else None, read(quotes_path) if quotes_path else [], proposed, now)
    except (OSError, ValueError, TypeError) as ex:
        result = chair_gateway_evaluate(packet, None, [], proposed, now)
        result['execution_readiness'] = {'decision': 'BLOCKED', 'block': 'input_error: ' + str(ex), 'order_authorized': False}
    row = dict(result, ts=now.isoformat(), packet=str(packet_path), game_key=packet.get('game_key'), proposed=proposed)
    row['audit_id'] = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:20]
    dest = Path(log_path) if log_path else ROOT / 'logs' / 'chair_decisions.jsonl'
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open('a', encoding='utf-8') as f:
        f.write(json.dumps(row, default=str) + '\n')
    return row

def chair_gateway_cli():
    p = argparse.ArgumentParser()
    p.add_argument('packet')
    p.add_argument('--context')
    p.add_argument('--quotes')
    p.add_argument('--proposed', default='PASS')
    p.add_argument('--log')
    a = p.parse_args()
    print(json.dumps(chair_gateway_run(a.packet, a.context, a.quotes, a.proposed, a.log), indent=2))

# =============================================================================
# SECTION order_intake  (from order_intake.py)
# =============================================================================
"""order_intake.py - The agent's (The agent's) order desk for Line Bookie. Spec: AGENT_INTERFACE.md.

The agent writes request files to   bots\\line bookie\\comms\\orders\\*.json
The bookie validates against Kalshi, acts (if allowed), writes one receipt to
                                 bots\\line bookie\\comms\\relay\\receipt_<id>.json
                                 (attempts + reason included; older files may still use the line_bookie - prefix)
and archives the request to      bots\\line bookie\\comms\\done\\orders\\  (never deleted).

Request types: order (single or combo), cancel, amend, decrease, sell, close, read.
Writes (everything except read) need config\\bookie_tunables.json agent_execution_enabled = true.
dry_run (request field or --dry-run) validates only: nothing is created, quoted, placed or cancelled.

    python order_intake.py --once [--dry-run]        process the inbox once
    python order_intake.py --file req.json --dry-run  one file, receipt printed (not written)
"""
import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(ROOT))
from kalshi_client import client, markets as M, account, orders, combos
order_intake_INBOX = Path(P.inbox)
REQ_DIR = Path(os.environ.get('LB_INTAKE_DIR') or P.comms_orders)
LEGACY_REQ_DIR = None if os.environ.get('LB_INTAKE_DIR') else Path(P.legacy_orders)
DONE = Path(os.environ.get('LB_INTAKE_DIR') and REQ_DIR / 'done' or P.comms_done / 'orders')
RECEIPTS = Path(os.environ.get('LB_RECEIPT_DIR') or P.comms_relay)
IDS = ROOT / 'logs' / 'kalshi' / 'intake_ids.jsonl'
def _intake_req_dir():
    return Path(os.environ.get('LB_INTAKE_DIR') or P.comms_orders)
def _intake_legacy_dir():
    return None if os.environ.get('LB_INTAKE_DIR') else Path(P.legacy_orders)
def _intake_done_dir():
    return Path((_intake_req_dir() / 'done') if os.environ.get('LB_INTAKE_DIR') else (P.comms_done / 'orders'))
def _intake_receipts_dir():
    return Path(os.environ.get('LB_RECEIPT_DIR') or P.comms_relay)
def _intake_ids_path():
    if os.environ.get('LB_INTAKE_IDS'):
        return Path(os.environ['LB_INTAKE_IDS'])
    base = Path(os.environ['LB_ROOT']) if os.environ.get('LB_ROOT') else ROOT
    return base / 'logs' / 'kalshi' / 'intake_ids.jsonl'
TYPES = ('order', 'cancel', 'amend', 'decrease', 'sell', 'close', 'read', 'quote')
READS = ('balance', 'positions', 'resting', 'fills', 'settlements')

def order_intake_now():
    return datetime.now().astimezone().isoformat(timespec='seconds')

def stake_zone():
    """The owner's per-bet stake zone from config\\bookie_tunables.json (stake_min_usd / stake_max_usd)."""
    try:
        t = json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig'))
        g = lambda k: (t.get(k) or {}).get('value') if isinstance(t.get(k), dict) else t.get(k)
        return {'min_usd': g('stake_min_usd'), 'max_usd': g('stake_max_usd'), 'cost': 'count x limit_price_cents / 100, per bet (single or combo)'}
    except Exception:
        return {'min_usd': None, 'max_usd': None}

class Reject(Exception):

    def __init__(self, msg='', extra=None):
        super().__init__(msg)
        self.extra = extra or {}
_RISK_CTX = None

def _market(tk):
    try:
        m = M.market(tk)
    except client.KalshiError as e:
        raise Reject(f'{tk}: {e}')
    if not m:
        raise Reject(f'{tk}: market not found')
    if m.get('status') not in ('active', 'open'):
        raise Reject(f'{tk}: market status is {m.get('status')}')
    return m

def _price_count(r):
    try:
        p, n = (int(r['limit_price_cents']), int(r['count']))
    except (KeyError, TypeError, ValueError):
        raise Reject('limit_price_cents and count are required integers')
    if not 1 <= p <= 99 or n < 1:
        raise Reject('limit_price_cents must be 1-99 and count >= 1')
    return (p, n)

def order_intake__side(s):
    s = str(s or '').lower()
    if s not in ('yes', 'no'):
        raise Reject('side must be yes or no')
    return s

def _combo_size_check(legs, kind=None):
    """Regular (non-lottery) combos must fit leg_pool.regular_range(); lottery size is lottery_range() (2026-10-30)."""
    pass
    k = combo_kind(len(legs), kind)
    if k == 'regular':
        lo, hi = regular_range()
        if not lo <= len(legs) <= hi:
            raise Reject(f'regular combo needs {lo}-{hi} legs (got {len(legs)}; regular_combo_*_legs in bookie_tunables)')
    return k

def validate_combo(legs):
    conflict = nested_ladder_conflict(legs)
    if conflict:
        raise Reject(conflict)
    col_t = combos.sports_collection()
    col = combos.collection(col_t)
    assoc = {e.get('ticker') if isinstance(e, dict) else e for e in col.get('associated_events') or col.get('associated_event_tickers') or []}
    mn, mx = (int(col.get('size_min') or 2), int(col.get('size_max') or 0))
    if len(legs) < mn:
        raise Reject(f'combo needs at least {mn} legs (collection {col_t})')
    if mx and len(legs) > mx:
        raise Reject(f'combo allows at most {mx} legs (collection {col_t})')
    out, seen_ev = ([], set())
    for l in legs:
        m = _market(l['ticker'])
        ev = m.get('event_ticker')
        if ev not in assoc:
            raise Reject(f'{l['ticker']}: event {ev} is not in combo collection {col_t}')
        if col.get('is_single_market_per_event') and ev in seen_ev:
            raise Reject(f'{l['ticker']}: only one leg per event allowed in {col_t}')
        if col.get('is_all_yes') and order_intake__side(l.get('side')) == 'no':
            raise Reject(f'{l['ticker']}: collection {col_t} is YES-only')
        if any((o['market_ticker'] == l['ticker'] for o in out)):
            raise Reject(f'{l['ticker']}: duplicated leg')
        if ev in seen_ev and order_intake__side(l.get('side')) == 'yes' and any((o['event_ticker'] == ev and o['side'] == 'yes' for o in out)) and (m.get('strike_type') in (None, '', 'custom') or ev.split('-')[0].endswith('GAME')):
            raise Reject(f'{l['ticker']}: conflicts with another YES leg on {ev} (only one outcome can win)')
        if ev in seen_ev and ev.split('-')[0].endswith('SPREAD') and (order_intake__side(l.get('side')) == 'yes'):
            team = lambda tk: ''.join((ch for ch in tk.rsplit('-', 1)[-1] if ch.isalpha()))
            if any((o['event_ticker'] == ev and o['side'] == 'yes' and (team(o['market_ticker']) != team(l['ticker'])) for o in out)):
                raise Reject(f"{l['ticker']}: conflicts with a YES spread on the other team in {ev} (both can't cover)")
        seen_ev.add(ev)
        out.append({'market_ticker': l['ticker'], 'event_ticker': ev, 'side': order_intake__side(l.get('side')), 'yes_bid': M.yes_bid(m), 'yes_ask': M.yes_ask(m)})
    return (col_t, out)

def _joint_p(legs):
    try:
        pass
        return joint_p([{'ticker': l['market_ticker'], 'side': l['side']} for l in legs]).get('joint_p')
    except Exception:
        return None

def _seen(rid):
    try:
        with open(_intake_ids_path(), encoding='utf-8') as f:
            return any((json.loads(x).get('id') == rid for x in f if x.strip()))
    except (OSError, ValueError):
        return False

def idem_key(r):
    """2026-10-27 idempotency key: explicit idempotency_key, else the request id. One key = one ticket, ever."""
    k = (r or {}).get('idempotency_key') or (r or {}).get('id')
    return ''.join((ch if ch.isalnum() or ch in '-_.' else '_' for ch in str(k or '')))[:120] or None

def _claim_key(k, rid=None):
    """Atomic first-writer-wins claim on a key (O_EXCL file). False = another process already has it.
    Closes the race where the scheduler and the bookie both read one order file before either remembered it
    (the 2026-10-26 HOU duplicate, 5s apart). 2026-11-13: the claim also records the request id (3rd token)."""
    if not k:
        return True
    d = _intake_ids_path().parent / 'claims'
    d.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(d / f'{k}.claim'), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f'{os.getpid()} {order_intake_now()} {rid or ""}'.strip().encode())
        os.close(fd)
        return True
    except FileExistsError:
        return False

def _claim_info(k):
    """(owner_pid, request_id_or_None) of a claim file, or None when missing/unreadable."""
    f = _intake_ids_path().parent / 'claims' / f'{k}.claim'
    try:
        parts = f.read_text(encoding='utf-8').split()
        return (int(parts[0]), parts[2] if len(parts) > 2 else None)
    except (OSError, ValueError, IndexError):
        return None

def _claim_take(k, rid):
    """Rewrite a dead process's claim with our pid (atomic replace)."""
    f = _intake_ids_path().parent / 'claims' / f'{k}.claim'
    tmp = f.with_name(f.name + f'.{os.getpid()}.tmp')
    tmp.write_text(f'{os.getpid()} {order_intake_now()} {rid}', encoding='utf-8')
    os.replace(tmp, f)

def _claim_dead_recover(k, rid):
    """2026-11-13 boot recovery: the claim on k is held by a process that is gone (killed mid-send). Only for the
    SAME request (claim names rid, or the attempt ledger has a row for rid); anything else stays a duplicate.
    Reconciles the earlier send BEFORE any re-validation:
      ('landed', reconcile)  -> it landed: report it, never resend
      ('unknown', reconcile) -> could not tell: refuse, never resend
      ('take', None)         -> nothing landed (or nothing was sent): claim taken over, normal path continues
                                (place_agent reconciles once more and resends with the same client_order_id)
    None -> not recoverable (live owner, our own pid, or a different request): caller rejects as duplicate."""
    info = _claim_info(k)
    if not info:
        return None
    owner, crid = info
    if owner == os.getpid() or _pid_is_lb(owner):
        return None
    rec = orders.ledger_get(rid)
    if crid != rid and not rec:
        return None
    if rec and rec.get('state') == 'landed':
        return ('landed', {'landed': True, 'order': {'order_id': rec.get('order_id'), 'status': 'resting', 'client_order_id': rec.get('client_order_id'), 'duplicate_suppressed': True}, 'checked': ['attempt ledger: landed']})
    if rec and rec.get('state') in orders.UNRESOLVED_STATES:
        rcn = orders.reconcile(rid)
        if rcn.get('landed') is True:
            orders._ledger_put(rid, state='landed', reconciled=rcn.get('checked'), order_id=(rcn.get('order') or {}).get('order_id') or rec.get('order_id'))
            return ('landed', rcn)
        if rcn.get('landed') is None:
            orders._ledger_put(rid, state='unknown', reconciled=rcn.get('checked'), last_error=rcn.get('error'))
            return ('unknown', rcn)
        orders._ledger_put(rid, state='clear', reconciled=rcn.get('checked'))
    _claim_take(k, rid)
    lb_warn(f'intake {rid}: idempotency claim {k} held by dead pid {owner}: reconciled, taken over', None)
    return ('take', None)

def _claim_owned(k):
    """True when this process holds the claim on k (or it is unclaimed and we take it now). Used on auto-retry."""
    if not k:
        return True
    f = _intake_ids_path().parent / 'claims' / f'{k}.claim'
    try:
        owner = f.read_text(encoding='utf-8').split()[0]
    except FileNotFoundError:
        return _claim_key(k)
    except (OSError, IndexError):
        return False
    return owner == str(os.getpid())

def _claim_file(path):
    """Move the request file out of the glob before reading it. None = another process took it first."""
    p = Path(path)
    dst = p.with_name(p.name + f'.claimed{os.getpid()}')
    try:
        os.replace(p, dst)
    except (FileNotFoundError, PermissionError):
        return None
    return dst

def _remember(rid, status):
    _intake_ids_path().parent.mkdir(parents=True, exist_ok=True)
    with open(_intake_ids_path(), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'id': rid, 'status': status, 'at': order_intake_now()}) + '\n')

def _order(oid):
    """Look up one of our orders (cancel/amend/decrease need it to exist and be resting)."""
    try:
        o = client.get(f'/portfolio/orders/{oid}').get('order') or {}
    except client.KalshiError as e:
        raise Reject(f'order {oid}: {e}')
    if o.get('status') != 'resting':
        raise Reject(f'order {oid} is {o.get('status') or 'not found'}, not resting')
    return o

def _injury_gate(rc, tickers):
    """Pre-tip re-check (2026-10-26): every NBA player-prop leg is checked against a FRESH live injury report.
    Live 'Out' -> rejected. Day-To-Day / Questionable -> allowed, listed in rc['injury_warnings']."""
    props = [t for t in tickers if t.startswith('KXNBA') and t.split('-')[0][5:].replace('PROT', '') in ('PTS', 'REB', 'AST', '3PT', 'STL', 'BLK', 'PRA', '2D', '3D', 'STOCK')]
    if not props:
        return
    try:
        sys.path.insert(0, str(ROOT / 'basketball' / 'micro'))
        import injury_sync as IS
        live = {IS.norm(n): v for t in (IS.fetch(ttl=3).get('teams') or {}).values() for n, v in t.items()}
    except Exception:
        rc['injury_warnings'] = ['live injury report unavailable; not re-checked']
        return
    warn = []
    for t in props:
        m = M.market(t) or {}
        nm = (m.get('yes_sub_title') or '').split(':')[0].strip()
        if nm:
            f = score(nm)
            if f['blocked'] and len(tickers) > 1:
                raise Reject(f"{t}: {nm} is on the owner's block list (no combo legs)")
            if f['note']:
                warn.append(f'{nm}: {f['note']}')
        st = (live.get(IS.norm(nm)) or {}).get('status')
        if st and st.lower() == 'out':
            raise Reject(f'{t}: {nm} is listed OUT on the live injury report')
        if st:
            warn.append(f'{nm}: {st}')
    if warn:
        rc['injury_warnings'] = warn

def _lock_and_cap(legs, rid, combo):
    """2026-10-26 cross-game rules (2026-10-30: started games allowed inside the open betting window, live-priced); max_tickets_per_idea per leg per day."""
    tk = [l['ticker'] for l in legs]
    try:
        pass
        st = started(tk)
    except Exception:
        st = []
    if st:
        # 2026-11-12 owner: the slate-window gate is gone; live_check itself refuses a final game, a dead or
        # already-hit leg, or no live data (LiveReject), and the Kalshi market-status check below still refuses closed markets.
        try:
            live = live_check(legs)
        except LiveReject as e:
            raise Reject(f'live leg: {e}')
    else:
        live = None
    try:
        cap = int((json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig')).get('max_tickets_per_idea') or {}).get('value', 3))
    except (OSError, ValueError, AttributeError):
        cap = 3
    try:
        pass
        day = datetime.now().strftime('%Y-%m-%d')
        prior = [x for x in rows() if str(x.get('ts') or x.get('at') or '')[:10] == day and x.get('id') != rid]
    except Exception:
        prior = []
    for t in tk:
        n = sum((1 for x in prior if t in json.dumps(x.get('legs') or x.get('tickers') or x.get('ticker') or '')))
        if n >= cap:
            raise Reject(f'{t}: already in {n} tickets today (max_tickets_per_idea {cap}); pick a different idea')
    return live

from kalshi_client import confirm as _kc_confirm
import threading as _ic_threading
_INTAKE_CONFIRM = _ic_threading.local()


def _intake_confirm_fn():
    """The approval callback for THIS thread's intake run, or None. Only confirm_pending (the owner's yes via
    `confirm <id> --yes` or the menu prompt) sets one; the scheduler, order intake, the chair, retries and boot
    recovery never do."""
    return getattr(_INTAKE_CONFIRM, 'fn', None)


def pending_dir():
    """Public build: agent tickets waiting for your confirmation (comms\\pending)."""
    return Path(os.environ.get('LB_PENDING_DIR') or (_intake_req_dir().parent / 'pending'))


def _claim_release(k):
    """Drop our own idempotency claim so a parked (awaiting confirmation) ticket can be processed again later."""
    if not k:
        return
    f = _intake_ids_path().parent / 'claims' / f'{k}.claim'
    try:
        if f.read_text(encoding='utf-8').split()[0] == str(os.getpid()):
            f.unlink()
    except (OSError, IndexError):
        pass


def pending_tickets():
    out = []
    for f in sorted(pending_dir().glob('*.json')):
        try:
            out.append((f, json.loads(f.read_text(encoding='utf-8-sig'))))
        except (OSError, ValueError) as e:
            lb_warn(f'pending ticket {f.name}', e)
    return out


def _surface_pending(rc, r=None):
    """Tell the owner a ticket is waiting: bookie log + one owner_inbox note per ticket (the menu header, the
    Agent desk, HEARTBEAT.md and security_warden show the queue too). Never raises, never sends anything."""
    try:
        r = r or {}
        tid = str(rc.get('id') or r.get('id') or '?')
        n = len(pending_tickets())
        bookie_log(f'ticket {tid} waiting for your yes/no ({n} pending): python line_bookie.py confirm {tid} --yes | --no')
        lb_write_report('confirm_needed', 'high', f'ticket {tid} is waiting for your yes/no ({n} pending)',
                        {'to_hash': tid, 'ticket': tid, 'type': r.get('type', 'order'), 'legs': len(r.get('legs') or []) or 1,
                         'limit_price_cents': r.get('limit_price_cents'), 'count': r.get('count'),
                         'how': f'yes: python line_bookie.py confirm {tid} --yes   no: python line_bookie.py confirm {tid} --no   (or menu 8 -> 4)'})
    except Exception as ex:
        lb_warn('surface pending ticket', ex)


PENDING_EXPIRY_MIN_DEFAULT = 60


def pending_expiry_min():
    """Minutes a parked ticket may wait for the owner's yes/no before it expires (tunable pending_expiry_min)."""
    try:
        v = json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig')).get('pending_expiry_min')
        v = v.get('value') if isinstance(v, dict) else v
        return float(v) if v not in (None, '') else float(PENDING_EXPIRY_MIN_DEFAULT)
    except (OSError, ValueError, TypeError, AttributeError):
        return float(PENDING_EXPIRY_MIN_DEFAULT)


def _pending_age_min(f):
    try:
        return (time.time() - Path(f).stat().st_mtime) / 60.0
    except OSError:
        return 0.0


def _retire_pending(f, r, status, reason, out=print):
    """Move a parked ticket out of comms/pending (declined / expired) and write its final receipt."""
    d = _intake_done_dir() / status
    d.mkdir(parents=True, exist_ok=True)
    Path(f).replace(d / f'{datetime.now():%Y%m%d_%H%M%S}_{Path(f).name}')
    rid = str((r or {}).get('id') or Path(f).stem)
    _remember(rid, status)
    rc = {'id': rid, 'type': (r or {}).get('type', 'order'), 'status': status, 'reason': reason, 'received': r, 'at': order_intake_now()}
    try:
        _write_receipt(rc)
    except Exception as ex:
        lb_warn(f'receipt {rid} ({status})', ex)
    out(f'{rid}: {status} ({reason})')
    return rc


def expire_pending(out=print):
    """Expire parked tickets older than pending_expiry_min. Runs on every confirm call and on the loop's orders lane."""
    lim = pending_expiry_min()
    gone = []
    for f, r in pending_tickets():
        if lim > 0 and _pending_age_min(f) > lim:
            gone.append(_retire_pending(f, r, 'expired', f'waited more than {lim:g} min for a yes/no; file a new ticket', out=out))
    return gone


def confirm_pending(ids=None, discard=False, approve=False, input_fn=None, out=print):
    """Public build: the owner approves (yes) or denies (no) one parked ticket at a time.

    approve=True  (confirm <id> --yes): the owner said yes to THIS ticket in chat. Re-validates it (prices, stake zone,
                  risk limits, injuries, kill switch) and sends it once. A ticket that fails a check stays parked.
    discard=True  (confirm <id> --no / deny <id>): moves it to done/declined with a 'declined' receipt.
    neither       interactive menu path: shows each ticket and asks "Place this bet? yes/no" at the keyboard.
    Expired tickets (older than pending_expiry_min) are never sent."""
    expire_pending(out=out)
    rows = [(f, r) for f, r in pending_tickets() if not ids or str(r.get('id')) in ids]
    if ids:
        known = {str(r.get('id')) for _, r in rows}
        for i in ids:
            if i not in known:
                out(f'{i}: unknown id (not waiting in comms/pending; it may be sent, declined or expired). Nothing sent.')
    if not rows:
        if not ids:
            out('no tickets waiting for your yes/no')
        return []
    if discard:
        return [_retire_pending(f, r, 'declined', 'the owner said no') for f, r in rows]
    if approve and (not ids or len(ids) != 1):
        out('approve one ticket at a time: python line_bookie.py confirm <ticket_id> --yes (nothing sent)')
        return []
    res = []
    for f, r in rows:
        pre = _intake_attempt(r, Path(f), True) or {}     # validate only; does not burn the id
        out(f"{r.get('id')}: {pre.get('status')} {pre.get('reason') or ''}".rstrip())
        if pre.get('status') != 'validated':
            out('  not sendable right now; left in pending (fix it, or `confirm <id> --no`)')
            res.append(pre)
            continue
        t_show = dict(r, stake_usd=pre.get('stake_usd'), reason=r.get('reason'))
        if approve:
            _INTAKE_CONFIRM.fn = lambda t: _kc_confirm.owner_approve(t, 'confirm_yes')
        else:
            if not _kc_confirm.ask_yes_no(t_show, input_fn=input_fn, out=out):
                res.append({'id': r.get('id'), 'status': 'awaiting_confirmation', 'reason': 'not approved at the prompt'})
                continue
            _kc_confirm.revoke()
            _INTAKE_CONFIRM.fn = lambda t: _kc_confirm.owner_approve(t, 'menu_yes')
        try:
            rc = process(f, dry=False, write=True) or {}
        finally:
            _INTAKE_CONFIRM.fn = None
            _kc_confirm.revoke()
        out(f"  -> {rc.get('status')} {rc.get('reason') or ''}".rstrip())
        res.append(rc)
    return res


def confirm_cli(argv=None):
    """python line_bookie.py confirm [--list] | confirm <id> --yes | confirm <id> --no   (deny <id> = confirm <id> --no)"""
    a = list(sys.argv[1:] if argv is None else argv)
    ids = [x for x in a if not x.startswith('--')]
    yes, no = ('--yes' in a or '-y' in a), ('--no' in a or '--discard' in a or '--deny' in a)
    if yes and no:
        print('pick one: --yes or --no (nothing sent)')
        return 2
    if '--list' in a or not (yes or no):
        expire_pending()
        rows = pending_tickets()
        for f, r in rows:
            print(f"{r.get('id')}  {r.get('type', 'order')}  legs={len(r.get('legs') or [])}  {r.get('limit_price_cents')}c x{r.get('count')}  waiting {_pending_age_min(f):.0f} min")
        if not rows:
            print('no tickets waiting for your yes/no')
        elif not ('--list' in a):
            print('approve: python line_bookie.py confirm <ticket_id> --yes   deny: python line_bookie.py confirm <ticket_id> --no')
        return 0
    if not ids:
        print('name the ticket: python line_bookie.py confirm <ticket_id> --yes|--no (nothing sent)')
        return 2
    out = confirm_pending(ids, discard=no, approve=yes)
    return 0 if out else 1


def deny_cli(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    return confirm_cli([x for x in a if not x.startswith('--')] + ['--no'])


def handle(r, dry, resume=False):
    if not isinstance(r, dict):
        raise Reject('request must be a JSON object')
    t = r.get('type', 'order')
    rid = r.get('id')
    if not rid or not isinstance(rid, str):
        raise Reject('request needs a string id')
    # 2026-11-13 retry idempotency: the processed-id check also applies on resume (an auto-retry), and a resumed
    # attempt must still own its idempotency claim (same process), so a retry can never double-file.
    if _seen(rid):
        raise Reject(f'duplicate id {rid}: already processed; resend with a new id (e.g. {rid}_r1)')
    ik = idem_key(r)
    if t != 'read' and _CLAIM_KEYS and ik:
        if resume:
            if not _claim_owned(ik):
                raise Reject(f'duplicate id {rid}: idempotency key {ik} is held by another process; not retrying')
        elif not _claim_key(ik, rid):
            rec_ = _claim_dead_recover(ik, rid) if t == 'order' and not dry else None
            if rec_ is None:
                raise Reject(f'duplicate id {rid}: idempotency key {ik} already claimed; resend with a new id (e.g. {rid}_r1)')
            if rec_[0] == 'unknown':
                raise Reject(f"{rid}: earlier send interrupted; reconcile failed ({rec_[1].get('error') or 'unconfirmed'}): not resending")
            if rec_[0] == 'landed':
                o = rec_[1].get('order') or {}
                lr = orders.ledger_get(rid) or {}
                rc = {'id': rid, 'type': t, 'received': r, 'at': order_intake_now(), 'dry_run': dry, 'idempotency_key': ik, 'ticker': lr.get('ticker'), 'side': lr.get('side'), 'limit_price_cents': lr.get('limit_price_cents') or r.get('limit_price_cents'), 'count': lr.get('count') or r.get('count'), 'legs': r.get('legs') if len(r.get('legs') or []) > 1 else None, 'reconciled': 'landed', 'reconcile': {k_: rec_[1].get(k_) for k_ in ('checked', 'error')}}
                rc['result'] = {'ok': True, 'order': o, 'reconciled': 'landed'}
                rc['status'] = 'filled' if o.get('status') == 'executed' else 'resting' if o.get('status') == 'resting' else 'accepted'
                try:
                    record(rc)
                except Exception as ex:
                    lb_warn(f'order {rid}: record() after boot reconcile', ex)
                return rc
    rc = {'id': rid, 'type': t, 'received': r, 'at': order_intake_now(), 'dry_run': dry, 'idempotency_key': ik}
    if t not in TYPES:
        raise Reject(f'unknown type {t!r}; use one of {', '.join(TYPES)}')
    if t == 'read':
        w = r.get('what', 'balance')
        if w not in READS:
            raise Reject(f'what must be one of {', '.join(READS)}')
        rc['status'] = 'ok'
        rc['data'] = {'balance': lambda: {'balance_usd': account.balance()}, 'positions': account.positions, 'resting': account.resting_orders, 'fills': account.fills, 'settlements': account.settlements}[w]()
        return rc
    if t == 'quote':
        legs = r.get('legs') or []
        if not isinstance(legs, list) or len(legs) < 2 or (not all((isinstance(l, dict) and l.get('ticker') for l in legs))):
            raise Reject('quote needs legs: [{ticker, side}] (2+)')
        _tt = json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig')).get('rfq_weekly_cap', 200)
        cap = int(_tt.get('value', 200) if isinstance(_tt, dict) else _tt)
        wk = datetime.now().strftime('%G-W%V')
        cf = ROOT / 'logs' / 'kalshi' / 'rfq_week.json'
        try:
            cnt = json.loads(cf.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            cnt = {}
        if cnt.get(wk, 0) >= cap:
            raise Reject(f'weekly RFQ/combo-create cap reached ({cnt.get(wk)}/{cap}, rfq_weekly_cap in Settings)')
        _lock_and_cap(legs, rid, True)
        rc['combo_kind'] = _combo_size_check(legs, r.get('combo_kind'))
        col_t, vl = validate_combo(legs)
        rc.update(legs=vl, joint_p=_joint_p(vl), collection=col_t)
        rc['weekly_used'] = f'{cnt.get(wk, 0)}/{cap}'
        if dry:
            rc['status'] = 'validated'
            return rc
        gate = orders.agent_enabled()
        if not gate:
            rc['status'] = 'refused'
            rc['reason'] = 'agent_execution_enabled is false'
            return rc
        if _kc_confirm.PUBLIC_BUILD:                # public build: a combo create + RFQ is a Kalshi write; it waits for your yes too
            _qt = {'id': rid, 'kind': 'quote', 'action': 'quote', 'legs': vl, 'count': int(r.get('contracts', 1)), 'side': order_intake__side(r.get('side', 'yes'))}
            _fn = _intake_confirm_fn()
            if not (callable(_fn) and _fn(_qt) is True and _kc_confirm.active_grant()):
                _kc_confirm.revoke()
                rc['status'] = 'awaiting_confirmation'
                rc['reason'] = 'awaiting your yes/no (public build: python line_bookie.py confirm <id> --yes)'
                rc['ticket'] = _qt
                orders._agent_log({'packet_id': rid, 'kind': 'quote', 'outcome': 'awaiting_confirmation', 'request': r})
                return rc
        try:
            c = combos.create(vl, col_t)
            cnt[wk] = cnt.get(wk, 0) + 1
            rc['combo_ticker'] = c.get('market_ticker')
            m = c.get('market') or {}
            rc['combo_market'] = {'yes_bid': M.yes_bid(m), 'yes_ask': M.yes_ask(m), 'status': m.get('status')}
            if r.get('rfq', True) and rc['combo_ticker']:
                import time as _t
                rq = combos.request_quote(rc['combo_ticker'], int(r.get('contracts', 1)))
                if rq:
                    cnt[wk] += 1
                    _t.sleep(float(r.get('wait_s', 6)))
                    bq = combos.best_quote(rq, order_intake__side(r.get('side', 'yes')))
                    rc['rfq'] = {'rfq_id': rq, 'best': {k: v for k, v in (bq or {}).items() if k != 'raw'} or None}
                    try:
                        combos.cancel_rfq(rq)
                    except Exception as ex:
                        lb_warn('quote: cancel_rfq', ex)
                else:
                    rc['rfq'] = {'skipped': 'RFQ locked (LB_ORDERS_LOCK)'}
        except client.KalshiError as e:
            raise Reject(f'Kalshi rejected the combo quote: {e}')
        finally:
            cf.parent.mkdir(parents=True, exist_ok=True)
            cf.write_text(json.dumps(cnt), encoding='utf-8')
        rc['weekly_used'] = f'{cnt.get(wk, 0)}/{cap}'
        rc['status'] = 'quoted'
        return rc
    gate = orders.agent_enabled()
    if t == 'order':
        legs = r.get('legs') or []
        if not isinstance(legs, list) or not legs or (not all((isinstance(l, dict) and l.get('ticker') for l in legs))):
            raise Reject('order needs legs: [{ticker, side}]')
        p, n = _price_count(r)
        zone = stake_zone()
        cost = round(p * n / 100, 2)
        if zone['min_usd'] is not None and cost < zone['min_usd'] or (zone['max_usd'] is not None and cost > zone['max_usd']):
            raise Reject(f"stake ${cost:.2f} (count {n} x {p}c) is outside the owner's stake zone ${zone['min_usd']}-${zone['max_usd']} per bet; change count so count x limit_price_cents/100 is in the zone")
        rc['stake_usd'] = cost
        rc['stake_zone'] = zone
        pass
        _RISK_TLS.dry = bool(dry)
        try:
            rc['risk'] = check(r, p, n, legs, ctx=_RISK_CTX)
        except RiskReject as e:
            raise Reject(f'risk limit {e}', {'risk_rule': str(e).split(':')[0], 'stake_usd': cost, 'risk': dict(getattr(e, 'info', None) or {}, edge_pts=edge_pts(r, p)[0])})
        _cap_usd = None
        try:
            _cap_usd = (json.loads((ROOT / 'config' / 'bookie_tunables.json').read_text(encoding='utf-8-sig')).get('max_total_exposure_usd') or {}).get('value')
        except (OSError, ValueError, AttributeError):
            pass
        if _cap_usd is not None and (not dry):
            try:
                _held = sum((abs(float(x.get('market_exposure_dollars') or (x.get('market_exposure') or 0) / 100)) for x in account.positions()))
                _rest = sum((float(o.get('remaining_count') or 0) * float(o.get(f'{o.get('side')}_price') or 0) / 100 for o in client.get('/portfolio/orders', {'status': 'resting'}).get('orders') or []))
            except Exception as e:
                raise Reject(f'exposure cap: could not read exposure ({type(e).__name__}); refusing')
            rc['exposure_check'] = {'held': round(_held, 2), 'resting': round(_rest, 2), 'new': cost, 'cap': _cap_usd}
            if _held + _rest + cost > float(_cap_usd) + 1e-09:
                raise Reject(f'exposure cap ${_cap_usd}: held ${_held:.2f} + resting ${_rest:.2f} + new ${cost:.2f} is over')
        combo = bool(r.get('combo')) or len(legs) > 1
        _live = _lock_and_cap(legs, rid, combo)
        if _live:
            rc['live_window'] = _live
            if _live.get('joint_p') is None:
                raise Reject('live leg: could not price the live game(s)')
            r = dict(r, p_model=min(float(r.get('p_model') or 1), round(_live['joint_p'] * 0.85, 4)))
            _RISK_TLS.dry = bool(dry)
            try:
                rc['risk'] = check(r, p, n, legs, ctx=_RISK_CTX)
            except RiskReject as e:
                raise Reject(f'risk limit (live re-price) {e}', {'risk_rule': str(e).split(':')[0], 'stake_usd': cost})
        if not combo:
            m = _market(legs[0]['ticker'])
            s = order_intake__side(legs[0].get('side'))
            pkt = {'id': rid, 'decision': 'BET', 'ticker': m['ticker'], 'side': s, 'limit_price_cents': p, 'count': n}
            rc.update(pkt, market={'yes_bid': M.yes_bid(m), 'yes_ask': M.yes_ask(m), 'title': m.get('title')})
        else:
            rc['combo_kind'] = _combo_size_check(legs, r.get('combo_kind'))
            col_t, vl = validate_combo(legs)
            pkt = {'id': rid, 'decision': 'BET', 'quote_id': r.get('quote_id'), 'legs': vl, 'joint_p': _joint_p(vl), 'side': order_intake__side(r.get('side', 'yes')), 'limit_price_cents': p, 'count': n, 'collection': col_t}
            rc.update(pkt)
            if r.get('validate_with_kalshi') and _kc_confirm.PUBLIC_BUILD and not _kc_confirm.active_grant():
                rc['validate_with_kalshi'] = 'deferred: creating the combo on Kalshi is a write, so it runs only after your yes'
            elif r.get('validate_with_kalshi'):
                try:
                    c = combos.create(vl, col_t)
                    rc['combo_ticker'] = c.get('market_ticker')
                    m = c.get('market') or {}
                    rc['combo_market'] = {'yes_bid': M.yes_bid(m), 'yes_ask': M.yes_ask(m), 'status': m.get('status')}
                except client.KalshiError as e:
                    raise Reject(f'Kalshi rejected the combo: {e}')
        _injury_gate(rc, [l['ticker'] for l in legs])
        if dry:
            try:
                ftk = rc.get('combo_ticker') or legs[0]['ticker']
                rc['funding'] = orders._fund(ftk, p, n, ref=rid, dry=True)
            except Exception as e:
                rc['funding'] = {'ok': False, 'reason': f'{type(e).__name__}: {e}'}
            rc['status'] = 'validated'
            return rc
        if not gate:
            rc['status'] = 'refused'
            rc['reason'] = 'agent_execution_enabled is false'
            return rc
        res = orders.place_agent(pkt, confirm=_intake_confirm_fn())
        rc['result'] = res
        if res.get('awaiting_confirmation'):
            rc['status'] = 'awaiting_confirmation'
            rc['reason'] = res.get('reason')
            rc['ticket'] = orders.agent_ticket(pkt)
            return rc
        o = res.get('order') or {}
        rc['status'] = 'filled' if o.get('status') == 'executed' else 'resting' if o.get('status') == 'resting' else 'accepted' if res.get('ok') else 'error'
        if not res.get('ok'):
            rc['reason'] = res.get('reason')
        if res.get('ok'):
            try:
                record(rc)
            except Exception as ex:
                lb_warn(f'order {rid}: record()', ex)
        return rc
    if t in ('cancel', 'amend', 'decrease') and (not r.get('order_id')):
        raise Reject(f'{t} needs order_id')
    if t in ('cancel', 'amend', 'decrease'):
        cur = _order(r['order_id'])
        rc['order'] = {k: cur.get(k) for k in ('ticker', 'side', 'action', 'status', 'yes_price', 'no_price', 'remaining_count')}
    if t == 'decrease':
        try:
            by = int(r['reduce_by'])
        except (KeyError, TypeError, ValueError):
            raise Reject('decrease needs reduce_by (int)')
    if t == 'amend':
        if r.get('limit_price_cents') is None and r.get('count') is None:
            raise Reject('amend needs limit_price_cents and/or count')
        r = dict(r, ticker=cur['ticker'], side=cur['side'], action=cur.get('action', 'buy'), limit_price_cents=r.get('limit_price_cents', cur.get(f'{cur['side']}_price')), count=r.get('count', cur.get('remaining_count')))
        p, n = _price_count(r)
    if t == 'sell':
        order_intake__side(r.get('side'))
        p, n = _price_count(r)
        _market(r.get('ticker') or '')
        pos = [x for x in account.positions() if x.get('ticker') == r['ticker']]
        held = float(pos[0].get('position_fp') or pos[0].get('position') or 0) if pos else 0
        if held > 0 and r['side'] != 'yes' or (held < 0 and r['side'] != 'no') or abs(held) < n:
            raise Reject(f'sell {n} {r['side']}: you hold {held:g} in {r['ticker']}')
    if t == 'close':
        tk = r.get('ticker') or ''
        pos = [x for x in account.positions() if x.get('ticker') == tk]
        held = float(pos[0].get('position_fp') or pos[0].get('position') or 0) if pos else 0
        if not held:
            raise Reject(f'no open position in {tk}')
        rc['position'] = held
        if r.get('limit_price_cents') is None:
            raise Reject('close needs limit_price_cents (the lowest price you will sell at)')
        p = int(r['limit_price_cents'])
        n = int(abs(held))
        side = 'yes' if held > 0 else 'no'
    if dry:
        rc['status'] = 'validated'
        return rc
    if not gate:
        rc['status'] = 'refused'
        rc['reason'] = 'agent_execution_enabled is false'
        return rc
    if _kc_confirm.PUBLIC_BUILD:                    # public build: every write needs the user's yes for THIS ticket
        _lv = locals()
        _wt = {'id': rid, 'kind': t, 'action': 'cancel' if t == 'cancel' else t if t in ('amend', 'decrease') else 'sell',
               'ticker': r.get('ticker'), 'side': r.get('side') if t != 'close' else _lv.get('side'),
               'count': _lv.get('n') if t != 'decrease' else _lv.get('by'), 'price_cents': _lv.get('p'), 'order_id': r.get('order_id')}
        _fn = _intake_confirm_fn()
        if not (callable(_fn) and _fn(_wt) is True and _kc_confirm.active_grant()):
            _kc_confirm.revoke()
            rc['status'] = 'awaiting_confirmation'
            rc['reason'] = 'awaiting your confirmation (public build: run `python line_bookie.py confirm`)'
            rc['ticket'] = _wt
            orders._agent_log({'packet_id': rid, 'kind': t, 'outcome': 'awaiting_confirmation', 'request': r})
            return rc
    try:
        if t == 'cancel':
            res = client.delete(f'/portfolio/orders/{r['order_id']}')
        elif t == 'decrease':
            res = client.post(f'/portfolio/orders/{r['order_id']}/decrease', {'reduce_by': by})
        elif t == 'amend':
            res = client.post(f'/portfolio/orders/{r['order_id']}/amend', {'ticker': r['ticker'], 'side': r['side'], 'action': r.get('action', 'buy'), 'count': n, f'{r['side']}_price': p})
        else:
            s = r['side'] if t == 'sell' else side
            res = client.post('/portfolio/orders', {'ticker': r['ticker'], 'side': s, 'action': 'sell', 'count': n, 'type': 'limit', f'{s}_price': p, 'client_order_id': orders.client_order_id_for(f'{rid}:{t}', 'sell')})
        rc['status'] = 'ok'
        rc['result'] = res
    except client.KalshiError as e:
        rc['status'] = 'error'
        rc['reason'] = str(e)
    orders._agent_log({'packet_id': rid, 'kind': t, 'outcome': rc['status'], 'reason': rc.get('reason'), 'request': r})
    return rc
_CLAIM_KEYS = False


INTAKE_RETRY_MAX = 3
INTAKE_RETRY_BUDGET_S = 60.0
INTAKE_RETRY_SLEEP_S = 8.0

def _intake_reason(rc):
    res = rc.get('result') if isinstance((rc or {}).get('result'), dict) else {}
    return str((rc or {}).get('reason') or res.get('reason') or '')

def intake_is_success(rc):
    st = str((rc or {}).get('status') or '')
    if st in ('accepted', 'filled', 'resting', 'validated', 'ok', 'quoted'):
        return True
    res = (rc or {}).get('result')
    return isinstance(res, dict) and res.get('ok') is True and st not in ('error', 'rejected', 'refused')

def intake_is_hard_refusal(reason):
    """True for failures that must never be retried (closed market, dead/hit leg, edge gone, cash/limits, duplicated_legs)."""
    s = str(reason or '').lower()
    if 'not enough cash' in s or 'risk limit' in s or 'exposure cap' in s or 'stake zone' in s:
        return True
    if 'duplicated_legs' in s or 'nested ladder' in s:
        return True
    if 'market status is closed' in s or 'market status is settled' in s or 'market status is finalized' in s or 'markets are closed' in s:
        return True
    if 'dead leg' in s or 'already-hit' in s or 'already hit' in s or 'game is final' in s:
        return True
    if 'no edge' in s:
        return True
    if 'agent_execution_enabled is false' in s or 'orders locked' in s or 'duplicate id' in s:
        return True
    if 'reconcile failed' in s or 'not resending' in s:      # 2026-11-13: outcome unknown and unconfirmable -> never resend
        return True
    if 'funding check failed' in s or 'refused_funding' in s:
        if ('404' in s or 'not_found' in s or 'not found' in s) and 'not enough cash' not in s:
            return False
        return True
    return False

def intake_transient_failure(rc):
    """Retry only: combo 404 not yet listed, timeouts/network, no quote yet / RFQ expired with no maker."""
    if intake_is_success(rc):
        return False
    s = _intake_reason(rc)
    if intake_is_hard_refusal(s):
        return False
    low = s.lower()
    if 'nothing landed' in low:                               # 2026-11-13: reconciled clear after an outcome-unknown write
        return True
    if 'no quote at or under max price' in low:
        return True
    if 'rfq expired' in low or 'quote expired' in low:
        return True
    if 'timeout' in low or 'timed out' in low or 'network error' in low:
        return True
    if '404' in low or 'not_found' in low or 'not found' in low:
        return True
    return False

def intake_reprice_for_retry(r, orig_limit, orig_count):
    """Live-reprice before a retry. Returns (request, hard_rc_or_None). Never raises the original limit or count."""
    r = dict(r or {})
    legs = r.get('legs') or []
    try:
        live = live_check(legs)
    except LiveReject as e:
        return r, {'id': r.get('id'), 'type': r.get('type', 'order'), 'status': 'rejected', 'reason': f'live leg: {e}', 'received': r, 'at': order_intake_now()}
    for row in live.get('live') or []:
        cur, need = row.get('cur'), row.get('need')
        locked = bool(row.get('locked') or (cur is not None and need is not None and cur >= need))
        dead = bool(row.get('dead') or (isinstance(row.get('live_p'), (int, float)) and row['live_p'] < 0.04))
        who = row.get('player') or row.get('ticker') or 'leg'
        if locked:
            return r, {'id': r.get('id'), 'type': r.get('type', 'order'), 'status': 'rejected', 'reason': f'already hit: {who}', 'received': r, 'at': order_intake_now(), 'live_window': live}
        if dead:
            return r, {'id': r.get('id'), 'type': r.get('type', 'order'), 'status': 'rejected', 'reason': f'dead leg: {who}', 'received': r, 'at': order_intake_now(), 'live_window': live}
    jp = live.get('joint_p')
    if jp is None:
        return r, {'id': r.get('id'), 'type': r.get('type', 'order'), 'status': 'rejected', 'reason': 'live leg: could not price the live game(s)', 'received': r, 'at': order_intake_now(), 'live_window': live}
    p_model = round(float(jp) * LIVE_P_HAIRCUT, 4)
    lim = int(orig_limit)
    asks = []
    for lg in legs:
        tk = lg.get('ticker') or lg.get('market_ticker')
        try:
            m = M.market(tk)
            if m.get('status') in ('closed', 'settled', 'finalized'):
                return r, {'id': r.get('id'), 'type': r.get('type', 'order'), 'status': 'rejected', 'reason': f"{tk}: market status is {m.get('status')}", 'received': r, 'at': order_intake_now(), 'live_window': live}
            a = M.yes_ask(m)
            if isinstance(a, int):
                asks.append(a)
        except Exception:
            pass
    if len(asks) == len(legs) and asks:
        import math as _math
        fair = min(99, max(1, _math.ceil(_math.prod(a / 100 for a in asks) * 100) + 3))
        lim = min(int(orig_limit), fair)
    if p_model <= lim / 100.0:
        return r, {'id': r.get('id'), 'type': r.get('type', 'order'), 'status': 'rejected', 'reason': f'no edge at the {lim}c limit (p_model {p_model} vs {lim}c)', 'received': r, 'at': order_intake_now(), 'live_window': live, 'p_model': p_model, 'limit_price_cents': lim}
    out = dict(r, p_model=p_model, joint_p=jp, limit_price_cents=lim, count=min(int(r.get('count') or orig_count), int(orig_count)))
    return out, None

def _intake_attempt(r, orig, dry, resume=False):
    try:
        return handle(r, dry or bool(isinstance(r, dict) and r.get('dry_run')), resume=resume)
    except Reject as e:
        d = r if isinstance(r, dict) else {}
        return {'id': d.get('id') or orig.stem, 'type': d.get('type', 'order'), 'status': 'rejected', 'reason': str(e), 'received': r, 'at': order_intake_now(), **e.extra}
    except client.KalshiError as e:
        d = r if isinstance(r, dict) else {}
        return {'id': d.get('id'), 'type': d.get('type'), 'status': 'error', 'reason': str(e), 'received': r, 'at': order_intake_now()}
    except Exception as e:
        rid = r.get('id') if isinstance(r, dict) else None
        return {'id': rid or orig.stem, 'status': 'error', 'reason': f'{type(e).__name__}: {e}', 'received': r, 'at': order_intake_now()}

def process(path, dry=False, write=True):
    global _CLAIM_KEYS
    orig = Path(path)
    if write:
        claimed = _claim_file(path)
        if claimed is None:
            return None
        path = claimed
    _CLAIM_KEYS = bool(write)
    try:
        return _process(path, orig, dry, write)
    finally:
        _CLAIM_KEYS = False

def _write_receipt(rc):
    """One receipt per ticket: comms/relay/receipt_<id>.json always holds the LATEST status (awaiting_confirmation,
    then filled / resting / accepted / rejected / error / declined / expired). Earlier statuses are kept in
    'history'. Only a re-filed duplicate id gets its own receipt_<id>_dup<stamp>.json, so it never overwrites."""
    _intake_receipts_dir().mkdir(parents=True, exist_ok=True)
    out = _intake_receipts_dir() / f"receipt_{rc['id']}.json"
    dup = rc.get('status') == 'rejected' and str(rc.get('reason', '')).startswith('duplicate id')
    if out.exists():
        if dup:
            out = _intake_receipts_dir() / f"receipt_{rc['id']}_dup{datetime.now():%H%M%S%f}.json"
        else:
            try:
                old = json.loads(out.read_text(encoding='utf-8'))
                rc['history'] = list(old.get('history') or []) + [{k: old.get(k) for k in ('status', 'reason', 'at')}]
            except (OSError, ValueError):
                pass
    tmp = out.with_suffix('.tmp')
    lb_envelope(rc, kind='receipt', severity='high' if rc.get('status') in ('error', 'refused') else 'medium' if rc.get('status') == 'rejected' else 'low', summary=f"order {rc.get('id')}: {rc.get('status')}" + (f" ({str(rc.get('reason'))[:120]})" if rc.get('reason') else ''), dedupe_key=f"line_bookie:receipt:{rc.get('id')}")
    tmp.write_text(json.dumps(rc, indent=1, default=str), encoding='utf-8')
    tmp.replace(out)
    return out


def _process(path, orig, dry=False, write=True):
    try:
        r = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as e:
        r, rc = ({}, {'id': orig.stem, 'status': 'error', 'reason': f'bad json: {e}', 'at': order_intake_now()})
    else:
        # Bounded auto-retry for transient order failures only (2026-11-12).
        # One receipt is written at the end with attempts + reason. Hard refusals are never retried.
        want_retry = isinstance(r, dict) and r.get('type', 'order') == 'order' and not (dry or r.get('dry_run'))
        if _kc_confirm.PUBLIC_BUILD:
            want_retry = False      # public build: a resend is a new ticket and needs a new confirmation
        attempts, t0 = ([], time.time())
        orig_limit = (r or {}).get('limit_price_cents') if isinstance(r, dict) else None
        orig_count = (r or {}).get('count') if isinstance(r, dict) else None
        rc = _intake_attempt(r, orig, dry, resume=False)
        attempts.append({'n': 1, 'status': rc.get('status'), 'reason': _intake_reason(rc) or None, 'at': rc.get('at') or order_intake_now(), 'limit_price_cents': (r or {}).get('limit_price_cents') if isinstance(r, dict) else None})
        while want_retry and intake_transient_failure(rc) and len(attempts) < INTAKE_RETRY_MAX and (time.time() - t0) < INTAKE_RETRY_BUDGET_S:
            left = INTAKE_RETRY_BUDGET_S - (time.time() - t0)
            if left < 3:
                break
            time.sleep(min(INTAKE_RETRY_SLEEP_S, max(0.0, left - 2)))
            if time.time() - t0 >= INTAKE_RETRY_BUDGET_S:
                break
            # 2026-11-13 retry idempotency: after an outcome-unknown write, reconcile BEFORE repricing. Landed -> done
            # (no resend). Unconfirmable -> hard stop. Only a confirmed "nothing landed" goes on to reprice + retry.
            if 'outcome unknown' in _intake_reason(rc).lower() and isinstance(r, dict):
                rcn = orders.reconcile(r.get('id'))
                attempts[-1]['reconcile'] = {'landed': rcn.get('landed'), 'checked': rcn.get('checked'), 'error': rcn.get('error')}
                if rcn.get('landed') is True:
                    o = rcn.get('order') or {}
                    rc = dict(rc, status='filled' if o.get('status') == 'executed' else 'resting' if o.get('status') == 'resting' else 'accepted', reason=None, reconciled='landed', result={'ok': True, 'order': o, 'reconciled': 'landed'})
                    rc.pop('reason', None)
                    break
                if rcn.get('landed') is None:
                    rc = dict(rc, status='error', reason=f"{_intake_reason(rc)}; reconcile failed ({rcn.get('error') or 'unconfirmed'}): not resending")
                    break
            r, hard = intake_reprice_for_retry(r, orig_limit, orig_count)
            if hard:
                rc = hard
                attempts.append({'n': len(attempts) + 1, 'status': rc.get('status'), 'reason': _intake_reason(rc) or None, 'at': rc.get('at') or order_intake_now(), 'limit_price_cents': r.get('limit_price_cents') if isinstance(r, dict) else None, 'stopped': 'hard_refusal_on_reprice'})
                break
            rc = _intake_attempt(r, orig, dry, resume=True)
            attempts.append({'n': len(attempts) + 1, 'status': rc.get('status'), 'reason': _intake_reason(rc) or None, 'at': rc.get('at') or order_intake_now(), 'limit_price_cents': r.get('limit_price_cents') if isinstance(r, dict) else None})
        if isinstance(rc, dict) and attempts:
            rc['attempts'] = attempts
            rc['attempt_count'] = len(attempts)
            if len(attempts) > 1 and not rc.get('reason') and not intake_is_success(rc):
                rc['reason'] = _intake_reason(rc) or attempts[-1].get('reason')
    if not isinstance(rc.get('id'), str) or not rc['id']:
        rc['id'] = orig.stem
    rc['id'] = ''.join((ch if ch.isalnum() or ch in '-_.' else '_' for ch in rc['id']))[:120]
    try:
        pass
        attach_locked_sheet(rc, r if isinstance(r, dict) else {})
    except Exception as ex:
        rc['projection_sheet'] = {'status': 'sheet_unavailable', 'warning': str(ex)[:160], 'regenerate_after_odds': False}
    if isinstance(r, dict) and r.get('type', 'order') == 'order':
        try:
            log_decision(rc)
        except Exception as ex:
            lb_warn(f"intake {rc.get('id')}: log_decision", ex)
    _awaiting = rc.get('status') == 'awaiting_confirmation'
    if _awaiting and write:
        _claim_release(idem_key(r) if isinstance(r, dict) else None)
    if not dry and not _awaiting and not (rc.get('status') == 'rejected' and str(rc.get('reason', '')).startswith('duplicate id')):
        _remember(rc['id'], rc['status'])          # a dry run never burns the id
    if write:
        try:
            log_ticket(rc, r if isinstance(r, dict) else None)
        except Exception as ex:
            lb_warn(f"intake {rc.get('id')}: log_ticket", ex)
    if write:
        out = _write_receipt(rc)
        if _awaiting:                               # public build: parked until you confirm it (python line_bookie.py confirm)
            pending_dir().mkdir(parents=True, exist_ok=True)
            Path(path).replace(pending_dir() / orig.name)
            try:
                os.utime(pending_dir() / orig.name)       # the expiry clock starts when the ticket is parked
            except OSError:
                pass
            _surface_pending(rc, r if isinstance(r, dict) else {})
        else:
            _intake_done_dir().mkdir(parents=True, exist_ok=True)
            Path(path).replace(_intake_done_dir() / f'{datetime.now():%Y%m%d_%H%M%S}_{orig.name}')
        rc['_receipt'] = str(out)
        lb_receipt_hooks(rc, r if isinstance(r, dict) else {}, orig)
    return rc

def once(dry=False):
    _intake_req_dir().mkdir(parents=True, exist_ok=True)
    for c in _intake_req_dir().glob('*.json.claimed*'):
        try:
            try:
                cpid = int(c.name.rsplit('.claimed', 1)[1])
            except (IndexError, ValueError):
                cpid = 0
            dead = bool(cpid) and cpid != os.getpid() and not _pid_is_lb(cpid)   # 2026-11-13: killed mid-send -> restore now
            if dead or time.time() - c.stat().st_mtime > 600:
                os.replace(c, c.with_name(c.name.split('.claimed')[0]))
        except OSError as ex:
            lb_warn(f'intake: restore stale claim {c.name}', ex)
    fs = sorted(_intake_req_dir().glob('*.json'))
    return [rc for rc in (process(f, dry) for f in fs) if rc is not None]

def order_intake_cli():
    ap = argparse.ArgumentParser()
    ap.add_argument('--once', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--file')
    a = ap.parse_args()
    if a.file:
        print(json.dumps(process(a.file, a.dry_run, write=False), indent=1, default=str))
    else:
        for rc in once(a.dry_run):
            print(rc['id'], rc['status'], rc.get('reason', ''))

# =============================================================================
# SECTION slate  (from slate.py)
# =============================================================================
"""slate.py - tonight's NBA + soccer slate and the per-game build (2026-10-26).

games(day=None, favorites_only=None) -> [game dicts], one per game id (deduped), each:
    {key, lane, league, event_id, home, away, home_name, away_name, tip (aware ET), label, favorites: [...]}
  key = "nba:<event_id>" / "soccer:<league>:<event_id>". Favorite-vs-favorite is still ONE game, tagged with both.
  favorites_only: None -> favorites if any are set, else every game.
build(g, steps=("recheck", "sim", "coach", "packet", "notify"), coach=None, inbox=None, log=print)
  recheck  live injury report refreshed (injury_sync, NBA) - lineups/pre-tip are folded in by the sim itself
  sim      1000 uncoached runs (per-run score_pairs / player_runs saved)
  coach    one married-coach game for BOTH sides (coach=None -> bookie_tunables coach_provider; 'off' = offline)
  packet   Kalshi odds on every line + sim_p + data_conflicts -> agent inbox (send_to_agent), tagged with key/favorites
  notify   one owner summary (owner_inbox) per game
Returns {"key", "packet", "notify", "steps": {...}, "error"}. Never raises."""
import json
import os
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
for _p in (ROOT, ROOT / 'basketball' / 'micro', ROOT / 'soccer' / 'micro'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
slate_SOCCER_LEAGUES = ('epl', 'la_liga', 'serie_a', 'bundesliga', 'ligue_1', 'mls')

def _jload(p, d):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return d

def slate_favorites():
    return _jload(ROOT / 'config' / 'favorites.json', {}) or {}

def slate_tunables():
    t = _jload(ROOT / 'config' / 'bookie_tunables.json', {}) or {}
    return {k: v.get('value') if isinstance(v, dict) and 'value' in v else v for k, v in t.items()}

def _nba(day):
    import gameflow as GF
    cfg = GF.sim.load_teams_config()
    out = []
    for g in GF.games_on(day):
        if g.get('completed'):
            continue
        out.append({'key': f'nba:{g.get('event_id') or g['away'] + '@' + g['home'] + ':' + day}', 'lane': 'nba', 'league': 'nba', 'event_id': g.get('event_id'), 'home': g['home'], 'away': g['away'], 'home_name': cfg.get(g['home'], {}).get('display_name', g['home']), 'away_name': cfg.get(g['away'], {}).get('display_name', g['away']), 'tip': g['tip'].astimezone(ET) if g.get('tip') else None, 'label': GF.label(g), 'raw': g})
    return out

def _soccer(day, include_recent=False):
    import sc_match as SM
    out = []
    for lg in slate_SOCCER_LEAGUES:
        try:
            fx = SM.fixtures(lg, 2, include_recent=include_recent)
        except Exception:
            continue
        for f in fx:
            d = f.get('date')
            if not d or d.astimezone(ET).date().isoformat() != day:
                continue
            out.append({'key': f'soccer:{f['league']}:{f.get('event') or f['home'] + '-' + f['away']}', 'lane': 'soccer', 'league': f['league'], 'event_id': f.get('event'), 'home': f['home'], 'away': f['away'], 'home_name': f['home'].replace('_', ' ').title(), 'away_name': f['away'].replace('_', ' ').title(), 'tip': d.astimezone(ET), 'label': f.get('label') or f'{f['away']} @ {f['home']}', 'completed': bool(f.get('completed')), 'raw': f})
    return out

def _parse_et(s):
    if not s:
        return None
    if isinstance(s, datetime):
        return s.astimezone(ET) if s.tzinfo else s.replace(tzinfo=ET)
    text = str(s).replace(' ET', '').strip()
    for fmt, n in (('%Y-%m-%d %H:%M', 16), ('%Y-%m-%dT%H:%M:%S', 19), ('%Y-%m-%d', 10)):
        try:
            return datetime.strptime(text[:n], fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    return None

def game_from_packet(d, key=None):
    """Rebuild a slate game from a game_package when the fixture has dropped off. None if it cannot."""
    if not isinstance(d, dict):
        return None
    key = key or d.get('game_key')
    if not key:
        return None
    tl = d.get('team_learnings') or {}

    def slug(p):
        try:
            parts = Path(str(p)).parts
            return parts[-2] if parts and str(parts[-1]).upper().startswith('LEARNINGS') else None
        except (TypeError, IndexError):
            return None
    home = slug(tl.get('home')) or d.get('home_slug') or d.get('home')
    away = slug(tl.get('away')) or d.get('away_slug') or d.get('away')
    if not home or not away:
        return None
    tip = _parse_et(d.get('kickoff_et')) or _parse_et(d.get('tip')) or _parse_et(d.get('date'))
    lane = 'nba' if str(key).startswith('nba:') else 'soccer'
    ev = d.get('event') or d.get('event_id')
    if not ev and ':' in str(key):
        ev = str(key).rsplit(':', 1)[-1]
    league = d.get('league')
    if not league and str(key).count(':') >= 2:
        league = str(key).split(':')[1]
    return {'key': key, 'lane': lane, 'league': league, 'event_id': ev, 'home': home, 'away': away, 'home_name': d.get('home_name') or str(d.get('home') or home).replace('_', ' ').title(), 'away_name': d.get('away_name') or str(d.get('away') or away).replace('_', ' ').title(), 'home_abbr': d.get('home_abbr'), 'away_abbr': d.get('away_abbr'), 'tip': tip, 'label': d.get('label') or f'{away} @ {home}', 'favorites': d.get('favorites') or ['packet'], 'favorites_on': d.get('favorites') or ['packet'], 'completed': True, 'from_packet': True, 'raw': {'league': league, 'event': ev, 'date': tip, 'home': home, 'away': away, 'label': d.get('label'), 'comp': d.get('comp'), 'knockout': d.get('knockout'), 'first_leg': d.get('first_leg'), 'neutral': d.get('neutral'), 'slug': d.get('slug'), 'comp_label': d.get('comp_label'), 'away_league': d.get('away_league') or league}}

def slate_games(day=None, favorites_only=None, include_recent=False):
    day = str(day or datetime.now(ET).date().isoformat())[:10]
    fav = slate_favorites()
    fn = set(fav.get('nba') or [])
    fs = set(fav.get('soccer') or [])
    allg = []
    for fn_ in (_nba, _soccer):
        try:
            allg += fn_(day, include_recent=include_recent) if fn_ is _soccer else fn_(day)
        except Exception as e:
            allg.append({'key': f'error:{fn_.__name__}', 'lane': fn_.__name__[1:], 'error': f'{type(e).__name__}: {e}'})
    seen, out = ({}, [])
    for g in allg:
        if 'error' in g:
            out.append(g)
            continue
        if g['key'] in seen:
            continue
        ids = [t if g['lane'] == 'nba' else f'{g['league']}/{t}' for t in (g['home'], g['away'])]
        tags = [i for i in ids if i in fn or i in fs]
        g['favorites'] = tags
        g['favorites_on'] = [i for i in tags if (fav.get('enabled') or {}).get(i, True)]
        if not g['favorites_on'] and (not (fn or fs) or slate_tunables().get('cadence_whole_slate')):
            g['favorites'] = g['favorites'] or ['slate']
            g['favorites_on'] = ['slate']
        seen[g['key']] = g
        out.append(g)
    use_fav = bool(fn or fs) if favorites_only is None else favorites_only
    if use_fav:
        out = [g for g in out if 'error' in g or g['favorites']]
    return sorted(out, key=lambda g: g.get('tip') or datetime.max.replace(tzinfo=ET))
COACH_KEYS = ('coached_game', 'coached_match', 'coached_mc', 'lever_legend', 'rules_alert', 'coach_notes', 'coach')

def coach_mode_on():
    return slate_tunables().get('coach_mode_enabled', True) is not False

def coachless(path, coach_on=None):
    """Stamp coach_mode on the packet; when off, drop every coached section/field (sim only). Atomic, never raises."""
    coach_on = coach_mode_on() if coach_on is None else coach_on
    try:
        p = Path(path)
        d = json.loads(p.read_text(encoding='utf-8'))
        d['coach_mode'] = 'on' if coach_on else 'off'
        if not coach_on:
            d.update(coach_packet_status(None, enabled=False))
            for k in COACH_KEYS:
                d.pop(k, None)
            for rows in (d.get('players_table') or {}).values():
                for r in rows if isinstance(rows, list) else []:
                    if isinstance(r, dict):
                        r.pop('coached_game_line', None)
            d['coach_mode_note'] = 'coach mode off: no coached game; reason from the 1000-run sim, market and learnings only'
        readiness_attach(d)
        tmp = p.with_suffix('.tmp')
        tmp.write_text(json.dumps(d, indent=1, default=str), encoding='utf-8')
        os.replace(tmp, p)
    except (OSError, ValueError, TypeError):
        pass

def _coach_live_configured():
    """True when a live coach can run: an xAI/Grok key or OLLAMA_BASE_URL (old names OLLAMA_URL / OLLAMA_LOCAL_URL
    still accepted) in the environment or bots\\.env (names only)."""
    names = ('XAI_API_KEY', 'GROK_API_KEY', 'THEXAIAPI_KEY', 'OLLAMA_BASE_URL', 'OLLAMA_URL', 'OLLAMA_LOCAL_URL')
    if any((os.environ.get(n) or '').strip() for n in names):
        return True
    try:
        env = _env()
    except Exception:
        return False
    return any((env.get(n) or '').strip() for n in names)

def _coach_mode(coach):
    """coach_provider: auto (public default) -> live when a key is configured, offline heuristic otherwise."""
    c = (coach or slate_tunables().get('coach_provider') or 'auto').lower()
    if c == 'auto':
        return 'live' if _coach_live_configured() else 'heuristic'
    return 'heuristic' if c in ('off', 'heuristic', 'none') else 'live'

def _tag(path, g):
    """Put the slate key + favorites on the written packet (atomic rewrite)."""
    try:
        p = Path(path)
        d = json.loads(p.read_text(encoding='utf-8'))
        d['game_key'] = g['key']
        d['favorites'] = g.get('favorites') or []
        d['tip'] = g['tip'].isoformat()
        t_ = slate_tunables()
        d['stake_zone'] = {'min_usd': t_.get('stake_min_usd'), 'max_usd': t_.get('stake_max_usd'), 'cost': 'count x limit_price_cents / 100, per bet (single or combo)'}
        if g.get('lane') != 'nba':
            try:
                pass
                stack(d)
            except Exception as e:
                d['stack_error'] = f'{type(e).__name__}: {e}'
        try:
            pass
            d['team_learnings'] = paths_for(g)
        except Exception as e:
            d['team_learnings'] = {'error': str(e)}
        try:
            pass
            enrich(d, g)
        except Exception as e:
            d['extras_error'] = f'{type(e).__name__}: {e}'
        if g.get('lane') in ('nba', 'soccer'):
            try:
                pass
                d['sports_proposals'] = sim_proposals_build(d, t_)
                pass
                d['sports_coverage'] = review(d, float(t_.get('stake_min_usd') or 0.5), regular_range=(int(t_.get('regular_combo_min_legs') or 2), int(t_.get('regular_combo_max_legs') or 10)))
                pass
                d['coverage_decision'] = chair_gateway_evaluate(dict(d, tip=g['tip'].isoformat()), now=datetime.now(ET))
            except Exception as ex:
                d['sports_coverage'] = {'status': 'review_error', 'reason': f'{type(ex).__name__}: {ex}', 'requires_manual_review': True}
        readiness_attach(d)
        lb_packet_hook(d, g)
        tmp = p.with_suffix('.tmp')
        tmp.write_text(json.dumps(d, indent=1, default=str), encoding='utf-8')
        os.replace(tmp, p)
    except (OSError, ValueError):
        pass

def slate_build(g, steps=('recheck', 'sim', 'coach', 'packet', 'notify'), coach=None, inbox=None, log=print, ctx=None):
    """ctx carries pkt/coached between separate cadence fires in one process (optional)."""
    res = {'key': g.get('key'), 'steps': {}, 'packet': None, 'notify': None, 'error': None}
    ctx = ctx if ctx is not None else {}
    old_tls = getattr(_INBOX_TLS, 'inbox', None)
    if inbox:                                      # thread-local: never touches P.inbox or the process env
        Path(inbox).mkdir(parents=True, exist_ok=True)
        _INBOX_TLS.inbox = Path(inbox)
    mode = _coach_mode(coach)
    coach_on = coach_mode_on()
    if not coach_on:
        steps = tuple((s for s in steps if s != 'coach'))
        ctx.pop('co', None)
    try:
        _build(g, steps, mode, ctx, res)
        if res.get('packet'):
            coachless(res['packet'], coach_on)
    finally:
        _INBOX_TLS.inbox = old_tls
    log(f'slate {g.get('key')}: steps={list(res['steps'])} packet={res['packet']} error={res['error']}')
    return res

def _build(g, steps, mode, ctx, res):
    need_pkt = any((x in steps for x in ('coach', 'packet', 'notify')))
    if not need_pkt and 'sim' not in steps:
        steps = tuple(steps)
    try:
        if 'recheck' in steps:
            if g['lane'] == 'nba':
                import injury_sync as IS
                c = IS.fetch(force=True)
                res['steps']['recheck'] = {'fetched_at': c.get('fetched_at'), 'teams': len(c.get('teams') or {})}
            else:
                res['steps']['recheck'] = {'note': 'soccer lineups are pulled by the sim (sc_match.prepare)'}
        if not need_pkt and 'sim' not in steps:
            return
        if g['lane'] == 'nba':
            import gameflow as GF
            r = g['raw']
            if 'sim' in steps or (need_pkt and 'pkt' not in ctx):
                ctx['pkt'] = GF.run_sim(g['home'], g['away'], sims=int(ctx.get('sims_n') or 1000), event_id=r.get('event_id'), tip=r.get('tip'), log_closing=False)
                ctx['sims_used'] = int(ctx.get('sims_n') or 1000)
                res['steps']['sim'] = {'dir': ctx['pkt'].get('dir')}
            if 'coach' in steps:
                ctx['co'] = GF.coach_game(ctx['pkt'], mode)
                res['steps']['coach'] = {'provider': mode, 'ok': bool(ctx['co'] and ctx['co'].get('ok'))}
            if 'packet' in steps:
                res['packet'] = GF.send_to_agent(ctx['pkt'], ctx.get('co'))
                _tag(res['packet'], g)
            if 'notify' in steps:
                res['notify'] = GF.send_to_owner(ctx['pkt'], ctx.get('co'))
        else:
            import sc_flow as F
            import sc_coach as CO
            f = g['raw']
            if 'sim' in steps or (need_pkt and 'pkt' not in ctx):
                ctx['pkt'] = F.run_sim(f['league'], f['home'], f['away'], f.get('away_league'), f.get('event'), f.get('date'), f.get('comp'), f.get('knockout'), first_leg=f.get('first_leg'), neutral=f.get('neutral'), label=f.get('comp_label'), slug=f.get('slug'))
                res['steps']['sim'] = {'path': ctx['pkt'].get('path')}
            if 'coach' in steps:
                orig = CO.pregame
                if mode == 'heuristic':
                    CO.pregame = lambda c, spec, persona: orig(c, f'heuristic:{persona}', persona)
                try:
                    ctx['co'] = F.coach_match(ctx['pkt'])
                finally:
                    CO.pregame = orig
                res['steps']['coach'] = {'provider': mode, 'ok': bool(ctx['co'] and ctx['co'].get('ok'))}
            if 'packet' in steps:
                res['packet'] = F.send_to_agent(ctx['pkt'], ctx.get('co'))
                _tag(res['packet'], g)
            if 'notify' in steps:
                res['notify'] = F.send_to_owner(ctx['pkt'], ctx.get('co'))
    except Exception as e:
        res['error'] = f'{type(e).__name__}: {e}'
        res['trace'] = traceback.format_exc()[-800:]

# =============================================================================
# SECTION cadence  (from cadence.py)
# =============================================================================
"""cadence.py - per-game scheduler for Line Bookie (2026-10-26). Nothing fires unless
config\\bookie_tunables.json cadence_enabled = true (checked every tick, so the menu toggle works live).

Per game on tonight's slate (slate.py: NBA + soccer, deduped by game id; only games with an ON favorite):
  warmup   start - cadence_warmup_min    live injury report refresh
  sims     start - cadence_recheck_min   injury recheck + 1000-run sim + married-coach game (both teams)
  packet   start - packet_lead_min       injury recheck (re-sim if a status changed) + Kalshi odds -> agent inbox
                                         + ONE owner note for the game (favorite vs favorite = one packet, both tagged)
  settle   start + 4h NBA / 2.5h soccer  results stub into both teams' LEARNINGS.md (retries until final)
  close_snap  tip-6 to tip-1             pre-tip yes_bid/ask on ticketed legs (not a step, not a trade)
Late boot catch-up (2026-11-12): a pre-tip step (warmup/sims/packet/lineup) whose normal window passed still runs,
in order, until tip - 30 s (sims scale down to finish before tip, packet flagged catch_up). Pre-tip steps are skipped
only once the game has tipped, or warmup/sims when a later step already went out. Settle is skipped after start + 24h.
Idempotent: logs\\cadence_ledger.jsonl holds one 'sent'/'skipped' row per (game key, step); a restart or rescan
never fires a step twice. Errors retry on the next tick, MAX_TRIES per step. Every fire -> logs\\cadence.jsonl.

    python cadence.py plan          upcoming fires for today (read only)
    python cadence.py once          one tick
    python cadence.py run           loop (tick 60 s, slate rescan 15 min), single instance (logs\\cadence.lock)"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(ROOT))
LOGS = ROOT / 'logs'
cadence_LEDGER = LOGS / 'cadence_ledger.jsonl'
FIRES = LOGS / 'cadence.jsonl'
LOCK = LOGS / 'cadence.lock'
STOP = LOGS / 'cadence.stop'
def _runtime_root():
    return Path(os.environ['LB_ROOT']) if os.environ.get('LB_ROOT') else ROOT
def _cadence_fires_path():
    return Path(os.environ.get('LB_CADENCE_LOG') or _runtime_root() / 'logs' / 'cadence.jsonl')
def _cadence_ledger_path():
    return Path(os.environ.get('LB_CADENCE_LEDGER') or _runtime_root() / 'logs' / 'cadence_ledger.jsonl')
MAX_TRIES = 3
TICK_S, RESCAN_S = (60, 900)
STEPS = ('warmup', 'sims', 'packet', 'lineup', 'settle')

def cadence_now():
    return datetime.now(ET)

def cadence__tun():
    t = slate_tunables()

    def num(k, d):
        try:
            return int(t.get(k)) if t.get(k) not in (None, '') else d
        except (TypeError, ValueError):
            return d
    return {'enabled': bool(t.get('cadence_enabled')), 'lead': num('packet_lead_min', 60), 'warm': num('cadence_warmup_min', 180), 'recheck': num('cadence_recheck_min', 90), 'soccer_lead': num('soccer_packet_lead_minutes', 75), 'resim_min': num('lineup_resim_min_minutes', 12), 'lanes': {'nba': t.get('lane_nba', True) is not False, 'soccer': t.get('lane_soccer', True) is not False}}

def cadence__jl(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, default=str) + '\n')

def ledger():
    """{(key, step): last row}."""
    out = {}
    try:
        for x in _cadence_ledger_path().read_text(encoding='utf-8').splitlines():
            if x.strip():
                r = json.loads(x)
                out[r['key'], r['step']] = r
    except (OSError, ValueError):
        pass
    return out

def schedule(g, tn=None):
    """-> [(step, at, deadline)] for one game."""
    tn = tn or cadence__tun()
    T = g['tip']
    lead = timedelta(minutes=tn['lead'] if g['lane'] == 'nba' else tn.get('soccer_lead', tn['lead']))
    rec = timedelta(minutes=max(tn['recheck'], lead.total_seconds() / 60 + (10 if g['lane'] == 'nba' else 30)))
    warm = timedelta(minutes=max(tn['warm'], tn['recheck'] + 10))
    after = timedelta(hours=4 if g['lane'] == 'nba' else 2.5)
    return [('warmup', T - warm, T - rec), ('sims', T - rec, T - lead), ('packet', T - lead, T - timedelta(minutes=5)), ('lineup', T - lead + timedelta(minutes=2), T - timedelta(minutes=5)), ('settle', T + after, T + timedelta(hours=24))]

def eligible(g, tn=None):
    tn = tn or cadence__tun()
    return 'error' not in g and g.get('tip') and tn['lanes'].get(g['lane'], True) and bool(g.get('favorites_on'))

def tracked_games(day=None):
    """Live slate plus soccer games cadence already tracked that fell off fixtures().

    fixtures() drops a game 2h after kick. Soccer settle opens at tip+2.5h, so a rescan
    that only reads the live slate never runs settle. Hold today and yesterday, and only
    keep a post-kick soccer game if the ledger already has it. Packet rebuild is the fallback
    when the schedule row is gone.
    """
    tnow = cadence_now()
    led = ledger()
    led_keys = {k for k, _step in led}
    days = [str(day)[:10]] if day else [tnow.date().isoformat(), (tnow - timedelta(days=1)).date().isoformat()]
    gs = {}
    for d in days:
        for g in slate_games(d, favorites_only=True, include_recent=True):
            if 'error' in g:
                continue
            tip = g.get('tip')
            if g.get('lane') == 'soccer' and tip and (tnow > tip + timedelta(hours=2)) and (g['key'] not in led_keys):
                continue
            gs.setdefault(g['key'], g)
    need = []
    for k in led_keys:
        if k in gs:
            continue
        if (led.get((k, 'settle')) or {}).get('status') in ('sent', 'skipped'):
            continue
        if any(((led.get((k, s)) or {}).get('status') == 'sent' for s in ('warmup', 'sims', 'packet'))):
            need.append(k)
    if need:
        comms = ROOT / 'comms'
        files = sorted(comms.rglob('line_bookie - *.json'), key=os.path.getmtime, reverse=True) if comms.exists() else []
        for p in files[:500]:
            if not need:
                break
            try:
                d = json.loads(p.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            k = d.get('game_key')
            if k not in need or d.get('kind') != 'game_package':
                continue
            g = game_from_packet(d, k)
            if g and g.get('tip'):
                gs[k] = g
                need.remove(k)
    return gs

def plan(day=None):
    tn = cadence__tun()
    led = ledger()
    rows = []
    for g in tracked_games(day).values():
        if not eligible(g, tn):
            continue
        for step, at, dl in schedule(g, tn):
            st = led.get((g['key'], step))
            rows.append({'key': g['key'], 'label': g.get('label'), 'favorites': g['favorites_on'], 'step': step, 'at': at, 'deadline': dl, 'state': (st or {}).get('status', 'pending')})
    return sorted(rows, key=lambda r: r['at'])

def in_active_hours(t=None):
    """config active_hours = "HH:MM-HH:MM" ET (may wrap midnight, e.g. 08:00-02:00). Blank/invalid = always on.
    Outside the window the loop keeps running but fires nothing; steps whose window passed are skipped, not chased."""
    spec = str(slate_tunables().get('active_hours') or '').strip()
    if not spec:
        return True
    try:
        a, b = [datetime.strptime(x.strip(), '%H:%M').time() for x in spec.split('-')]
    except ValueError:
        return True
    cur = (t or cadence_now()).time()
    return a <= cur < b if a < b else cur >= a or cur < b

PRETIP_STEPS = ('warmup', 'sims', 'packet', 'lineup')

def catchup_open(g, step, st, led, current):
    """Late boot catch-up (2026-11-12): a pre-tip step whose normal window passed still runs, in order,
    until the game tips. Stays skipped after tip, or (warmup/sims) when a later step already went out."""
    if step not in PRETIP_STEPS or not g.get('tip') or current >= g['tip'] - timedelta(seconds=30):
        return False
    if st.get('status') == 'sent' or (st.get('status') == 'skipped' and (not str(st.get('why', '')).startswith('missed window'))):
        return False
    later = [x for x in PRETIP_STEPS[PRETIP_STEPS.index(step) + 1:] if x != 'lineup']
    if any(((led.get((g['key'], x)) or {}).get('status') == 'sent' for x in later)):
        return False
    return True

def catchup_sims(g, current=None, full=1000):
    """Sim count that finishes before tip. Full raw+coached 1000 takes 12-16 min on the desk (Nov 12: DET@WAS 12.5, TOR@PHI 16).
    Keep 4 min for packet + lineup; scale down in steps of 50, floor 100. Tunable cadence_full_sim_minutes (default 16)."""
    try:
        full_min = float(slate_tunables().get('cadence_full_sim_minutes') or 16)
    except (TypeError, ValueError):
        full_min = 16.0
    if not g.get('tip'):
        return full
    avail = (g['tip'] - (current or cadence_now())).total_seconds() / 60 - 4
    if avail >= full_min:
        return full
    return max(100, int(full * max(avail, 0) / full_min) // 50 * 50)

class Runner:

    def __init__(self):
        self.games, self.scanned, self.ctx, self.snap = ({}, 0.0, {}, {})
        self.lineup_state = {}

    def rescan(self, force=False):
        if force or time.time() - self.scanned > RESCAN_S or (not self.games):
            self.games, self.scanned = (tracked_games(), time.time())

    def _statuses(self, g):
        if g['lane'] != 'nba':
            return {}
        try:
            import injury_sync as IS
            live = {}
            for t in (g['home'], g['away']):
                live.update({k: v.get('status') for k, v in IS.team_live(t).items()})
            return live
        except Exception:
            return {}

    def fire(self, g, step):
        ctx = self.ctx.setdefault(g['key'], {})
        if step == 'warmup':
            r = slate_build(g, steps=('recheck',), log=lambda m: None, ctx=ctx)
            pass
            r['refresh'] = refresh_bg(g)          # 2026-11-26: never block the tick (first boot hung here for 12+ min)
            return r
        if step == 'sims':
            ctx['sims_n'] = catchup_sims(g)
            r = slate_build(g, steps=('recheck', 'sim', 'coach'), log=lambda m: None, ctx=ctx)
            self.snap[g['key']] = self._statuses(g)
            return r
        if step == 'packet':
            slate_build(g, steps=('recheck',), log=lambda m: None, ctx=ctx)
            changed = self.snap.get(g['key']) is not None and self._statuses(g) != self.snap[g['key']]
            pass
            try:
                lst = confirmed(g)
            except Exception as e:
                lst = {'status': 'projected', 'error': str(e)}
            if lst['status'] == 'confirmed' and (not ctx.get('sim_confirmed')):
                if g['lane'] == 'nba' or not all((((ctx.get('pkt') or {}).get('lineups') or {}).get(s) for s in ('home', 'away'))):
                    changed = True
            steps = (('sim', 'coach') if changed or 'pkt' not in ctx else ()) + ('packet', 'notify')
            preparation = tuple((x for x in steps if x not in ('packet', 'notify')))
            if preparation:
                ctx['sims_n'] = catchup_sims(g)
                prep = slate_build(g, steps=preparation, log=lambda m: None, ctx=ctx)
                if prep.get('error'):
                    return prep
            if cadence_now() >= g['tip'] - timedelta(seconds=30):
                return {'error': 'prestart recovery deadline reached; no packet emitted'}
            r = slate_build(g, steps=('packet', 'notify'), log=lambda m: None, ctx=ctx)
            r['resimmed'] = bool(changed or 'sim' in steps)
            if r.get('packet'):
                lineup_lock_stamp(r['packet'], lineup_status=lst['status'], lineup_confirmed=lst)
                self.lineup_state[g['key']] = lst['status']
                n_s = int(ctx.get('sims_used') or 1000)
                if ctx.get('catch_up') or n_s < 1000:
                    lineup_lock_stamp(r['packet'], catch_up=dict(ctx.get('catch_up') or {}, sims=n_s, reduced_sims=n_s < 1000, note='late boot catch-up: steps ran after their normal window' + ('; reduced sim count to finish before tip' if n_s < 1000 else '')))
            if r.get('packet'):
                self.ctx.pop(g['key'], None)
            return r
        if step == 'lineup':
            pass
            pk = next((x.get('packet') for x in reversed(cadence__rows(_cadence_fires_path())) if x.get('key') == g['key'] and x.get('step') == 'packet' and x.get('packet')), None)
            if not pk:
                return {'retry': True, 'why': 'no packet yet'}
            if self.lineup_state.get(g['key']) == 'confirmed':
                return {'error': None, 'why': 'packet already built on the confirmed lineup'}
            st = confirmed(g)
            if st['status'] != 'confirmed':
                ic = injury_conflicts(g, pk)
                fp = '|'.join(sorted((f'{c['name']}:{c['status']}' for c in ic)))
                if g['key'] + ':inj' not in self.lineup_state:
                    last = next((x for x in reversed(cadence__rows(_cadence_fires_path())) if x.get('key') == g['key'] and x.get('step') == 'lineup' and (x.get('status') in ('injury_flag', 'injury_resim'))), None)
                    if last:
                        self.lineup_state[g['key'] + ':inj'] = '|'.join(sorted((f'{c['name']}:{c['status']}' for c in last.get('conflicts') or [])))
                if ic and self.lineup_state.get(g['key'] + ':inj') != fp:
                    self.lineup_state[g['key'] + ':inj'] = fp
                    left = (g['tip'] - cadence_now()).total_seconds() / 60
                    hard = [c for c in ic if c['action'] == 'zero']
                    if hard and left >= cadence__tun()['resim_min']:
                        r = slate_build(g, steps=('recheck', 'sim', 'coach', 'packet', 'notify'), log=lambda m: None, ctx={})
                        if r.get('packet'):
                            lineup_lock_stamp(r['packet'], lineup_status='projected', injury_conflicts=ic, supersedes=pk, packet_update=True)
                        packet_update(g, pk, st, ic, r.get('packet'), 'injury status vs sim minutes: re-simmed (Out/Doubtful zeroed by recheck); DTD/Q scaled in conflicts')
                        cadence__jl(_cadence_fires_path(), {'key': g['key'], 'step': 'lineup', 'status': 'injury_resim', 'conflicts': ic, 'at': cadence_now()})
                    else:
                        packet_update(g, pk, st, ic, None, 'injury status vs sim minutes: use scaled_min in conflicts (DTD/Q x0.75, Out/Doubtful 0)')
                        cadence__jl(_cadence_fires_path(), {'key': g['key'], 'step': 'lineup', 'status': 'injury_flag', 'conflicts': ic, 'at': cadence_now()})
                return {'retry': True, 'why': 'waiting for confirmed lineup'}
            conf = diff(g, pk, st)
            left = (g['tip'] - cadence_now()).total_seconds() / 60
            if conf and left >= cadence__tun()['resim_min']:
                ctx2 = {}
                r = slate_build(g, steps=('recheck', 'sim', 'coach', 'packet', 'notify'), log=lambda m: None, ctx=ctx2)
                if r.get('packet'):
                    lineup_lock_stamp(r['packet'], lineup_status='confirmed', lineup_confirmed=st, supersedes=pk, packet_update=True)
                up = packet_update(g, pk, st, conf, r.get('packet'), 'material lineup change: re-simmed + coached on the confirmed lineup')
                self.lineup_state[g['key']] = 'confirmed'
                return {'error': r.get('error'), 'packet': r.get('packet') or up, 'resimmed': True}
            note = 'material change but too close to tip to re-sim: use conflicts, sim is projected' if conf else 'confirmed lineup matches the sim: no change'
            up = packet_update(g, pk, st, conf, None, note)
            if not conf:
                lineup_lock_stamp(pk, lineup_status='confirmed', lineup_confirmed=st)
            self.lineup_state[g['key']] = 'confirmed'
            return {'error': None, 'packet': up, 'resimmed': False}
        if step == 'settle':
            pass
            pk = next((x.get('packet') for x in reversed(cadence__rows(_cadence_fires_path())) if x.get('key') == g['key'] and x.get('packet')), None)
            r = settle(g, pk)
            if not r.get('done'):
                return {'retry': True, 'error': None, 'why': r.get('why')}
            try:
                au = autopsy_run(g, pk)
                au = au if isinstance(au, dict) else {'done': False, 'error': f'autopsy returned {type(au).__name__}'}
            except Exception as e:
                au = {'done': False, 'error': f'{type(e).__name__}: {e}'}
            if not au.get('done') and cadence_now() < g['tip'] + timedelta(hours=20):
                return {'retry': True, 'why': f'autopsy not written yet: {au.get('why') or au.get('error')}'}
            try:
                pass
                sm = au.get('summary') or {}
                if sm.get('tickets'):
                    send(f'Line Bookie autopsy {g.get('label')}: {sm.get('won', 0)}-{sm.get('lost', 0)} on {sm.get('tickets', 0)} tickets, P&L {sm.get('pnl_usd_if_live', 0):+} (if live). In inbox.')
            except Exception as ex:
                lb_warn(f"settle {g.get('key')}: autopsy notify", ex)
            return {'error': None, 'paths': r.get('paths'), 'packet': au.get('path'), 'autopsy': au}

    def tick(self):
        meeting_lane_check()
        try:
            import box_cards as BC
            BC.drain()
        except Exception as ex:
            lb_warn('tick: box_cards drain', ex)
        tn = cadence__tun()
        if not tn['enabled']:
            return 'cadence_enabled is false: idle'
        if not in_active_hours():
            return f'outside active_hours ({slate_tunables().get('active_hours')}): idle'
        if meeting_paused():
            _orders()
            return f"paused by the agent meeting lane ({meeting_state().get('pause_reason') or 'no reason'}): order intake still drains, no new sims/packets"
        self.rescan()
        _orders()
        _weather_lane_step()
        led = ledger()
        t = cadence_now()
        fired = 0
        due = []
        for g in self.games.values():
            if not eligible(g, tn):
                continue
            sch = schedule(g, tn)
            late = any((s_ in PRETIP_STEPS and t > d_ for s_, _a, d_ in sch))
            for step, at, dl in sch:
                k = g['tip'] if late and step in PRETIP_STEPS else dl
                due.append((k, STEPS.index(step), g, step, at, dl))
        due.sort(key=lambda x: (x[0], x[1]))
        for _k, _i, g, step, at, dl in due:
            # 2026-11-13: --stop (or a menu stop) lands between games, not only after the whole pass
            if _cadence_stop_path().exists() or (getattr(self, 'stop_event', None) is not None and self.stop_event.is_set()):
                bookie_log(f'cadence pass stopped early: stop requested ({fired} fired so far)')
                return f'tick stopped early: {fired} fired before the stop request'
            if True:
                st = led.get((g['key'], step)) or {}
                pass
                t = cadence_now()
                recovery = recoverable(g, step, st, at, dl, t) or catchup_open(g, step, st, led, t)
                if st.get('status') == 'sent' or (st.get('status') == 'skipped' and (not recovery)) or t < at:
                    continue
                t = cadence_now()
                if t > dl and (not (recoverable(g, step, st, at, dl, t) or catchup_open(g, step, st, led, t))):
                    row = {'key': g['key'], 'step': step, 'status': 'skipped', 'why': f'missed window (deadline {dl:%H:%M} ET)', 'at': t}
                    cadence__jl(_cadence_ledger_path(), row)
                    cadence__jl(_cadence_fires_path(), row)
                    continue
                tries = int(st.get('tries') or 0)
                if st.get('status') == 'error' and tries >= MAX_TRIES:
                    continue
                if t > dl and step in PRETIP_STEPS:
                    cu = self.ctx.setdefault(g['key'], {}).setdefault('catch_up', {'late': True, 'steps': []})
                    if step not in cu['steps']:
                        cu['steps'].append(step)
                r = self.fire(g, step) or {}
                _hb(stage='cadence_pass')   # 2026-11-13: beat between games so a long pass is not read as hung
                if r.get('retry'):
                    cadence__jl(_cadence_fires_path(), {'key': g['key'], 'step': step, 'status': 'waiting', 'why': r.get('why'), 'at': t})
                    continue
                ok = not r.get('error')
                row = {'key': g['key'], 'step': step, 'status': 'sent' if ok else 'error', 'tries': tries + 1, 'at': cadence_now(), 'packet': r.get('packet'), 'notify': r.get('notify'), 'error': r.get('error'), 'favorites': g.get('favorites_on'), 'resimmed': r.get('resimmed')}
                cadence__jl(_cadence_ledger_path(), row)
                cadence__jl(_cadence_fires_path(), row)
                fired += 1
                _relay_event(step, g['key'], row)
                if ok and step in ('packet', 'lineup') and r.get('packet'):
                    try:
                        add_packet(r['packet'], g)
                    except Exception as ex:
                        lb_warn(f"{g['key']} {step}: leg pool add_packet", ex)
        try:
            pass
            prune()
            fired += _slate_step(True, tn, led, t, self.games)
        except Exception as e:
            cadence__jl(_cadence_fires_path(), {'step': 'slate', 'status': 'error', 'error': f'{type(e).__name__}: {e}', 'at': t})
        try:
            fired += _close_snaps(self.games, t)
        except Exception as e:
            cadence__jl(_cadence_fires_path(), {'step': 'close_snap', 'status': 'error', 'error': f'{type(e).__name__}: {e}', 'at': t})
        return f'tick {t:%H:%M} ET: {fired} fired, {len(self.games)} games on the slate'

def _packet_dict(g):
    """Game package for close-snap matching. Fires path first, then a short comms scan."""
    pk = next((x.get('packet') for x in reversed(cadence__rows(_cadence_fires_path())) if x.get('key') == g.get('key') and x.get('packet')), None)
    cands = [pk] if pk else []
    if pk and (not os.path.exists(pk)):
        cands.append(str(ROOT / 'comms' / 'done' / 'packets' / Path(pk).name))
    try:
        cands += [str(x) for x in sorted((ROOT / 'comms').rglob('line_bookie - *.json'), key=os.path.getmtime, reverse=True)[:40]]
    except OSError:
        pass
    for p in cands:
        if not p:
            continue
        try:
            d = json.loads(Path(p).read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            continue
        if d.get('kind') == 'game_package' and d.get('game_key') == g.get('key'):
            return d
    return None

def _close_snaps(games, t):
    """One pre-tip yes_bid/ask stamp per open leg, from tip-6 to tip-1. Idempotent. Not a trade."""
    n = 0
    pass
    for g in games.values():
        tip = g.get('tip')
        if not tip or not tip - timedelta(minutes=6) <= t <= tip - timedelta(minutes=1):
            continue
        try:
            snapped = snapshot_game(g, _packet_dict(g))
        except Exception as e:
            cadence__jl(_cadence_fires_path(), {'key': g.get('key'), 'step': 'close_snap', 'status': 'error', 'error': f'{type(e).__name__}: {e}', 'at': cadence_now()})
            continue
        if snapped:
            cadence__jl(_cadence_fires_path(), {'key': g.get('key'), 'step': 'close_snap', 'status': 'sent', 'legs': snapped, 'at': cadence_now()})
            n += int(snapped or 0)
    return n

def _slate_step(LP, tn, led, t, games):
    """One slate packet per day at first tip - slate_packet_lead_minutes (ledger key slate:<date>)."""
    day = t.date().isoformat()
    key = f'slate:{day}'
    if (led.get((key, 'slate')) or {}).get('status') in ('sent', 'skipped'):
        return 0
    todays = [g for g in games.values() if eligible(g) and g.get('tip') and (g['tip'].date() == t.date())]
    if not todays:
        return 0
    first = min((g['tip'] for g in todays))
    lead = int(slate_tunables().get('slate_packet_lead_minutes') or 120)
    if t < first - timedelta(minutes=lead):
        return 0
    path = slate_packet(day, [g for g in todays if g['tip'] > t])
    row = {'key': key, 'step': 'slate', 'status': 'sent', 'tries': 1, 'at': cadence_now(), 'packet': path}
    cadence__jl(_cadence_ledger_path(), row)
    cadence__jl(_cadence_fires_path(), row)
    _relay_event('slate', key, row)
    return 1
import threading as _th
_ORDERS_LOCK = _th.Lock()

def _orders():
    """comms\\orders -> order_intake every tick. Flag off -> forced dry-run (validate only, $ zone checked). Never raises.
    2026-10-30 chair fix: also driven by its own 60 s thread (_orders_loop) so a 3-7 min sim tick no longer stalls
    the orders lane; _ORDERS_LOCK keeps the tick and the thread from running intake at the same time in this process."""
    if not _ORDERS_LOCK.acquire(blocking=False):
        return
    try:
        _orders_inner()
    finally:
        _ORDERS_LOCK.release()

def _orders_loop(stop):
    """Orders-only heartbeat between (and during) long ticks. Same gates as tick(). Never raises."""
    while not stop.wait(TICK_S):
        try:
            meeting_lane_check()
            if cadence__tun()['enabled'] and in_active_hours():
                _orders()
        except Exception as e:
            cadence__jl(_cadence_fires_path(), {'step': 'orders', 'status': 'error', 'error': f'orders_loop {type(e).__name__}: {e}', 'at': cadence_now()})

def _orders_inner():
    try:
        watch()
    except Exception as ex:
        lb_warn('orders: watch()', ex)
    try:
        d = ROOT / 'comms' / 'orders'
        if not d.exists() or not any(d.glob('*.json')):
            return
        pass
        live = bool(slate_tunables().get('agent_execution_enabled'))
        for rc in once(dry=not live) or []:
            rc = rc or {}
            cadence__jl(_cadence_fires_path(), {'step': 'orders', 'status': rc.get('status'), 'id': rc.get('id'), 'dry_run': rc.get('dry_run'), 'at': cadence_now()})
            try:
                order_alert(rc)
            except Exception as ex:
                lb_warn(f"orders: order_alert {rc.get('id')}", ex)
    except Exception as e:
        cadence__jl(_cadence_fires_path(), {'step': 'orders', 'status': 'error', 'error': f'{type(e).__name__}: {e}', 'at': cadence_now()})

def _relay_event(step, key, row):
    """comms\\relay\\event_<step>_<key>_<stamp>.json (atomic .tmp -> rename). Never breaks a tick.
    2026-10-30 owner: relay names are clean type names (no "line_bookie - " prefix); readers accept both."""
    try:
        d = ROOT / 'comms' / 'relay'
        d.mkdir(parents=True, exist_ok=True)
        safe = ''.join((c if c.isalnum() or c in '-_.' else '_' for c in str(key)))[:80]
        out = d / f'event_{step}_{safe}_{datetime.now():%Y%m%d_%H%M%S}.json'
        tmp = out.with_suffix('.tmp')
        ev = lb_envelope({'kind': 'cadence_event', 'bot': 'line_bookie', **row}, severity='high' if row.get('status') == 'error' else 'low', summary=f"{key} {step}: {row.get('status')}" + (f" ({str(row.get('error'))[:120]})" if row.get('error') else ''), dedupe_key=f'line_bookie:cadence_event:{key}:{step}')
        tmp.write_text(json.dumps(ev, default=str), encoding='utf-8')
        tmp.replace(out)
        if row.get('status') == 'error':
            lb_anomaly('cadence_step_error', 'warn', f'{key} {step} errored: {str(row.get("error"))[:160]}', expected=f'{step} sent', observed='error', context={'key': key, 'step': step, 'tries': row.get('tries')}, entity=f'{key}:{step}')
    except Exception as ex:
        # 2026-11-13: never breaks a tick, but no longer silent
        lb_warn(f'relay event {step} {key}', ex)

def cadence__rows(p):
    try:
        return [json.loads(x) for x in p.read_text(encoding='utf-8').splitlines() if x.strip()]
    except (OSError, ValueError):
        return []

_LOCK_DEFAULT, _STOP_DEFAULT = LOCK, STOP

def _cadence_lock_path():
    """logs\\cadence.lock (LB_CADENCE_LOCK overrides; tests always sink it, 2026-11-13). A patched LOCK wins."""
    if LOCK != _LOCK_DEFAULT:
        return Path(LOCK)
    return Path(os.environ.get('LB_CADENCE_LOCK') or LOCK)

def _cadence_stop_path():
    """logs\\cadence.stop (LB_CADENCE_STOP overrides; tests always sink it, 2026-11-13). A patched STOP wins."""
    if STOP != _STOP_DEFAULT:
        return Path(STOP)
    return Path(os.environ.get('LB_CADENCE_STOP') or STOP)

def _pid_is_lb(pid):
    """True when pid is alive AND is a python running Line Bookie (command line names line_bookie / bookie / cadence).
    A recycled pid from another program no longer blocks the scheduler. Unreadable command line -> assume it is ours
    (never risk two schedulers)."""
    try:
        import psutil
    except ImportError:
        return bool(pid)
    try:
        if not pid or not psutil.pid_exists(pid):
            return False
    except Exception:
        return True
    if pid == os.getpid():
        return True
    try:
        cmd = ' '.join(psutil.Process(pid).cmdline()).lower()
    except Exception:
        return True
    return 'python' in cmd and any(k in cmd for k in ('line_bookie', 'bookie.py', 'cadence'))

def _lock():
    """Exclusive create (O_EXCL) of cadence.lock with our pid. A lock left by a dead pid, or by a pid that is not
    Line Bookie's python, is cleared and retaken once. 2026-11-13 (was: exists + pid_exists, racy)."""
    lp = _cadence_lock_path()
    lp.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(lp), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode())
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                pid = int(lp.read_text(encoding='utf-8').strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if pid and _pid_is_lb(pid):  # our own pid counts: one scheduler per process
                return False
            try:
                lp.unlink()
                lb_warn(f'cadence.lock held by pid {pid} that is not a live Line Bookie python: cleared', None)
            except OSError as ex:
                lb_warn('cadence.lock: could not clear stale lock', ex)
                return False
    return False
_HB = ROOT / "logs" / "line_bookie_heartbeat.json"
_TICK = {'errors': 0, 'last_ok': None, 'last_error': None, 'last_error_msg': None}

_HB_DEFAULT = _HB

def _hb_path():
    """logs\\line_bookie_heartbeat.json (LB_HEARTBEAT overrides; tests sink it). A patched _HB wins."""
    if _HB != _HB_DEFAULT:
        return Path(_HB)
    return Path(os.environ.get('LB_HEARTBEAT') or _HB)

def _hb_atomic(d):
    """tmp + os.replace so a watchdog never reads a half-written heartbeat (2026-11-13)."""
    p = _hb_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d), encoding='utf-8')
    os.replace(tmp, p)

# --- weather lane driven by the loop (2026-11-26; any OS, replaces the Windows Task Scheduler entries) -------------
WX_JOBS = (('live', 'every', 15), ('paper', 'every', 15), ('saver', 'at', ((1, 30), (7, 30), (13, 30), (19, 30))), ('daily', 'at', ((9, 45),)))
WX_JOB_CAP_S = 20 * 60
_WX_PROCS = {}


def _wx_state_path():
    return ROOT / 'logs' / 'weather_lane_state.json'


def _wx_slot(job, kind, spec, now):
    """The current slot id for a job, or None when nothing is due."""
    if kind == 'every':
        return now.strftime('%Y%m%d') + f'-{(now.hour * 60 + now.minute) // spec}'
    due = [(h, m) for h, m in spec if (now.hour, now.minute) >= (h, m) and (now.hour * 60 + now.minute) - (h * 60 + m) < 120]
    return f"{now:%Y%m%d}-{due[-1][0]:02d}{due[-1][1]:02d}" if due else None


def _weather_lane_step(now=None):
    """Runs weather/micro/wx_updater.py live|paper|saver|daily on schedule as background processes, so the weather
    lane works on any OS with only the loop running. Off when lane_weather is false or LB_WEATHER_LANE=off.
    Never blocks the tick: a job still running is left alone, one past WX_JOB_CAP_S is stopped."""
    import subprocess
    try:
        env_v = (os.environ.get('LB_WEATHER_LANE') or '').strip().lower()
        if env_v in ('off', '0', 'false') or (os.environ.get('LB_TEST_SANDBOX') == '1' and env_v not in ('on', '1', 'true')):
            return 0
        if slate_tunables().get('lane_weather', True) is not True:
            return 0
        now = now or datetime.now()
        micro = ROOT / 'weather' / 'micro'
        if not (micro / 'wx_updater.py').exists():
            return 0
        try:
            st = json.loads(_wx_state_path().read_text(encoding='utf-8'))
        except (OSError, ValueError):
            st = {}
        started = 0
        for job, kind, spec in WX_JOBS:
            pr = _WX_PROCS.get(job)
            if pr is not None:
                if pr[0].poll() is None:
                    if time.time() - pr[1] > WX_JOB_CAP_S:
                        pr[0].kill()
                        lb_warn(f'weather lane {job}: over {WX_JOB_CAP_S // 60} min, stopped')
                    continue
                _WX_PROCS.pop(job, None)
            slot = _wx_slot(job, kind, spec, now)
            if not slot or st.get(job) == slot:
                continue
            (ROOT / 'logs').mkdir(parents=True, exist_ok=True)
            fh = open(ROOT / 'logs' / 'weather_lane.log', 'a', encoding='utf-8')
            fh.write(f'{now:%Y-%m-%d %H:%M:%S} start wx_updater.py {job}\n')
            fh.flush()
            p = subprocess.Popen([sys.executable, 'wx_updater.py', job], cwd=str(micro), stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            fh.close()
            _WX_PROCS[job] = (p, time.time())
            st[job] = slot
            started += 1
        if started:
            tmp = _wx_state_path().with_suffix('.tmp')
            tmp.write_text(json.dumps(st), encoding='utf-8')
            tmp.replace(_wx_state_path())
        return started
    except Exception as ex:
        lb_warn('weather lane step', ex)
        return 0


def _weather_lane_stop():
    for job, (p, _t) in list(_WX_PROCS.items()):
        try:
            if p.poll() is None:
                p.terminate()
        except Exception:
            pass
    _WX_PROCS.clear()


_HB_LOCK = _th.RLock()             # the background beat and the final 'stopped' write never interleave


def stale_data_warning(max_age_h=36):
    """First-boot check: the repo ships a snapshot of injuries/rosters. If it is older than max_age_h, say so
    plainly (the updaters refresh it in the background once the loop runs). Returns the warning text or None."""
    try:
        d = json.loads((ROOT / 'basketball' / 'data' / 'injury_live.json').read_text(encoding='utf-8'))
        at = datetime.fromisoformat(str(d.get('fetched_at')).replace('Z', '+00:00'))
        age_h = (datetime.now(at.tzinfo) - at).total_seconds() / 3600
    except (OSError, ValueError, TypeError, AttributeError):
        return 'DATA WARNING: could not read when the bundled NBA injury data was fetched; treat the first sims as stale until the updaters run'
    if age_h <= max_age_h:
        return None
    return (f'DATA WARNING: the bundled injury/roster data is {age_h / 24:.0f} days old (fetched {at:%Y-%m-%d}). '
            'The loop refreshes it in the background; until then sims and packets use stale injuries. '
            'Do not bet off a packet until the refresh has run (see logs/warmup_refresh.jsonl).')


def _hb(stop=False, reason=None, stage='cadence_run', guard=None):
    """watchdog liveness (logs\\line_bookie_heartbeat.json); the bookie menu beats the same file.
    2026-11-13: atomic, written AFTER each tick with the tick-error streak; a stop writes scheduler=stopped plus an
    explicit warning (also in bookie.log)."""
    try:
        d = {'ts': datetime.now().isoformat(timespec='seconds'), 'bot': 'line_bookie', 'stage': stage, 'pid': os.getpid(), 'window': 'Line Bookie', 'cadence': 'off' if stop else 'on', 'scheduler': 'stopped' if stop else 'running', 'tick_error_streak': _TICK['errors'], 'last_tick_ok': _TICK['last_ok'], 'last_tick_error': _TICK['last_error'], 'last_tick_error_msg': _TICK['last_error_msg']}
        mw = getattr(sys.modules.get('jgame'), 'MODEL_WARNINGS', None)
        if mw:
            d['model_settings_warning'] = {k: v.get('error') for k, v in mw.items()}   # sim on built-in defaults
        ms = meeting_state()
        if ms.get('paused'):
            d['meeting_paused'] = True
        if ms.get('focus'):
            d['meeting_focus'] = ms.get('focus')
        if stop:
            d['stop_reason'] = reason or 'user_stopped'
            d['warning'] = f"SCHEDULER STOPPED ({d['stop_reason']}): no sims, packets or order intake until Line Bookie is started again"
        elif _DATA_WARNING.get('text'):
            d['data_warning'] = _DATA_WARNING['text']
        with _HB_LOCK:
            if guard is not None and (guard.is_set() or _SIGNAL_STOP.get('reason')):
                return                       # a late background beat never flips 'stopped' back to 'running'
            _hb_atomic(d)
    except Exception as ex:
        lb_warn('heartbeat write', ex)


_DATA_WARNING = {}

def _scheduler_stopped_warning(reason):
    """One explicit line in bookie.log when the cadence loop stops, whatever the cause."""
    try:
        bookie_log(f'WARNING SCHEDULER STOPPED ({reason}): no sims, packets or order intake until Line Bookie is started again')
    except Exception as ex:
        lb_warn('scheduler-stopped warning', ex)

def lock_owner():
    """pid holding logs\\cadence.lock if it is a live Line Bookie python, else None."""
    try:
        pid = int(_cadence_lock_path().read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return None
    return pid if _pid_is_lb(pid) else None

_MENU_IDLE = _th.Event()
_MENU_RELOADING = _th.Event()
_MENU_GATE = _th.Lock()
_EXIT = os._exit

def _menu_reload_gate(W):
    """Menu live-reload safe point (2026-11-12). Called by the cadence thread BETWEEN ticks only. Reload only
    while the main menu sits idle on its top-level prompt (no screen, manual sim or order action running). Taking the
    gate under _MENU_GATE means the menu cannot start a new action once a reload is claimed."""
    if W is None or not _MENU_IDLE.is_set() or not W.check():
        return False
    with _MENU_GATE:
        if not _MENU_IDLE.is_set():
            return False
        _MENU_RELOADING.set()
    return True

def _menu_reexec():
    """After _serve stopped the loop (updaters stopped, cadence.lock released): wait out any order intake in flight,
    then exit RELOAD_EXIT so the supervisor starts the new code in this same window."""
    _ORDERS_LOCK.acquire()
    try:
        bookie_log('code changed: restarting the menu on the new code (safe point)')
    except Exception:
        pass
    autoreload_log('menu reload: scheduler stopped at a safe point, exiting for the supervisor')
    lb_reload_marker()
    console_restore()
    try:
        print('\n[supervisor] code changed - restarting Line Bookie on the new code in this window', flush=True)
        sys.stdout.flush()
    except Exception:
        pass
    _EXIT(RELOAD_EXIT)

def _menu_wait_if_reloading():
    """Main menu: called after a keypress, before dispatch. Blocks forever if a reload is underway (exit is coming)."""
    with _MENU_GATE:
        _MENU_IDLE.clear()
        busy = _MENU_RELOADING.is_set()
    while busy:
        time.sleep(1)

def start_thread(log=print, menu=False):
    """2026-10-26 one-process mode: the bookie menu / headless starts the scheduler + updaters + order processor
    as a background thread. Returns (thread, stop_event) or None if another scheduler holds the lock."""
    import threading
    if not _lock():
        log(f'scheduler already running in pid {lock_owner()} (logs\\cadence.lock): not starting a second one')
        return None
    lb_on_boot('menu')
    stop = threading.Event()
    t = threading.Thread(target=_serve, args=(stop,), kwargs={'watch': menu and os.environ.get('LB_SUPERVISED') == '1', 'menu': menu}, name='line_bookie_cadence', daemon=True)
    t.start()
    return (t, stop)

def _serve(stop, echo=False, watch=False, menu=False):
    r = Runner()
    r.stop_event = stop
    try:
        _th.Thread(target=_orders_loop, args=(stop,), name='line_bookie_orders', daemon=True).start()
    except Exception as e:
        cadence__jl(_cadence_fires_path(), {'status': 'orders_thread_error', 'error': f'{type(e).__name__}: {e}', 'at': cadence_now()})
    W = None
    if watch:
        try:
            pass
            W = Watcher()
        except Exception as e:
            cadence__jl(_cadence_fires_path(), {'status': 'autoreload_error', 'error': f'{type(e).__name__}: {e}', 'at': cadence_now()})
    try:
        pass
        import updater as UP
        r.bg = UP.Background().start()
    except Exception as e:
        cadence__jl(_cadence_fires_path(), {'status': 'updater_start_error', 'error': f'{type(e).__name__}: {e}', 'at': cadence_now()})
    stop_reason = 'user_stopped'
    _SIGNAL_STOP.clear()
    _REFRESH_HALT.clear()
    if not _ATEXIT_DATA_STOP:
        import atexit
        atexit.register(_stop_data_children, 3.0)
        _ATEXIT_DATA_STOP.append(True)
    _hb(stage='cadence_start')
    _beat_stop = _th.Event()
    _state = {'stage': 'cadence_start'}

    def _beat():                      # 2026-11-26: the heartbeat keeps ticking while a long tick runs
        while not _beat_stop.wait(30):
            _hb(stage=_state['stage'], guard=_beat_stop)
    _beat_th = _th.Thread(target=_beat, name='line_bookie_heartbeat', daemon=True)
    _beat_th.start()
    try:
        while not stop.is_set():
            sp = _cadence_stop_path()
            if sp.exists():
                try:
                    who = sp.read_text(encoding='utf-8').strip()
                except OSError:
                    who = '?'
                try:
                    sp.unlink()
                except OSError as ex:
                    lb_warn('cadence.stop unlink', ex)
                stop_reason = 'user_stopped'
                bookie_log(f'cadence.stop file seen (written for pid {who}): stopping the scheduler')
                stop.set()
                break
            try:
                _state['stage'] = 'cadence_tick'
                m = r.tick()
                _state['stage'] = 'cadence_idle'
                _TICK.update(errors=0, last_ok=datetime.now().isoformat(timespec='seconds'))
                if echo:
                    print(m, flush=True)
            except Exception as e:
                _TICK.update(errors=_TICK['errors'] + 1, last_error=datetime.now().isoformat(timespec='seconds'), last_error_msg=f'{type(e).__name__}: {str(e)[:200]}')
                cadence__jl(_cadence_fires_path(), {'status': 'tick_error', 'error': f'{type(e).__name__}: {e}', 'at': cadence_now(), 'streak': _TICK['errors']})
                if _TICK['errors'] in (3, 10, 30):
                    lb_anomaly('tick_error_streak', 'critical' if _TICK['errors'] >= 10 else 'warn', f"Line Bookie cadence tick failed {_TICK['errors']} times in a row: {_TICK['last_error_msg']}", expected='tick ok', observed=f"{_TICK['errors']} consecutive tick errors", context={'last_error': _TICK['last_error_msg']}, entity='cadence_tick')
            _hb()
            if (_menu_reload_gate(W) if menu else W is not None and W.check()):
                globals()['_RELOAD'] = True
                stop_reason = 'reload'
                stop.set()
                break
            _t_end = time.time() + TICK_S  # 2026-11-13: poll cadence.stop every second so --stop lands before a taskkill
            while not stop.is_set() and time.time() < _t_end and not _cadence_stop_path().exists():
                stop.wait(min(1.0, max(0.0, _t_end - time.time())))
    finally:
        _beat_stop.set()
        _REFRESH_HALT.set()
        if _SIGNAL_STOP.get('reason'):
            stop_reason = _SIGNAL_STOP['reason']
        try:
            if getattr(r, 'bg', None) and hasattr(r.bg, 'stop'):
                r.bg.stop()
        except Exception as ex:
            lb_warn('updater stop', ex)
        _weather_lane_stop()
        _stop_data_children()
        _hb(stop=True, reason=stop_reason)
        if stop_reason != 'reload' and not _SIGNAL_STOP.get('reason'):   # a signal stop already logged it
            _scheduler_stopped_warning(stop_reason)
        try:
            lp = _cadence_lock_path()
            if lp.read_text(encoding='utf-8').strip() == str(os.getpid()):
                lp.unlink()
        except OSError as ex:
            lb_warn('cadence.lock release', ex)
    if menu and globals().get('_RELOAD'):
        _menu_reexec()

def _legacy_run():
    if not _lock():
        print('cadence already running (logs\\cadence.lock)')
        return 1
    r = Runner()
    try:
        pass
        import updater as UP
        r.bg = UP.Background().start()
    except Exception as e:
        cadence__jl(_cadence_fires_path(), {'status': 'updater_start_error', 'error': f'{type(e).__name__}: {e}', 'at': cadence_now()})
    try:
        while True:
            try:
                print(r.tick(), flush=True)
                _TICK.update(errors=0, last_ok=datetime.now().isoformat(timespec='seconds'))
            except Exception as e:
                _TICK.update(errors=_TICK['errors'] + 1, last_error=datetime.now().isoformat(timespec='seconds'), last_error_msg=f'{type(e).__name__}: {str(e)[:200]}')
                cadence__jl(_cadence_fires_path(), {'status': 'tick_error', 'error': f'{type(e).__name__}: {e}', 'at': cadence_now(), 'streak': _TICK['errors']})
            _hb()
            time.sleep(TICK_S)
    finally:
        _hb(stop=True)
        _scheduler_stopped_warning('legacy loop exited')
        try:
            _cadence_lock_path().unlink()
        except OSError as ex:
            lb_warn('cadence.lock release (legacy)', ex)

def cadence_run():
    """Standalone (compat) and headless: same loop as the bookie thread, in the foreground."""
    import threading
    if not _lock():
        print(f'cadence already running in pid {lock_owner()} (logs\\cadence.lock)')
        return 1
    lb_on_boot('headless')
    stop = threading.Event()
    sup = os.environ.get('LB_SUPERVISED') == '1'
    global _RELOAD
    _RELOAD = False
    w = stale_data_warning()
    if w:
        _DATA_WARNING['text'] = w
        print(w, flush=True)
        bookie_log(w)
    _install_stop_signals(stop)
    try:
        _serve(stop, echo=True, watch=sup)
    except KeyboardInterrupt:
        stop.set()
    except SystemExit:
        stop.set()
        if _SIGNAL_STOP.get('reason'):
            return 0
        raise
    if sup and _RELOAD:
        lb_reload_marker()
        return 75
    return 0
_RELOAD = False
_SIGNAL_STOP = {}


def _install_stop_signals(stop):
    """SIGTERM / SIGBREAK (and Ctrl+C) stop the loop cleanly: the heartbeat says scheduler=stopped right away."""
    import signal

    def _h(signum, frame):
        _SIGNAL_STOP['reason'] = f'signal_{signal.Signals(signum).name}'
        stop.set()
        _hb(stop=True, reason=_SIGNAL_STOP['reason'])
        _scheduler_stopped_warning(_SIGNAL_STOP['reason'])
        _REFRESH_HALT.set()                         # nothing new starts, and the running data jobs end now
        try:
            _UP = sys.modules.get('updater')
            if _UP is not None and hasattr(_UP, 'HALT'):
                _UP.HALT.set()
        except Exception:
            pass
        _weather_lane_stop()
        _stop_data_children(grace=2.0)
        raise SystemExit(0)
    for name in ('SIGTERM', 'SIGBREAK', 'SIGHUP'):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _h)
            except (ValueError, OSError):
                pass                                # not the main thread / not supported here


def cadence_cli():
    ap = argparse.ArgumentParser()
    ap.add_argument('job', choices=['plan', 'once', 'run'])
    a = ap.parse_args()
    if a.job == 'plan':
        for x in plan():
            print(f'{x['at']:%H:%M} ET  {x['step']:<7} {x['state']:<8} {x['label']}  fav={','.join(x['favorites'])}')
    elif a.job == 'once':
        print(Runner().tick())
    else:
        sys.exit(cadence_run())

# =============================================================================
# SECTION router  (from line_bookie.py)
# =============================================================================
"""
line_bookie.py - Line Bookie, the major bot. Routes to the sector sub bots. Places no orders.

  basketball\\basketball.py   player data -> Monte Carlo sims -> coached game (Grok home / Gork away)
                             -> The agent packet (not sent yet) -> The agent bets on Kalshi (later)
  soccer\\soccer.py           same pipeline: sims -> coached match (Grok / Gork) -> cards -> The agent / owner / X
  weather\\weather.py         same idea, no coaches (placeholder)

Each sector is self-contained: <sector>\\{<sector>.py, micro\\, data\\, packets\\, cache\\, logs\\, diag\\}.
Shared at the root: paths.py, kalshi_client\\, assets\\, logs\\ (this router's log). .env stays in bots\\.

    python line_bookie.py                        interactive menu: Sectors -> Basketball, Soccer (others coming soon)
    python line_bookie.py --status
    python line_bookie.py <sector> [args...]     e.g.  python line_bookie.py basketball sim knicks celtics
                                                       python line_bookie.py basketball coach NY BOS --provider heuristic
                                                       python line_bookie.py basketball update --status
"""
import subprocess
import sys
from datetime import datetime
router_COACHED = {'basketball': True, 'soccer': True, 'weather': False}
router_LOG_FILE = P.log('line_bookie.log')

def router_log(msg: str) -> None:
    P.logs.mkdir(parents=True, exist_ok=True)
    line = f'[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [line_bookie] {msg}'
    print(line, flush=True)
    with router_LOG_FILE.open('a', encoding='utf-8') as fh:
        fh.write(line + '\n')

def router_status() -> int:
    for name, s in P.sectors.items():
        n_micro = len(list(s.micro.glob('*.py'))) if s.micro.is_dir() else 0
        state = 'ready' if s.entry.is_file() and n_micro else 'placeholder' if s.entry.is_file() else 'missing'
        coach = 'coached' if router_COACHED[name] else 'no coach'
        print(f'  {name:<11} {state:<12} {n_micro:>2} micro  {coach:<9} {s.dir}')
    print(f'  data: {P.count_teams()} NBA teams, {P.count_clubs()} soccer clubs')
    return 0

def router_run_sector(name: str, args: list) -> int:
    s = P.sectors[name]
    if not s.entry.is_file():
        print(f'  {name}: no entry at {s.entry}')
        return 2
    router_log(f'route -> {name} {' '.join(args)}'.rstrip())
    return subprocess.call([sys.executable, str(s.entry), *args], cwd=str(s.dir))

def router_route(lane: str, packet: dict) -> None:
    """Unused stub. Live delivery is slate_build/send_to_agent -> owned P.inbox (comms/inbox).
    Do not wire this anywhere else. Kept as an explicit failure so accidental callers
    cannot silently reroute packets onto the shared bus."""
    raise NotImplementedError('router_route is unused; live delivery is slate_build/send_to_agent -> P.inbox')

def router_soccer_sector(M) -> None:
    """Soccer runs in-process too (soccer\\micro\\sc_menu.py, its own updater thread). The soccer micro
    folder is APPENDED to sys.path so basketball module names keep priority; any soccer error is
    caught here and never reaches the basketball route."""
    try:
        mp = str(P.sectors['soccer'].micro)
        if mp not in sys.path:
            sys.path.append(mp)
        import sc_menu
        sc_menu.soccer_menu()
    except Exception as e:
        M.out(f'  soccer error: {type(e).__name__}: {e}')
        router_log(f'soccer menu error {type(e).__name__}: {e}')

def router_menu() -> int:
    """Sectors menu (rich). Basketball runs in-process so its background
    updater lives exactly as long as this window."""
    sys.path.insert(0, str(P.sectors['basketball'].micro))
    import bb_menu as M
    router_log('menu opened')
    while True:
        if M.RICH:
            from rich.panel import Panel
            from rich.text import Text
            from rich import box
            t = Text(justify='center')
            t.append('LINE BOOKIE\n', style=f'bold {M.GREEN}')
            t.append('sector sims -> coaches -> The agent.  Places no orders.', style=f'italic {M.PURPLE}')
            M.con.print(Panel(t, border_style=M.PURPLE, box=box.HEAVY))
        else:
            print('\n== LINE BOOKIE ==')
        M.menu_panel('Sectors', [('1', 'Basketball'), ('2', 'Soccer'), ('3', 'Weather     (coming soon)'), ('q', 'Quit')])
        try:
            c = M.ask('choice', '', ['1', '2', '3', '4', ''])
        except M.Back:
            router_log('menu closed')
            return 0
        if c == '1':
            try:
                M.basketball_menu()
            except M.Back:
                pass
        elif c == '2':
            router_soccer_sector(M)
        elif c in ('3', '4'):
            M.out('  coming soon')

def router_cli():
    a = sys.argv[1:]
    if not a or a[0] == 'menu':
        sys.exit(router_menu())
    if a[0] in ('-h', '--help'):
        print(__doc__)
        sys.exit(0)
    if a[0] == '--status':
        sys.exit(router_status())
    if a[0] in P.sectors:
        sys.exit(router_run_sector(a[0], a[1:]))
    print(f'  unknown sector {a[0]!r}; choose from {', '.join(P.sectors)}')
    sys.exit(2)

# =============================================================================
# SECTION bookie  (from bookie.py)
# =============================================================================
"""bookie.py - Line Bookie, one entry point (rich console).

    python bookie.py            menu (first launch opens the favorite-teams picker)
    python bookie.py --smoke    headless render of every screen (read-only, orders locked)
    Start Line Bookie.bat       same as python bookie.py

Menu: 1 Lanes  2 Favorite teams  3 Kalshi  4 Packets  5 Settings  6 Logs  7 Combos  8 Agent desk  Q Quit.
Agent orders (no keypress) come in through order intake (python line_bookie.py order-intake). Agent execution
ON per config: they run while agent_execution_enabled is true (the kill switch; live config and code default true).
Single-key input (msvcrt on Windows). Q / Esc / B = Back everywhere.
MENU orders: Kalshi -> Place order still shows a confirm screen (ticker / side / price / qty) and needs Y.
"""
import json
import os
import sys
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(ROOT))
from kalshi_client import auth, account, markets, orders, client
try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
except ImportError:
    print('Line Bookie needs `rich`:  pip install rich')
    sys.exit(1)
GREEN, PURPLE, GOLD = ('#39FF14', '#8A2BE2', '#FFD700')
try:
    # 2026-11-13 (owner: menus broke on a narrowed window): one window-fitting console shared with the sector menus;
    # width follows the window (cap 120) and the active screen redraws after a resize. See shared\\lb_console.py.
    if str(ROOT / 'shared') not in sys.path:
        sys.path.append(str(ROOT / 'shared'))
    import lb_console as LBC
    con = LBC.console()
except Exception:
    LBC = None
    con = Console(highlight=False)
CONFIG = ROOT / 'config'
FAV_FILE = CONFIG / 'favorites.json'
TUN_FILE = CONFIG / 'bookie_tunables.json'
TUN_HIST = ROOT / 'logs' / 'bookie_tunables_history.jsonl'
bookie_LOG_FILE = Path(os.environ['LB_BOOKIE_LOG']) if os.environ.get('LB_BOOKIE_LOG') else ROOT / 'logs' / 'bookie.log'
SMOKE = '--smoke' in sys.argv
_smoke_keys = []
ENV_ROWS = [('KALSHI_API_KEY_ID', 'Kalshi key id'), ('KALSHI_PRIVATE_KEY_PATH', 'Kalshi private key path'), ('XAI_API_KEY', 'Grok (xAI) key'), ('OLLAMA_BASE_URL', 'Ollama URL')]
SECRET_HINTS = ('KEY', 'TOKEN', 'SECRET', 'PATH')
TUNABLE_DEFAULTS = {'agent_execution_enabled': {'value': True, 'type': 'bool', 'note': 'Public build: agent tickets are ALWAYS parked until the owner says yes (python line_bookie.py confirm <id> --yes). This switch is a kill switch on top: true (default) lets an approved ticket be sent; false refuses even approved agent tickets.'}, 'pending_expiry_min': {'value': 60, 'min': 0, 'max': 1440, 'type': 'int', 'note': 'a parked ticket expires after this many minutes without a yes/no (0 = never)'}, 'default_count': {'value': 1, 'min': 1, 'max': 100000, 'type': 'int', 'note': 'weather BET packets: contracts'}, 'max_qty_per_order': {'value': None, 'min': 1, 'max': 100000, 'type': 'int', 'note': 'blank = no cap (fat-finger guard only)'}, 'min_edge_c': {'value': None, 'min': 0, 'max': 50, 'type': 'int', 'note': 'weather/unknown packets: min edge (c). Real sports tickers (NBA/soccer, dated) are ranked and sized by edge, never rejected for it, but need p_model; weather and other tickers must clear risk_limits min_edge'}, 'price_lo_c': {'value': None, 'min': 1, 'max': 99, 'type': 'int', 'note': 'packets: ignore prices below'}, 'price_hi_c': {'value': None, 'min': 1, 'max': 99, 'type': 'int', 'note': 'packets: ignore prices above'}, 'packet_lead_min': {'value': 60, 'min': 0, 'max': 1440, 'type': 'int', 'note': 'cadence: packet lands this many minutes before start'}, 'cadence_enabled': {'value': True, 'type': 'bool', 'note': 'per-game scheduler fires and the weather lane jobs (on by default; it only builds packets and parks agent tickets for your yes/no); off = it idles'}, 'cadence_warmup_min': {'value': 180, 'min': 30, 'max': 1440, 'type': 'int', 'note': 'cadence: injury/lineup warm-up this many min before start'}, 'cadence_recheck_min': {'value': 90, 'min': 15, 'max': 600, 'type': 'int', 'note': 'cadence: injury recheck + sims this many min before start'}, 'coach_provider': {'value': 'auto', 'choices': ['auto', 'grok', 'ollama', 'off'], 'type': 'choice', 'note': 'auto (default) = live coach when an xAI/Grok key or OLLAMA_BASE_URL is configured, offline heuristic coach otherwise. grok = Grok primary, Ollama fallback'}, 'slate_packet_lead_minutes': {'value': 120, 'min': 0, 'max': 600, 'type': 'int', 'note': 'slate packet lead before first game'}, 'leg_pool_min_edge_c': {'value': 8, 'min': 0, 'max': 50, 'type': 'int', 'note': 'legacy non-sports pool min edge; sports ranked without threshold'}, 'leg_pool_per_game': {'value': 12, 'min': 1, 'max': 50, 'type': 'int', 'note': 'leg pool max legs per game'}, 'max_tickets_per_idea': {'value': 3, 'min': 1, 'max': 10, 'type': 'int', 'note': 'max tickets sharing a leg per day'}, 'coach_mode_enabled': {'value': True, 'type': 'bool', 'note': 'coached game on/off (on by default). coach_provider auto = live Grok vs Gork when XAI_API_KEY (or OLLAMA_BASE_URL) is set, offline heuristic coach otherwise. off = packets show the sim only'}, 'married_coaches': {'value': True, 'type': 'bool', 'note': 'sports only (weather is coachless)'}, 'memory_games_kept': {'value': 20, 'min': 5, 'max': 200, 'type': 'int', 'note': 'married coach ledger window'}, 'lane_nba': {'value': True, 'type': 'bool', 'note': 'lane on/off'}, 'lane_soccer': {'value': True, 'type': 'bool', 'note': 'lane on/off'}, 'lane_weather': {'value': True, 'type': 'bool', 'note': 'weather lane on/off (no coaches). Ships ON as a labeled example lane, run by the loop (wx_updater live/paper/saver/daily): packets are tagged EXAMPLE LANE; every ticket still waits for your yes/no'}, 'lottery_lane': {'value': 'off', 'choices': ['off', 'bot_tiny', 'separate'], 'type': 'choice', 'note': 'Lottery lane. off (public default) = no lottery tickets. bot_tiny = tiny Kalshi lottery combos (10-15 legs), each still needs your confirmation. separate = lottery uses its own accounting lane.'}}

class Back(Exception):
    pass

def bookie_log(msg):
    bookie_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with bookie_LOG_FILE.open('a', encoding='utf-8') as fh:
        fh.write(f'[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n')

def bookie_key(prompt='', choices=None):
    """Single keypress (lower-case). q / esc / b raise Back."""
    while True:
        if SMOKE:
            k = _smoke_keys.pop(0) if _smoke_keys else 'q'
        elif os.name == 'nt':
            import msvcrt
            ptxt = Text.assemble((str(prompt), f'bold {GREEN}'), ' > ')
            if hasattr(con, 'prompting'):
                # redraws this screen + prompt if the window is resized while waiting for the key
                with con.prompting(ptxt, show=True):
                    k = msvcrt.getwch()
                    con.print(k if k.isprintable() else '')
            else:
                con.print(ptxt, end='')
                k = msvcrt.getwch()
                con.print(k if k.isprintable() else '')
        else:
            k = (input(f'{prompt} > ') or ' ')[0]
        if k == '\x03':
            raise KeyboardInterrupt()
        k = k.lower()
        if k in ('q', 'b', '\x1b'):
            raise Back()
        if not choices or k in choices:
            return k

def bookie_line(prompt, default=''):
    """Typed input (for numbers / tickers). Empty + no default or 'q' -> Back."""
    if SMOKE:
        v = _smoke_keys.pop(0) if _smoke_keys else 'q'
    else:
        console_restore()
        try:
            # Text, not markup: a default like [s] was read as strikethrough (2026-11-13)
            v = con.input(Text.assemble((str(prompt), f'bold {GREEN}'), f' [{default}]' if default else '', (' (q = back)', 'dim'), ' > '))
        except EOFError:
            raise Back()
    v = (v or '').strip()
    if v.lower() in ('q', 'b', 'esc'):
        raise Back()
    return v or default

def bookie_menu(title, items, sub='Q / Esc / B = Back'):
    t = Table.grid(padding=(0, 2))
    for k, v in items:
        t.add_row(Text(k.upper(), style=f'bold {GREEN}'), v if isinstance(v, Text) else Text(str(v)))
    con.print(Panel(t, title=f'[bold {GREEN}]{title}[/]', subtitle=Text(sub, style='dim'), border_style=GREEN, box=box.ROUNDED))

LOGO_PNG = ROOT / 'assets' / 'line_bookie_logo.png'
_LOGO_CACHE = {}
_LOGO_SHOWN = False

def logo_art(width=0):
    """assets\\line_bookie_logo.png as half-block console art . None when the
    console cannot show 24-bit colour/UTF-8 or the PNG/Pillow is missing, so the text header still prints."""
    if con.color_system in (None, 'standard', 'windows') or 'utf' not in (con.encoding or '').lower():
        return None
    if not width:
        width = 40 if con.size.width >= 90 and con.size.height >= 40 else 28
    if width in _LOGO_CACHE:
        return _LOGO_CACHE[width]
    try:
        from PIL import Image
        im = Image.open(LOGO_PNG).convert('RGB')
        h = max(2, int(im.height * width / im.width / 2) * 2)
        im = im.resize((width, h), Image.LANCZOS)
        t = Text()
        for y in range(0, h, 2):
            for x in range(width):
                a, b = (im.getpixel((x, y)), im.getpixel((x, y + 1)))
                t.append('\u2580', style=f'rgb({a[0]},{a[1]},{a[2]}) on rgb({b[0]},{b[1]},{b[2]})')
            if y + 2 < h:
                t.append('\n')
    except Exception:
        return None
    _LOGO_CACHE[width] = t
    return t

class LogoFit:
    """Logo art sized to the space it is drawn in: 40 columns on a big window, 28 on a smaller one, narrower
    still on a very narrow window, nothing under 10 columns. Never wider than the box it sits in."""

    def __rich_console__(self, console, options):
        mw = options.max_width            # already the measured size when drawn inside Align
        w = 40 if mw >= 40 and console.size.height >= 40 else min(28, mw)
        art = logo_art(w) if w >= 10 else None
        if art is not None:
            yield art

    def __rich_measure__(self, console, options):
        from rich.measure import Measurement
        room = max(0, options.max_width - 2)
        w = 40 if room >= 44 and console.size.height >= 40 else min(28, room)
        w = w if w >= 10 else 0
        return Measurement(w, w)

def splash(show_logo=None):
    """Header box. 2026-11-13 (owner: 'where is the logo?'): the first header of every process start, so every boot
    and every hot reload, carries the Line Bookie logo above the title; later redraws are the small box only."""
    global _LOGO_SHOWN
    from rich.align import Align
    from rich.console import Group
    t = Text(justify='center')
    t.append('LINE BOOKIE\n', style=f'bold {GREEN}')
    t.append('NBA - Soccer - Weather  ->  coaches  ->  packets  ->  Kalshi (you confirm every order)', style=f'italic {PURPLE}')
    if show_logo is None:
        show_logo = not _LOGO_SHOWN
    art = logo_art() if show_logo else None
    if show_logo:
        _LOGO_SHOWN = True
    # 2026-11-13: the logo is sized when it is drawn (fits the window, and re-fits on a resize redraw)
    body = Group(Align.center(LogoFit()), Align.center(t)) if art is not None else t
    con.print(Panel(body, border_style=PURPLE, box=box.HEAVY))

def jload(p, default):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default

def jsave(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        arc = ROOT / '_archive' / 'config_backups'
        arc.mkdir(parents=True, exist_ok=True)
        (arc / f'{p.stem}_{datetime.now():%Y%m%d_%H%M%S}{p.suffix}').write_bytes(p.read_bytes())
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj, indent=1), encoding='utf-8')
    os.replace(tmp, p)

def nba_teams():
    d = P.bb_data / 'teams'
    return sorted((x.name for x in d.iterdir() if x.is_dir() and (not x.name.startswith('_')))) if d.is_dir() else []

def soccer_leagues():
    d = P.soccer.data if hasattr(P.soccer, 'data') else ROOT / 'soccer' / 'data'
    return {x.name: sorted((c.name for c in x.iterdir() if c.is_dir() and (not c.name.startswith('_')))) for x in sorted(d.iterdir()) if x.is_dir() and (not x.name.startswith('_'))} if d.is_dir() else {}

def bookie_favorites():
    return jload(FAV_FILE, None)

def pick_numbers(title, names, chosen):
    """Show a numbered grid; typed '1,4,7' toggles; Enter on empty = done."""
    while True:
        t = Table.grid(padding=(0, 2))
        cols = 3
        cells = [Text(f'{('*' if n in chosen else ' ')} {i + 1:>2} {n}', style=f'bold {GOLD}' if n in chosen else 'white') for i, n in enumerate(names)]
        for i in range(0, len(cells), cols):
            t.add_row(*cells[i:i + cols])
        con.print(Panel(t, title=f'[bold {GREEN}]{title}[/]', subtitle=Text('type numbers to toggle (e.g. 3,12)  -  Enter = done  -  q = back', style='dim'), border_style=GREEN, box=box.ROUNDED))
        v = bookie_line('toggle', 'done')
        if v == 'done':
            return chosen
        for part in v.replace(' ', '').split(','):
            if part.isdigit() and 1 <= int(part) <= len(names):
                n = names[int(part) - 1]
                chosen.discard(n) if n in chosen else chosen.add(n)

def favorites_picker(first=False):
    fav = bookie_favorites() or {'nba': [], 'soccer': [], 'updated': None}
    while True:
        bookie_menu('Favorite Teams' + ('  (first launch)' if first else ''), [('1', f'NBA          ({len(fav['nba'])}): {', '.join(fav['nba']) or '-'}'), ('2', f'Soccer       ({len(fav['soccer'])}): {', '.join(fav['soccer'][:6]) or '-'}{(' ...' if len(fav['soccer']) > 6 else '')}'), ('3', f'On / off     ({sum((1 for t in fav['nba'] + fav['soccer'] if fav.get('enabled', {}).get(t, True)))} on, {sum((1 for t in fav['nba'] + fav['soccer'] if not fav.get('enabled', {}).get(t, True)))} off): scheduler fires only for ON teams'), ('s', 'Save'), ('q', 'Back (no save)')], sub='only favorites get packets and coached games; weather has no teams')
        try:
            c = bookie_key('choice', ['1', '2', '3', 's'])
        except Back:
            return
        try:
            if c == '1':
                fav['nba'] = sorted(pick_numbers('NBA teams', nba_teams(), set(fav['nba'])))
            elif c == '2':
                lg = soccer_leagues()
                names = list(lg)
                bookie_menu('Soccer league', [(str(i + 1) if i < 9 else chr(ord('a') + i - 9), f'{n} ({len(lg[n])} clubs)') for i, n in enumerate(names)])
                k = bookie_key('league', [str(i + 1) if i < 9 else chr(ord('a') + i - 9) for i in range(len(names))])
                L = names[int(k) - 1] if k.isdigit() else names[9 + ord(k) - ord('a')]
                have = {f.split('/', 1)[1] for f in fav['soccer'] if f.startswith(L + '/')}
                got = pick_numbers(f'Soccer - {L}', lg[L], have)
                fav['soccer'] = sorted([f for f in fav['soccer'] if not f.startswith(L + '/')] + [f'{L}/{c}' for c in got])
            elif c == '3':
                ids = fav['nba'] + fav['soccer']
                en = fav.setdefault('enabled', {})
                on = {t for t in ids if en.get(t, True)}
                on = pick_numbers('Teams ON (* = on, scheduler fires)', ids, on)
                fav['enabled'] = {t: t in on for t in ids}
            elif c == 's':
                fav['updated'] = datetime.now().isoformat(timespec='seconds')
                jsave(FAV_FILE, fav)
                bookie_log(f'favorites saved nba={len(fav['nba'])} soccer={len(fav['soccer'])}')
                con.print(f'[{GREEN}]saved -> {FAV_FILE}[/]')
                return
        except Back:
            continue
_HB_FILE = ROOT / "logs" / "line_bookie_heartbeat.json"

def _hb_write(stage='menu', stop=False):
    """Menu-only heartbeat (scheduler running in another pid). Atomic since 2026-11-13."""
    try:
        d = {'ts': datetime.now().isoformat(timespec='seconds'), 'bot': 'line_bookie', 'stage': stage, 'pid': os.getpid(), 'window': 'Line Bookie', 'cadence': 'off', 'scheduler': 'elsewhere' if lock_owner() else 'stopped'}
        if stop:
            d['stop_reason'] = 'user_stopped'
            d['warning'] = 'SCHEDULER STOPPED (user_stopped): Line Bookie menu closed'
        _hb_atomic(d)
    except Exception as ex:
        lb_warn('menu heartbeat write', ex)

def _hb_start():
    import threading, time

    def _beat():
        while True:
            _hb_write()
            time.sleep(60)
    threading.Thread(target=_beat, daemon=True).start()

def bookie_tunables():
    t = jload(TUN_FILE, {})
    for k, spec in TUNABLE_DEFAULTS.items():
        t.setdefault(k, dict(spec))
    return t

def env_value(k):
    auth.load_env()
    return os.environ.get(k, '')

def mask(k, v):
    if not v:
        return Text('missing', style='bold red')
    if any((h in k for h in SECRET_HINTS)):
        return Text('set (hidden)', style=GREEN)
    return Text(v, style='white')

def settings():
    while True:
        t = bookie_tunables()
        tab = Table(box=box.SIMPLE_HEAD, border_style=GREEN)
        for h in ('#', 'Knob', 'Value', 'Range', 'Note'):
            tab.add_column(h)
        keys = list(t)
        for i, k in enumerate(keys):
            s = t[k]
            rng = f'{s.get('min')}..{s.get('max')}' if s.get('min') is not None else '/'.join(s['choices']) if s.get('choices') else s.get('type', '')
            tab.add_row(str(i + 1), k, '-' if s.get('value') in (None, '') else str(s['value']), rng, s.get('note', ''))
        for k, lbl in ENV_ROWS:
            tab.add_row('env', lbl, mask(k, env_value(k)), 'secret' if any((h in k for h in SECRET_HINTS)) else '', k)
        con.print(Panel(tab, title=f'[bold {GREEN}]Settings[/]', subtitle=Text('type a number to edit  -  env rows are edited in bots\\.env  -  q = back', style='dim'), border_style=GREEN, box=box.ROUNDED))
        try:
            v = bookie_line('edit #')
        except Back:
            return
        if not v.isdigit() or not 1 <= int(v) <= len(keys):
            continue
        k = keys[int(v) - 1]
        s = t[k]
        try:
            nv = bookie_line(f'{k} new value (blank = off)', '')
        except Back:
            continue
        try:
            if nv == '':
                val = None if s['type'] == 'int' else s['value']
            elif s['type'] == 'int':
                val = int(nv)
                if s.get('min') is not None and (not s['min'] <= val <= s['max']):
                    con.print(f'[red]out of range {s['min']}..{s['max']}[/]')
                    continue
            elif s['type'] == 'bool':
                val = nv.lower() in ('1', 'y', 'yes', 'true', 'on')
            else:
                if nv not in s['choices']:
                    con.print(f'[red]choose {'/'.join(s['choices'])}[/]')
                    continue
                val = nv
        except ValueError:
            con.print('[red]not a number[/]')
            continue
        old = s.get('value')
        s['value'] = val
        jsave(TUN_FILE, t)
        TUN_HIST.parent.mkdir(parents=True, exist_ok=True)
        with TUN_HIST.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps({'ts': datetime.now().isoformat(timespec='seconds'), 'knob': k, 'old': old, 'new': val}) + '\n')

def confirm_order(t):
    """The ONLY menu confirm path. Shows ticker/side/price/qty and asks "Place this bet?"; only Y approves it."""
    g = Table.grid(padding=(0, 2))
    for a, b in (('Ticker', str(t.get('ticker') or t.get('order_id') or '')), ('Action', str(t.get('action', 'buy')).upper()), ('Side', str(t.get('side', '')).upper()), ('Price', f"{t.get('price_cents', '-')}c"), ('Qty', str(t.get('count', '-'))), ('Cost', f"${float(t.get('cost_usd') or 0):.2f}")):
        g.add_row(Text(a, style='bold'), Text(b, style=f'bold {GOLD}'))
    con.print(Panel(g, title='[bold red]LIVE KALSHI ORDER - CONFIRM[/]', subtitle=Text('Place this bet?  Y = yes   any other key = no', style='dim'), border_style='red', box=box.HEAVY))
    try:
        if bookie_key('place this bet? (y/n)') != 'y':
            return False
    except Back:
        return False
    console_restore()
    return _kc_confirm.owner_approve(t, 'menu_yes')   # public build: your yes approves THIS ticket once

def place_order_screen(prefill=None):
    p = prefill or {}
    try:
        tk = bookie_line('ticker', p.get('ticker', '')).upper()
        m = markets.market(tk)
        if not m:
            con.print('[red]market not found[/]')
            return
        con.print(f'  {m.get('title', '')}  yes {markets.yes_bid(m)}/{markets.yes_ask(m)}c  no {markets.no_bid(m)}/{markets.no_ask(m)}c')
        side = bookie_line('side yes/no', p.get('side', 'yes')).lower()
        px = bookie_line('limit price (cents)', str(p.get('price_cents', markets.yes_ask(m) if side == 'yes' else markets.no_ask(m)) or ''))
        qty = bookie_line('qty', str(p.get('count', 1)))
        cap = bookie_tunables()['max_qty_per_order']['value']
        if cap and int(qty) > cap:
            con.print(f'[red]qty over max_qty_per_order ({cap})[/]')
            return
        r = orders.place(tk, side, int(px), int(qty), confirm=confirm_order)
        bookie_log(f'order {tk} {side} {px}c x{qty} -> {r.get('ok')} {r.get('reason', '')}')
        con.print(f'[{(GREEN if r.get('ok') else 'red')}]{('sent: ' + str(r['order'].get('status')) if r.get('ok') else 'not sent: ' + r.get('reason', ''))}[/]')
    except Back:
        return
    except (ValueError, client.KalshiError) as e:
        con.print(f'[red]{e}[/]')

def kalshi_screen():
    while True:
        st = auth.status()
        try:
            bal = f'${account.balance():,.2f}' if all(st.values()) else 'keys missing'
        except client.KalshiError as e:
            bal = f'error ({e})'
        bookie_menu('Kalshi', [('1', 'Positions'), ('2', 'Markets by lane'), ('3', 'Resting orders'), ('4', 'Place order (confirm required)')], sub=f'balance {bal}  -  key id {('set' if st['key_id'] else 'MISSING')}  -  private key {('found' if st['private_key'] else 'MISSING')}')
        try:
            c = bookie_key('choice', ['1', '2', '3', '4'])
        except Back:
            return
        try:
            if c == '1':
                rows = account.positions()
                tab = Table('Ticker', 'Position', 'Exposure $', 'Realized $', box=box.SIMPLE_HEAD, border_style=GREEN)
                for r in rows:
                    tab.add_row(r.get('ticker', ''), str(r.get('position_fp', r.get('position', ''))), str(r.get('market_exposure_dollars', '')), str(r.get('realized_pnl_dollars', '')))
                con.print(tab if rows else '  no open positions')
            elif c == '2':
                lanes = list(markets.LANE_SERIES)
                bookie_menu('Lane', [(str(i + 1), n) for i, n in enumerate(lanes)])
                L = lanes[int(bookie_key('lane', [str(i + 1) for i in range(len(lanes))])) - 1]
                tab = Table('Ticker', 'Title', 'Yes bid/ask', 'Vol', 'Hrs', box=box.SIMPLE_HEAD, border_style=GREEN)
                n = 0
                for s in markets.LANE_SERIES[L]:
                    for m in sorted(markets.by_series(s, limit=100), key=lambda m: m.get('close_time', ''))[:8]:
                        h = markets.hours_to_close(m)
                        tab.add_row(m['ticker'], (m.get('title') or '')[:46], f'{markets.yes_bid(m)}/{markets.yes_ask(m)}', str(m.get('volume_fp', m.get('volume', ''))), f'{h:.1f}' if h is not None else '')
                        n += 1
                con.print(Panel(tab, title=f'[bold {GREEN}]{L} markets ({n})[/]', border_style=GREEN, box=box.ROUNDED))
            elif c == '3':
                rows = account.resting_orders()
                tab = Table('Order', 'Ticker', 'Side', 'Price', 'Left', box=box.SIMPLE_HEAD, border_style=GREEN)
                for o in rows:
                    tab.add_row(o.get('order_id', '')[:8], o.get('ticker', ''), o.get('side', ''), str(o.get('yes_price_dollars') or o.get('no_price_dollars') or ''), str(o.get('remaining_count_fp', o.get('remaining_count', ''))))
                con.print(tab if rows else '  no resting orders')
            elif c == '4':
                place_order_screen()
        except Back:
            continue
        except client.KalshiError as e:
            con.print(f'[red]{e}[/]')

def packet_files(limit=25):
    dirs = [P.inbox, P.comms_relay, P.workspace / 'owner_inbox'] + [ROOT / s / 'packets' for s in ('basketball', 'soccer', 'weather')]
    fs = []
    for d in dirs:
        if Path(d).is_dir():
            fs += [f for f in Path(d).rglob('*') if f.is_file() and f.suffix in ('.json', '.md') and (d not in (P.inbox, P.workspace / 'owner_inbox') or f.name.lower().startswith('line_bookie'))]
    return sorted(fs, key=lambda f: f.stat().st_mtime, reverse=True)[:limit]

def packets_screen():
    while True:
        fs = packet_files()
        tab = Table('#', 'When', 'Packet', 'Where', box=box.SIMPLE_HEAD, border_style=GREEN)
        for i, f in enumerate(fs):
            tab.add_row(str(i + 1), datetime.fromtimestamp(f.stat().st_mtime).strftime('%m-%d %H:%M'), f.name[:60], f.parent.name)
        con.print(Panel(tab if fs else Text('no packets yet'), title=f'[bold {GREEN}]Packets[/]', subtitle=Text('type a number to open  -  q = back', style='dim'), border_style=GREEN, box=box.ROUNDED))
        try:
            v = bookie_line('open #')
        except Back:
            return
        if v.isdigit() and 1 <= int(v) <= len(fs):
            f = fs[int(v) - 1]
            txt = f.read_text(encoding='utf-8', errors='ignore')
            if f.suffix == '.json':
                d = jload(f, {})
                keep = {k: d[k] for k in ('verdict', 'decision', 'pick', 'ticker', 'side', 'price', 'edge', 'confidence', 'game', 'match', 'summary') if k in d}
                txt = json.dumps(keep or d, indent=1)[:3000]
            con.print(Panel(Text(txt[:3000]), title=f.name, border_style=PURPLE, box=box.ROUNDED))
            d = jload(f, {}) if f.suffix == '.json' else {}
            if d.get('ticker'):
                try:
                    if bookie_key('O = order this (confirm next)  /  any key = back') == 'o':
                        place_order_screen({'ticker': d['ticker'], 'side': d.get('side', 'yes')})
                except Back:
                    pass

def lanes_screen():
    while True:
        bookie_menu('Lanes', [('1', 'Basketball (NBA)'), ('2', 'Soccer'), ('3', 'Weather (coachless)')])
        try:
            c = bookie_key('choice', ['1', '2', '3'])
        except Back:
            return
        sys.path.insert(0, str(P.sectors['basketball'].micro))
        import bb_menu as M
        try:
            if c == '1':
                M.basketball_menu()
            elif c == '2':
                pass
                router_soccer_sector(M)
            else:
                import subprocess
                subprocess.call([sys.executable, str(ROOT / 'weather' / 'weather.py')], cwd=str(ROOT / 'weather'))
        except M.Back:
            pass

def logs_screen():
    fs = [bookie_LOG_FILE, client.LOG_DIR / 'client.log', client.LOG_DIR / 'orders.jsonl', P.log('line_bookie.log')]
    bookie_menu('Logs', [(str(i + 1), f.name) for i, f in enumerate(fs)])
    try:
        f = fs[int(bookie_key('log', [str(i + 1) for i in range(len(fs))])) - 1]
    except Back:
        return
    tail = f.read_text(encoding='utf-8', errors='ignore').splitlines()[-30:] if f.exists() else ['(empty)']
    con.print(Panel(Text('\n'.join(tail)), title=f.name, border_style=PURPLE, box=box.ROUNDED))
_SCHED = None

def _sched_start():
    """2026-10-26 one process: scheduler + updaters + order processor run inside the bookie."""
    global _SCHED
    try:
        pass
        _SCHED = start_thread(log=lambda m: bookie_log(m), menu=True)
        bookie_log('scheduler started in-process' if _SCHED else f'scheduler NOT started: already running in pid {lock_owner()}')
    except Exception as e:
        bookie_log(f'scheduler start failed: {e}')

def _sched_stop():
    global _SCHED
    if _SCHED:
        _SCHED[1].set()
        _SCHED[0].join(timeout=90)
        _SCHED = None
        bookie_log('scheduler stopped (bookie closed)')

def _menu_close():
    _menu_wait_if_reloading()
    bookie_log('bookie closed')
    _sched_stop()
    _hb_write(stop=True)
    return 0

def main():
    """Menu entry. 2026-11-13: fixes the console input mode first (a reload could leave it raw) and treats Ctrl+C
    anywhere in the menu as a clean quit (scheduler stopped at its safe point, heartbeat marked stopped)."""
    console_restore()
    try:
        return _main_menu()
    except KeyboardInterrupt:
        try:
            con.print(f'\n[bold {GOLD}]Ctrl+C - closing Line Bookie (scheduler stops at its safe point)...[/]')
        except Exception:
            pass
        return _menu_close()

def _main_menu():
    bookie_log('bookie opened')
    _sched_start()
    if not _SCHED:
        _hb_start()
    if bookie_favorites() is None:
        splash()
        favorites_picker(first=True)
    while True:
        splash()
        fav = bookie_favorites() or {'nba': [], 'soccer': []}
        ag = 'ON' if orders.agent_enabled() else 'off'
        try:
            npend = len(pending_tickets())
        except Exception:
            npend = 0
        if npend:
            con.print(f'[bold {GOLD}]  {npend} ticket(s) waiting for your confirmation: press 8 then 4 (or run python line_bookie.py confirm)[/]')
        bookie_menu('Menu', [('1', 'Lanes'), ('2', 'Favorite teams'), ('3', 'Kalshi'), ('4', 'Packets'), ('5', 'Settings'), ('6', 'Logs'), ('7', 'Combos'), ('8', f'Agent desk ({npend} to confirm)' if npend else 'Agent desk'), ('9', "Tonight's slate (sims / coached / packets)"), ('0', 'Scheduler (per-game cadence)'), ('q', 'Quit')], sub=f'favorites: {len(fav['nba'])} NBA, {len(fav['soccer'])} soccer  -  menu orders need Y  -  agent execution {ag}')
        try:
            _MENU_IDLE.set()
            c = bookie_key('choice', ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0'])
            _menu_wait_if_reloading()
        except Back:
            return _menu_close()
        {'1': lanes_screen, '2': favorites_picker, '3': kalshi_screen, '4': packets_screen, '5': settings, '6': logs_screen, '7': combos_screen, '8': agent_desk, '9': slate_screen, '0': cadence_screen}[c]()

def _fav_names():
    fav = bookie_favorites() or {'nba': [], 'soccer': []}
    cfg = jload(P.teams_config, {}).get('teams', {})
    nba = [cfg.get(f, {}).get('display_name', f) for f in fav['nba']]
    soc = [f.split('/', 1)[1].replace('_', ' ') for f in fav['soccer']]
    return (nba, soc)

def combo_games():
    """Open Kalshi game events that involve a favorite team -> [(lane, home_name, away_name, event_ticker)]."""
    pass
    nba, soc = _fav_names()
    out = []
    for lane, series in GAME_SERIES.items():
        favs = nba if lane == 'nba' else soc
        if not favs:
            continue
        for s in series:
            try:
                evs = client.get('/events', {'series_ticker': s, 'status': 'open', 'limit': 200, 'with_nested_markets': 'true'}).get('events', [])
            except client.KalshiError:
                continue
            for e in evs:
                subs = [m.get('yes_sub_title') or '' for m in e.get('markets') or [] if not m['ticker'].endswith(('-TIE', '-DRAW'))]
                if len(subs) == 2 and any((_match_team(x, f) for x in subs for f in favs)):
                    code = e['event_ticker'].split('-', 1)[1][7:]
                    away = next((m.get('yes_sub_title') for m in e['markets'] if code.startswith(m['ticker'].rsplit('-', 1)[-1])), subs[0])
                    home = next((x for x in subs if x != away), subs[1])
                    out.append((lane, home, away, e['event_ticker']))
    return out

def combos_screen():
    pass
    pass
    from kalshi_client import combos as KC
    try:
        games = combo_games()
    except client.KalshiError as e:
        con.print(f'[red]{e}[/]')
        return
    if not games:
        con.print('  no open Kalshi games for your favorite teams (pick favorites first)')
        return
    bookie_menu('Combos - favorite-team games', [(str(i + 1), f'{g[2]} at {g[1]}  ({g[0]})') for i, g in enumerate(games[:9])])
    try:
        g = games[int(bookie_key('game', [str(i + 1) for i in range(min(9, len(games)))])) - 1]
    except Back:
        return
    L = game_lines(g[0], g[1], g[2])
    legs = [(f'winner {r['side']}', r) for r in L['game_winner']]
    near = lambda rows: sorted(rows, key=lambda r: abs((r.get('yes_ask') or 0) - 50))[:4]
    legs += [(r['label'], r) for r in near(L['spread'])] + [(r['label'], r) for r in near(L['total'])]
    legs += [(f'{s} {r.get('label')}', r) for s, rs in L['extra'].items() if s.endswith('BTTS') and '1H' not in s for r in rs]
    tab = Table('#', 'Leg', 'Ticker', 'Yes bid/ask', box=box.SIMPLE_HEAD, border_style=GREEN)
    for i, (lbl, r) in enumerate(legs):
        tab.add_row(str(i + 1), lbl[:40], r['ticker'], f'{r.get('yes_bid')}/{r.get('yes_ask')}')
    con.print(Panel(tab, title=f'[bold {GREEN}]{g[2]} at {g[1]}[/]', subtitle=Text('pick legs like 1y,5n,9y  -  q = back', style='dim'), border_style=GREEN, box=box.ROUNDED))
    try:
        pick = bookie_line('legs')
    except Back:
        return
    chosen = []
    for part in pick.replace(' ', '').split(','):
        if part[:-1].isdigit() and part[-1] in 'yn' and (1 <= int(part[:-1]) <= len(legs)):
            r = legs[int(part[:-1]) - 1][1]
            chosen.append({'ticker': r['ticker'], 'event_ticker': r['event_ticker'], 'side': 'yes' if part[-1] == 'y' else 'no'})
    if len(chosen) < 2:
        con.print('[red]a combo needs at least 2 legs[/]')
        return
    jp = joint_p(chosen)
    fair = 'n/a' if jp['joint_p'] is None else f'{jp['joint_p'] * 100:.1f}c'
    msg = [f'our fair (same sim runs): {fair}', f'naive (leg asks multiplied): {jp['naive_p'] * 100:.1f}c'] + [f'unsupported: {u}' for u in jp['unsupported']]
    con.print(Panel(Text(chr(10).join(msg)), title='[bold]Combo price[/]', border_style=PURPLE, box=box.ROUNDED))
    combo_tk = rfq = None
    while True:
        bookie_menu('Combo actions', [('c', 'Create combo on Kalshi (uses weekly create cap)'), ('r', 'Request quotes (RFQ)'), ('v', 'View quotes'), ('a', 'Accept best quote (red Y confirm)'), ('w', 'Write as agent order request (dry-run validate)')], sub=f'combo {combo_tk or '-'}  rfq {rfq or '-'}')
        try:
            k = bookie_key('action', ['c', 'r', 'v', 'a', 'w'])
        except Back:
            return
        try:
            if k in ('c', 'r') and not confirm_order({'ticker': combo_tk or 'new combo', 'action': 'create combo' if k == 'c' else 'request quotes', 'side': 'yes', 'legs': [{'ticker': x['ticker']} for x in chosen], 'count': 1}):
                con.print('  not approved: nothing sent')
                continue
            if k == 'c':
                r = KC.create([{'market_ticker': x['ticker'], 'event_ticker': x['event_ticker'], 'side': x['side']} for x in chosen])
                _kc_confirm.revoke()
                combo_tk = r.get('market_ticker')
                m = r.get('market') or {}
                con.print(f'  combo {combo_tk}  yes {markets.yes_bid(m)}/{markets.yes_ask(m)}c')
            elif k == 'r' and combo_tk:
                rfq = KC.request_quote(combo_tk, int(bookie_line('contracts', '1')))
                _kc_confirm.revoke()
                con.print(f'  rfq {rfq or 'not sent (orders locked)'}')
            elif k == 'v' and rfq:
                for q in KC.quotes(rfq):
                    con.print(f'  quote {q.get('id')}  yes_bid {q.get('yes_bid_dollars')}  no_bid {q.get('no_bid_dollars')}  {q.get('status')}')
            elif k == 'a' and rfq:
                b = KC.best_quote(rfq, 'yes')
                if not b:
                    con.print('  no quotes yet')
                    continue
                r = KC.accept(rfq, b['quote_id'], 'yes', b['price'], int(bookie_line('contracts', '1')), combo_tk, confirm=confirm_order)
                con.print(f'  {r}')
            elif k == 'w':
                pass
                req = {'id': f'menu-{datetime.now():%H%M%S}', 'type': 'order', 'combo': True, 'legs': [{'ticker': x['ticker'], 'side': x['side']} for x in chosen], 'side': 'yes', 'limit_price_cents': int(bookie_line('limit price cents', str(round((jp['joint_p'] or jp['naive_p']) * 100)))), 'count': int(bookie_line('count', '1'))}
                tmp = ROOT / 'logs' / 'menu_order_request.json'
                tmp.write_text(json.dumps(req, indent=1), encoding='utf-8')
                rc = process(tmp, dry=True, write=False)
                con.print(Panel(Text(json.dumps({k2: rc.get(k2) for k2 in ('id', 'status', 'reason', 'joint_p', 'legs', 'limit_price_cents', 'count')}, indent=1, default=str)[:2500]), title='dry-run receipt', border_style=PURPLE))
        except (client.KalshiError, ValueError) as e:
            con.print(f'[red]{e}[/]')

def agent_desk():
    pass
    _intake_req_dir().mkdir(parents=True, exist_ok=True)
    reqs = sorted(_intake_req_dir().glob('*.json'))
    bookie_menu('Agent desk', [('1', f'Validate waiting requests (dry run)  - {len(reqs)} waiting'), ('2', 'Process waiting requests (parks them for your yes/no)'), ('3', 'Grade parlay ledger'), ('4', f'Place this bet? yes/no for each waiting ticket  - {len(pending_tickets())} pending')], sub=f'inbox {_intake_req_dir()}  -  agent execution {('ON' if orders.agent_enabled() else 'off')}')
    try:
        k = bookie_key('choice', ['1', '2', '3', '4'])
    except Back:
        return
    if k == '4':
        console_restore()
        confirm_pending(out=con.print)
        return
    if k == '1':
        for f in reqs:
            rc = process(f, dry=True, write=False)
            con.print(f'  {f.name}: {rc['status']} {rc.get('reason', '')}')
    elif k == '2':
        for rc in once():
            con.print(f'  {rc['id']}: {rc['status']} {rc.get('reason', '')}')
    else:
        pass
        con.print(f'  graded {parlay_ledger_grade()}  {report()}')

def smoke():
    """Render every screen with scripted keys. Orders locked; nothing saved except a temp favorites file."""
    global FAV_FILE
    os.environ['LB_ORDERS_LOCK'] = '1'
    real = FAV_FILE
    FAV_FILE = ROOT / 'logs' / 'smoke_favorites.json'
    script = [['1', '1,2', 'done', 's'], ['3', 'q'], ['3', '2', '1', 'q'], ['3', '1', 'q'], ['3', '4', 'KXNBAGAME-NOPE', 'q'], ['4', 'q'], ['5', 'q'], ['6', '1']]
    favorites_picker(first=True) if not _smoke_keys.extend(script[0]) else None
    for s in script[1:]:
        _smoke_keys[:] = s
        c = _smoke_keys.pop(0)
        try:
            {'3': kalshi_screen, '4': packets_screen, '5': settings, '6': logs_screen}[c]()
        except Back:
            pass
    t = orders.place('KXTEST', 'yes', 50, 1, confirm=lambda t: True)
    con.print(f'order lock check: {t}')
    FAV_FILE = real
    con.print(f'[{GREEN}]smoke ok[/]')
    return 0

def slate_screen():
    """Pick tonight's games and run recheck -> sims -> coached game -> Kalshi odds -> packet -> owner note."""
    pass
    try:
        allg = bookie_line('favorites only? (y/n)', 'n').lower().startswith('y')
    except Back:
        return
    gs = [g for g in slate_games(favorites_only=allg) if 'error' not in g]
    if not gs:
        con.print("[dim]no games on today's slate[/]")
        return
    t = Table(box=box.SIMPLE, header_style=f'bold {GREEN}')
    for h in ('#', 'start ET', 'lane', 'game', 'favorites'):
        t.add_column(h)
    for i, g in enumerate(gs):
        t.add_row(str(i + 1), g['tip'].strftime('%I:%M %p') if g.get('tip') else '-', g['lane'], g.get('label') or g['key'], ', '.join((f + ('' if f in g.get('favorites_on', []) else ' (off)') for f in g.get('favorites') or [])) or '-')
    con.print(Panel(t, title=f"[bold {GREEN}]Tonight's slate[/]", border_style=GREEN, box=box.ROUNDED))
    try:
        v = bookie_line('games (e.g. 1,3 or a = all)')
        pick = gs if v.lower() == 'a' else [gs[int(x) - 1] for x in v.replace(' ', '').split(',') if x.isdigit() and 0 < int(x) <= len(gs)]
        bookie_menu('What to run', [('1', 'Full: injury recheck + 1000 sims + coached game + Kalshi odds packet + owner note'), ('2', 'Sims + coached game only (no packet)'), ('3', 'Sims only (no coach, no packet)')])
        mode = bookie_key('mode', ['1', '2', '3'])
        tun = bookie_tunables()
        cp = tun.get('coach_provider', {}).get('value', 'off')
        bookie_menu('Packet goes to', [('1', 'Test folder (diag\\slate_test, isolated: the agent and the scheduler never see it)'), ('2', f'Agent inbox ({P.inbox})')], sub=f'coach provider: {cp} (Settings). auto/grok/ollama = live coach calls when a key is set, off = offline coach')
        dest = bookie_key('dest', ['1', '2'])
    except Back:
        return
    steps = {'1': ('recheck', 'sim', 'coach', 'packet', 'notify'), '2': ('recheck', 'sim', 'coach'), '3': ('recheck', 'sim')}[mode]
    inbox = None if dest == '2' else ROOT / 'diag' / 'slate_test'   # manual runs are isolated by default
    if inbox and 'notify' in steps:
        steps = tuple((x for x in steps if x != 'notify'))
    for g in pick:
        con.print(f'[{GREEN}]> {g.get('label')}[/]  steps: {', '.join(steps)}')
        r = slate_build(g, steps=steps, inbox=inbox, log=bookie_log)
        con.print(f'   packet: {r.get('packet') or '-'}   error: {r.get('error') or '-'}')

def cadence_screen():
    pass
    while True:
        tun = bookie_tunables()
        on = bool(tun.get('cadence_enabled', {}).get('value'))
        running = _cadence_lock_path().exists()
        bookie_menu('Scheduler', [('1', f'Toggle scheduler (now {('ON' if on else 'off')})'), ('2', 'Upcoming fires (today)'), ('3', 'Last 20 fires'), ('4', 'Start the scheduler loop in a new window' + ('  (lock file present: may already be running)' if running else ''))], sub=f'packet lead {tun.get('packet_lead_min', {}).get('value') or 60} min, recheck {tun.get('cadence_recheck_min', {}).get('value')} min, warm-up {tun.get('cadence_warmup_min', {}).get('value')} min (Settings)  -  fires only for ON favorite teams')
        try:
            c = bookie_key('choice', ['1', '2', '3', '4'])
        except Back:
            return
        if c == '1':
            tun['cadence_enabled']['value'] = not on
            jsave(TUN_FILE, tun)
            bookie_log(f'cadence_enabled -> {not on}')
        elif c == '2':
            rows = plan()
            t = Table(box=box.SIMPLE, header_style=f'bold {GREEN}')
            for h in ('at ET', 'step', 'state', 'game', 'favorites'):
                t.add_column(h)
            for x in rows:
                t.add_row(x['at'].strftime('%I:%M %p'), x['step'], x['state'], x.get('label') or x['key'], ','.join(x['favorites']))
            con.print(t if rows else '[dim]nothing scheduled: no ON favorite plays today (Favorite teams -> 3)[/]')
        elif c == '3':
            rows = cadence__rows(_cadence_fires_path())[-20:]
            con.print('\n'.join((f'{str(x.get('at'))[11:16]} {x.get('step', ''):<7} {x.get('status', ''):<8} {x.get('key', '')} {x.get('packet') or x.get('why') or x.get('error') or ''}' for x in rows)) or '[dim](no fires yet)[/]')
        elif c == '4':
            started = _sched_start()
            if started:
                con.print(f'[{GREEN}]scheduler started in this window (singleton lock)[/]')
            else:
                con.print('[dim]scheduler not started: already running or lock held[/]')

def bookie_cli():
    raise SystemExit(cli())

# --- compatibility namespaces (real bound objects, not original modules) ---
from types import SimpleNamespace
sports_policy = SimpleNamespace(NBA=NBA, PREFIXES=PREFIXES, SOCCER=SOCCER, sports_probability=sports_probability, sports_ticker=sports_ticker)
sports_coverage = SimpleNamespace(market_rows=market_rows, review=review)
forecast_provenance = SimpleNamespace(CUTOFF_POLICY=forecast_provenance_CUTOFF_POLICY, annotate_freshness=annotate_freshness, hash_dir_manifest=hash_dir_manifest, hash_file=hash_file, source_content=source_content)
context_ablation = SimpleNamespace(KNOBS=KNOBS, build_report=build_report, knob_by_id=knob_by_id, load_report=load_report, mapped_knobs=mapped_knobs, protect_split=protect_split, run_modest_offline=run_modest_offline, run_paired=run_paired, summary_for_packet=summary_for_packet, write_report=write_report)
sample_store = SimpleNamespace(load_joint_samples=load_joint_samples, missing_sidecar=missing_sidecar, write_runs=write_runs)
run_budget = SimpleNamespace(DEFAULT_BATCH=DEFAULT_BATCH, MAX_ADVISORY_N=MAX_ADVISORY_N, MIN_HITS_FOR_PRECISION=MIN_HITS_FOR_PRECISION, batch_plan=batch_plan, diagnose=diagnose, interval=interval, maybe_extend=maybe_extend, recommended_n=recommended_n, stream_seed=stream_seed, wilson_interval=wilson_interval, zero_hit_upper=zero_hit_upper)
adoption = SimpleNamespace(PROPOSAL_SCHEMA=PROPOSAL_SCHEMA, SCHEMA=SCHEMA, list_revisions=list_revisions, load=adoption_load, missing=missing, persist=adoption_persist, persist_proposal=persist_proposal)
autoreload = SimpleNamespace(DEBOUNCE_S=DEBOUNCE_S, LOG=autoreload_LOG, RELOAD_EXIT=RELOAD_EXIT, ROOT=ROOT, SKIP=autoreload_SKIP, Watcher=Watcher, log=autoreload_log, supervise=supervise)
learnings = SimpleNamespace(ET=ET, ROOT=ROOT, SECTIONS=SECTIONS, SOCCER_LEAGUES=learnings_SOCCER_LEAGUES, SOCCER_SLUG=learnings_SOCCER_SLUG, STATS=STATS, TEAMS=learnings_TEAMS, TEAM_DIRS=TEAM_DIRS, TEMPLATE=TEMPLATE, ensure=ensure, final=final, league_dir=league_dir, path=path, paths_for=paths_for, settle=settle)
prediction_lock = SimpleNamespace(CUTOFF_POLICY=prediction_lock_CUTOFF_POLICY, NBA_SCHEMA=NBA_SCHEMA, SOCCER_SCHEMA=SOCCER_SCHEMA, payload=payload, persist=prediction_lock_persist, persist_soccer=persist_soccer)
projection_sheet = SimpleNamespace(ONE_COACHED=ONE_COACHED, SHEET_SCHEMA=SHEET_SCHEMA, attach_locked_sheet=attach_locked_sheet, build_proposal_sheet=build_proposal_sheet, build_receipt_sheet=build_receipt_sheet, classify_receipt=classify_receipt, format_text=format_text, packet_from_lock=packet_from_lock, resolve_locked_packet=resolve_locked_packet)
layer_eval = SimpleNamespace(FORECAST_LAYERS=FORECAST_LAYERS, ILLUSTRATION=ILLUSTRATION, MIN_GROUP_N=MIN_GROUP_N, evaluate_collection=evaluate_collection, evaluate_from_autopsy=layer_eval_evaluate_from_autopsy, evaluate_game=evaluate_game, extract_adopted=extract_adopted, extract_benchmark=extract_benchmark, extract_illustration=extract_illustration, extract_layers=extract_layers, extract_rules=extract_rules)
forward_grading = SimpleNamespace(ELIGIBLE=ELIGIBLE, LEGACY=LEGACY, MIN_FORWARD_N=MIN_FORWARD_N, UNUSABLE=UNUSABLE, classify_example=classify_example, classify_soccer_fixture=classify_soccer_fixture, evaluate=forward_grading_evaluate, evaluate_from_autopsy=forward_grading_evaluate_from_autopsy, iter_soccer_completed=iter_soccer_completed, metrics=metrics)
autopsy_layers = SimpleNamespace(build=autopsy_layers_build)
joint_eval = SimpleNamespace(annotate_proposal=annotate_proposal, apply_bounded_top_up=apply_bounded_top_up, evaluate_legs=evaluate_legs, evaluate_marginals=evaluate_marginals, flag_legs=flag_legs, leg_hit=leg_hit, load_samples=load_samples, normalize_samples=normalize_samples, resolve_cpu_cap=resolve_cpu_cap, top_up_samples=top_up_samples)
forward_corpus = SimpleNamespace(ET=ET, SEARCH_RELATIVE=SEARCH_RELATIVE, SKIP_PARTS=SKIP_PARTS, classify_document=classify_document, enumerate_corpus=enumerate_corpus)
soccer_proposals = SimpleNamespace(build=soccer_proposals_build)
sim_proposals = SimpleNamespace(build=sim_proposals_build, finite=finite)
adaptive_edge = SimpleNamespace(CFG=adaptive_edge_CFG, DEF=adaptive_edge_DEF, NLOG=NLOG, PASSES=PASSES, ROOT=ROOT, STATE=adaptive_edge_STATE, WX=WX, adaptive_edge_cli=adaptive_edge_cli, bet_type=bet_type, cfg=adaptive_edge_cfg, compute=compute, nightly=nightly, price_base=price_base, sim_track=sim_track, sport_of=sport_of)
learn = SimpleNamespace(APPJ=APPJ, APPM=APPM, BETS=BETS, BOT_LOGS=BOT_LOGS, CFG=learn_CFG, D=learn_D, DEF=learn_DEF, INFL=INFL, ROOT=ROOT, RULES=RULES, SEEN=learn_SEEN, TEACH=TEACH, add_rule=add_rule, brief=learn_brief, cfg=learn_cfg, grade=learn_grade, ingest_teach=ingest_teach, learn_cli=learn_cli, learned_adj=learned_adj, line=learn_line, note=note, now=learn_now, profile=profile, scan=scan, snapshot=snapshot, tag=tag)
risk_limits = SimpleNamespace(_tunables=_tunables, CFG=risk_limits_CFG, DAY=DAY, LEDGER_CAD=LEDGER_CAD, LOG=risk_limits_LOG, ROOT=ROOT, RiskReject=RiskReject, WX_ROOT=WX_ROOT, WX_SENT=WX_SENT, adaptive_bet_pct=adaptive_bet_pct, check=check, check_weather=check_weather, check_weather_book=check_weather_book, context=risk_limits_context, edge_pts=edge_pts, fee_c=fee_c, greenlit=greenlit, has_live=has_live, is_weather=is_weather, load=risk_limits_load, log_decision=log_decision, nba_hold_pct=nba_hold_pct, packet_p=packet_p, refusals_today=refusals_today, wx_city=wx_city, wx_event_date=wx_event_date)
always_bet = SimpleNamespace(ROOT=ROOT, always_bet_cli=always_bet_cli, candidates=candidates, pick=pick)
sports_boundary = SimpleNamespace(decision=decision, existing_adapters=existing_adapters, recoverable=recoverable)
bookie_odds = SimpleNamespace(ALIASES=ALIASES, COMP_LANE=COMP_LANE, GAME_SERIES=GAME_SERIES, NBA_STATS=NBA_STATS, PLAYER_STAT=PLAYER_STAT, SOCCER_STATS=SOCCER_STATS, bookie_odds_cli=bookie_odds_cli, find_game=bookie_odds_find_game, game_lines=game_lines, lane_for=lane_for, norm=bookie_odds_norm, prop_stat=prop_stat)
combo_price = SimpleNamespace(ROOT=ROOT, joint_p=joint_p, leg_pred=leg_pred, load=combo_price_load, p_yes=p_yes, samples_for=samples_for)
live_window = SimpleNamespace(DEAD_P=DEAD_P, ESPN_FIX=ESPN_FIX, LiveReject=LiveReject, SB=SB, SERIES_KEY=SERIES_KEY, SUM=SUM, games=live_window_games, live_check=live_check, live_reprice=live_reprice, LIVE_P_HAIRCUT=LIVE_P_HAIRCUT, rem_frac=rem_frac, slate_day=slate_day, window_open=window_open)
parlay_ledger = SimpleNamespace(DEAD=DEAD, GRADED=GRADED, LEDGER=parlay_ledger_LEDGER, ROOT=ROOT, grade=parlay_ledger_grade, parlay_ledger_cli=parlay_ledger_cli, record=record, report=report)
agent_tickets = SimpleNamespace(_rewrite=_rewrite, LOG=agent_tickets_LOG, ROOT=ROOT, compact=compact, dedupe_rows=dedupe_rows, is_test=is_test, is_test_id=is_test_id, log_ticket=log_ticket, matches=matches, packet_tokens=packet_tokens, rows=rows, slate_token=slate_token, snapshot_game=snapshot_game, tickets_for=tickets_for)
leg_pool = SimpleNamespace(ET=ET, PERIOD=PERIOD, POOL=POOL, ROOT=ROOT, add_packet=add_packet, combo_kind=combo_kind, joint=joint, leg_pool_cli=leg_pool_cli, lottery_pick=lottery_pick, lottery_range=lottery_range, open_legs=open_legs, prune=prune, regular_pick=regular_pick, regular_range=regular_range, slate_packet=slate_packet, started=started)
packet_stack = SimpleNamespace(API=packet_stack_API, CACHE=packet_stack_CACHE, COVER=COVER, NBA_IDX=NBA_IDX, NBA_THR=NBA_THR, PREFIX=PREFIX, ROOT=ROOT, SKIP=packet_stack_SKIP, all_markets=all_markets, packet_stack_cli=packet_stack_cli, series_for=series_for, stack=stack, stack_nba=stack_nba)
pass_grading = SimpleNamespace(CHAIR=CHAIR, ET=ET, LOG=pass_grading_LOG, PK=PK, REASONS=REASONS, ROOT=ROOT, grade=pass_grading_grade, history_block=history_block, pass_grading_cli=pass_grading_cli, reason_of=reason_of, summary_text=summary_text)
bookie_packet = SimpleNamespace(ROOT=ROOT, attach=attach)
injury_prone = SimpleNamespace(D=ROOT, SEED=injury_prone_SEED, SOFT=SOFT, ST=injury_prone_ST, injury_prone_cli=injury_prone_cli, load=injury_prone_load, norm=injury_prone_norm, pkg_flags=pkg_flags, save=injury_prone_save, score=score, update=update)
player_tags = SimpleNamespace(ARCH=ARCH, D=ROOT, KNOWN=KNOWN, SHADE=SHADE, SKIP=player_tags_SKIP, ST=player_tags_ST, flags=flags, get=get, load=player_tags_load, norm=player_tags_norm, player_tags_cli=player_tags_cli, save=player_tags_save, set_arch=set_arch, set_tags=set_tags, sync=sync)
bet_card = SimpleNamespace(BG=BG, F=F, GOLD=GOLD, GREEN=GREEN, LINE=LINE, MUTED=MUTED, OUT=OUT, PANEL=PANEL, RED=RED, ROOT=ROOT, WHITE=WHITE, WIND=WIND, bet_card_cli=bet_card_cli, render=render, cards_path=cards_path, cards_record=cards_record, cards_game=cards_game)
slips = SimpleNamespace(D=ROOT, KEY=KEY, L=L, ML=ML, SEED=slips_SEED, ST=slips_ST, TA=TA, boxes=boxes, grade=slips_grade, load=slips_load, nk=nk, save=slips_save, slips_cli=slips_cli)
odds_api = SimpleNamespace(CACHE=odds_api_CACHE, NAME_FIX=NAME_FIX, ROOT=ROOT, SPORT=SPORT, fetch=fetch, game=game)
packet_nba_extras = SimpleNamespace(ALTITUDE=ALTITUDE, DVP_CACHE=DVP_CACHE, ROOT=ROOT, TEAMS=packet_nba_extras_TEAMS, add=packet_nba_extras_add, bb_h2h=bb_h2h, bb_hard_filter=bb_hard_filter, context=packet_nba_extras_context, defense_vs_position=defense_vs_position, game_confidence=game_confidence, injury_prone=injury_prone, narrative_news=narrative_news, player_sliders=player_sliders, recent_form=recent_form, sim_bias=sim_bias, sim_joint=sim_joint, team_rates=team_rates)
context_more = SimpleNamespace(CACHE=context_more_CACHE, DIVISIONS=DIVISIONS, ESPN=context_more_ESPN, RIVALS=RIVALS, ROOT=ROOT, UA=UA, add=context_more_add, congestion=congestion, discipline_subs=discipline_subs, motivation=motivation, referees=referees, rotation=rotation, weather=weather)
packet_extras = SimpleNamespace(DIV=DIV, ESPN=packet_extras_ESPN, GAMMA=GAMMA, KAPI=KAPI, ROOT=ROOT, SEEN=packet_extras_SEEN, SOCCER_SLUG=packet_extras_SOCCER_SLUG, TOP_KEYS=TOP_KEYS, book=book, coach_first=coach_first, context=packet_extras_context, depth=depth, enrich=enrich, learnings=learnings, lines=lines, lineups=lineups, norm=packet_extras_norm, packet_extras_cli=packet_extras_cli, polymarket=polymarket, price_moves=price_moves, unmatched=unmatched)
lineup_lock = SimpleNamespace(BB=BB, LOG=lineup_lock_LOG, ROOT=ROOT, SC=SC, confirmed=confirmed, diff=diff, injury_conflicts=injury_conflicts, packet_update=packet_update, refresh=refresh, stamp=lineup_lock_stamp)
model_scoreboard = SimpleNamespace(D=ROOT, INBOX=model_scoreboard_INBOX, adapt=adapt, biases=biases, brief=model_scoreboard_brief, build=model_scoreboard_build, day_learning=day_learning, model_scoreboard_cli=model_scoreboard_cli)
tg_notify = SimpleNamespace(ENV=ENV, LOG=tg_notify_LOG, ROOT=ROOT, STATE=tg_notify_STATE, TRANSFERS=TRANSFERS, WATCH_EVERY_S=WATCH_EVERY_S, fmt=fmt, night_close=night_close, order_alert=order_alert, send=send, tg_notify_cli=tg_notify_cli, watch=watch)
autopsy = SimpleNamespace(_mk=_mk, _snap_close=_snap_close, API=autopsy_API, LN_norm=LN_norm, ROOT=ROOT, attach_analysis=attach_analysis, autopsy_cli=autopsy_cli, find_game=autopsy_find_game, grade_ticket=grade_ticket, run=autopsy_run)
chair_gateway = SimpleNamespace(ROOT=ROOT, chair_gateway_cli=chair_gateway_cli, evaluate=chair_gateway_evaluate, execution_evaluate=execution_evaluate, fresh=fresh, key=chair_gateway_key, load_context=load_context, market_rows=market_rows, number=number, run=chair_gateway_run, stamp=chair_gateway_stamp)
order_intake = SimpleNamespace(_claim_key=_claim_key, _claim_file=_claim_file, _remember=_remember, _combo_size_check=_combo_size_check, DONE=DONE, IDS=IDS, INBOX=order_intake_INBOX, LEGACY_REQ_DIR=LEGACY_REQ_DIR, READS=READS, RECEIPTS=RECEIPTS, REQ_DIR=REQ_DIR, ROOT=ROOT, Reject=Reject, TYPES=TYPES, handle=handle, idem_key=idem_key, now=order_intake_now, once=once, order_intake_cli=order_intake_cli, process=process, stake_zone=stake_zone, validate_combo=validate_combo)
slate = SimpleNamespace(COACH_KEYS=COACH_KEYS, ET=ET, ROOT=ROOT, SOCCER_LEAGUES=slate_SOCCER_LEAGUES, build=slate_build, coach_mode_on=coach_mode_on, coachless=coachless, favorites=slate_favorites, game_from_packet=game_from_packet, games=slate_games, tunables=slate_tunables)
cadence = SimpleNamespace(ET=ET, FIRES=FIRES, LEDGER=cadence_LEDGER, LOCK=LOCK, LOGS=LOGS, MAX_TRIES=MAX_TRIES, ROOT=ROOT, Runner=Runner, STEPS=STEPS, STOP=STOP, cadence_cli=cadence_cli, eligible=eligible, in_active_hours=in_active_hours, ledger=ledger, lock_owner=lock_owner, now=cadence_now, plan=plan, run=cadence_run, schedule=schedule, start_thread=start_thread, tracked_games=tracked_games)
router = SimpleNamespace(COACHED=router_COACHED, LOG_FILE=router_LOG_FILE, log=router_log, menu=router_menu, route=router_route, router_cli=router_cli, run_sector=router_run_sector, soccer_sector=router_soccer_sector, status=router_status)
bookie = SimpleNamespace(Back=Back, CONFIG=CONFIG, ENV_ROWS=ENV_ROWS, FAV_FILE=FAV_FILE, LOG_FILE=bookie_LOG_FILE, ROOT=ROOT, SECRET_HINTS=SECRET_HINTS, SMOKE=SMOKE, TUNABLE_DEFAULTS=TUNABLE_DEFAULTS, TUN_FILE=TUN_FILE, TUN_HIST=TUN_HIST, agent_desk=agent_desk, bookie_cli=bookie_cli, cadence_screen=cadence_screen, combo_games=combo_games, combos_screen=combos_screen, con=con, confirm_order=confirm_order, env_value=env_value, favorites=bookie_favorites, favorites_picker=favorites_picker, jload=jload, jsave=jsave, kalshi_screen=kalshi_screen, key=bookie_key, lanes_screen=lanes_screen, line=bookie_line, log=bookie_log, logs_screen=logs_screen, main=main, mask=mask, menu=bookie_menu, nba_teams=nba_teams, packet_files=packet_files, packets_screen=packets_screen, pick_numbers=pick_numbers, place_order_screen=place_order_screen, settings=settings, slate_screen=slate_screen, smoke=smoke, soccer_leagues=soccer_leagues, splash=splash, tunables=bookie_tunables)

# =============================================================================
# SECTION agent integration  (2026-11-13: envelope, ack and anomaly buses, restart report, control lane)
# =============================================================================
# Shared Envelope (v1.2): kind / severity / dedupe_key / source_skill / summary / detail /
# auto_resume / ts on every Line Bookie packet. Ack bus bots\bot_logs\agent_acks.jsonl on every receipt; anomaly
# bus bots\bot_logs\agent_anomalies.jsonl for tick-error streaks, stale feeds, kill-switch refusals, funding moves
# and unconfirmed order outcomes. bot_restart packet to owner_inbox after a live reload, with a last-good snapshot.
# The agent meeting/control lane: bots\json_relay\line_bookie_meeting.json (status / focus / pause / resume / note).
# The meeting lane never places orders: orders only go through comms\orders + order intake gates.
# Every path honors an env override so tests (tests\lb_test_sandbox.py) never touch live files.
import hashlib as _lb_hashlib
import shutil as _lb_shutil
import threading as _lb_threading

LB_SOURCE_SKILL = 'betting-machine'
_LB_SEVERITIES = ('critical', 'high', 'medium', 'low')
_LB_WARNED = {}
_LB_MEETING_LOCK = _lb_threading.Lock()


def _lb_now():
    return datetime.now().isoformat(timespec='seconds')


def lb_warn(where, ex=None):
    """Logged handling for what used to be a silent `except: pass` on money / order / comms paths.
    One bookie.log line per site per 5 minutes (no spam from a 60 s loop). Never raises."""
    try:
        t = time.time()
        if t - _LB_WARNED.get(where, 0) < 300:
            return
        _LB_WARNED[where] = t
        msg = f'WARN {where}' + (f': {type(ex).__name__}: {str(ex)[:300]}' if ex is not None else '')
        bookie_log(msg)
    except Exception:
        try:
            sys.stderr.write(f'line_bookie warn {where}: {ex}\n')
        except Exception:
            return


def lb_envelope(d, kind=None, severity=None, summary=None, dedupe_key=None, source_skill=LB_SOURCE_SKILL, auto_resume=None, detail=None):
    """Fill the Line Bookie Shared Envelope on a packet dict in place (setdefault: never overwrites existing fields;
    a non-string `summary` such as the autopsy scoreboard is kept and the text goes to `summary_text`)."""
    if not isinstance(d, dict):
        return d
    k = d.get('kind') or kind or 'line_bookie_packet'
    d.setdefault('kind', k)
    sev = d.get('severity') or severity or 'low'
    d['severity'] = sev if sev in _LB_SEVERITIES else 'low'
    ent = d.get('game_key') or d.get('id') or d.get('day') or d.get('date') or ''
    d.setdefault('dedupe_key', dedupe_key or f'line_bookie:{k}:{ent}')
    d.setdefault('source_skill', source_skill)
    s = summary or f"line_bookie {k} {d.get('label') or ent}".strip()
    if 'summary' not in d:
        d['summary'] = s
    elif not isinstance(d['summary'], str):
        d.setdefault('summary_text', s)
    d.setdefault('detail', detail if detail is not None else {'packet_kind': k, 'body': 'fields of this packet'})
    d.setdefault('auto_resume', auto_resume)
    d.setdefault('ts', _lb_now())
    d.setdefault('from', 'line_bookie')
    d.setdefault('envelope', 'line bookie v1.2 shared envelope')
    return d


def _lb_bus_dir():
    return Path(os.environ.get('LB_AGENT_BUS_DIR') or Path(P.bots_dir) / 'bot_logs')


def _lb_agent_inbox():
    return Path(os.environ.get('LB_AGENT_INBOX') or Path(P.workspace) / 'inbox')


def _lb_owner_inbox():
    return Path(os.environ.get('LB_OWNER_INBOX') or Path(P.workspace) / 'owner_inbox')


class _LbBuiltinBus:
    """Built-in ack / anomaly bus (public build): JSONL rows in bot_logs. Used when no bots\\agent_ack.py /
    bots\\agent_anomaly.py helper of your own is installed next to the bots."""

    @staticmethod
    def _append(path, row):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(row, default=str) + '\n')
        return row

    def write_ack(self, bus=None, **kw):
        return self._append(bus or (_lb_bus_dir() / 'agent_acks.jsonl'), dict(kw, ts=_lb_now()))

    @staticmethod
    def make_dedupe_key(*parts):
        return ':'.join(str(x) for x in parts if x)

    def emit_anomaly(self, bus=None, inbox=None, **kw):
        return self._append(bus or (_lb_bus_dir() / 'agent_anomalies.jsonl'), dict(kw, ts=_lb_now()))


def _lb_bus_mod(name):
    """Import agent_ack / agent_anomaly (bots\\sub-bots in the public repo); else the built-in JSONL bus."""
    for bd in (str(P.bots_dir), str(Path(P.bots_dir) / 'sub-bots')):     # public repo ships them in bots\sub-bots
        if bd not in sys.path:
            sys.path.append(bd)
    import importlib
    try:
        return importlib.import_module(name)
    except ImportError:
        return _LbBuiltinBus()


def lb_ack(signal_id, stage, result='ok', summary='', path=None, resulting_state=None, error=None, signal_type='line_bookie_order'):
    """One row on the agent ack bus. Never raises."""
    try:
        ja = _lb_bus_mod('agent_ack')
        bd = _lb_bus_dir()
        bd.mkdir(parents=True, exist_ok=True)
        return ja.write_ack(ack_of={'signal_type': signal_type, 'signal_id': str(signal_id), 'path': str(path or '')}, stage=stage, source='line_bookie', result=result, summary=str(summary)[:300], resulting_state=resulting_state, error=error, bus=str(bd / 'agent_acks.jsonl'))
    except Exception as ex:
        lb_warn('ack bus write', ex)
        return None


def lb_anomaly(anomaly_type, severity, summary, expected='', observed='', context=None, money=False, entity='', suggested_action=None, related_paths=None):
    """One anomaly on the agent anomaly bus (dedupe window handled by agent_anomaly). Never raises."""
    try:
        jn = _lb_bus_mod('agent_anomaly')
        bd = _lb_bus_dir()
        bd.mkdir(parents=True, exist_ok=True)
        inbox = _lb_agent_inbox()
        key = jn.make_dedupe_key(anomaly_type, 'line_bookie', entity, 'line_bookie')
        bookie_log(f'ANOMALY {severity} {anomaly_type}: {summary}')
        return jn.emit_anomaly(anomaly_type=anomaly_type, severity=severity, summary=str(summary)[:400], expected=str(expected)[:200], observed=str(observed)[:200], context=context or {}, suggested_action=suggested_action, related_paths=related_paths, money_impact=bool(money), source='line_bookie', dedupe_key=key, bus=str(bd / 'agent_anomalies.jsonl'), inbox=str(inbox))
    except Exception as ex:
        lb_warn(f'anomaly bus write {anomaly_type}', ex)
        return None


def lb_receipt_hooks(rc, r=None, orig=None):
    """After every order receipt: ack row (applied / rejected / resulting_state) + anomalies for kill-switch
    refusals, funding moves and unconfirmed order outcomes. Never raises, never changes the receipt."""
    try:
        rid = rc.get('id') or (r or {}).get('id') or '?'
        st = str(rc.get('status') or '')
        reason = str(rc.get('reason') or rc.get('error') or '')
        res = rc.get('result') if isinstance(rc.get('result'), dict) else {}
        ok = bool(rc.get('ok')) or st in ('placed', 'ok', 'filled', 'resting', 'accepted', 'sold')
        if ok:
            stage, result = 'applied', 'ok'
        elif st in ('rejected', 'refused', 'duplicate', 'invalid'):
            stage, result = 'rejected', 'rejected'
        else:
            stage, result = 'resulting_state', 'error'
        lb_ack(rid, stage, result=result, summary=rc.get('summary') if isinstance(rc.get('summary'), str) else f'{st} {reason[:160]}', path=orig, resulting_state={'status': st, 'type': rc.get('type'), 'order_id': (res or {}).get('order_id')}, error=None if ok else reason[:300] or None)
        if res.get('kill_switch') or 'agent_execution_enabled is false' in reason:
            lb_anomaly('kill_switch_refused', 'critical', f'agent order {rid} refused: agent_execution_enabled is false in config\\bookie_tunables.json', expected='agent execution ON per config', observed='kill switch off: order refused', context={'id': rid, 'type': rc.get('type')}, money=True, entity=str(rid), suggested_action='owner: set agent_execution_enabled true in Settings if the switch was turned off by mistake')
        fund = res.get('funding') if isinstance(res.get('funding'), dict) else None
        if fund and fund.get('transfers'):
            lb_anomaly('funding_move', 'info', f"order {rid}: {len(fund['transfers'])} subaccount transfer(s) to fund it", expected='order funded from its subaccount', observed=json.dumps(fund['transfers'], default=str)[:180], context={'id': rid, 'funding': fund, 'money_path': True}, money=False, entity=f'{rid}')  # bus only: no the agent inbox packet per funded order
        if 'reconcile failed' in reason or 'not resending' in reason or 'outcome unknown' in reason:
            lb_anomaly('order_outcome_unknown', 'critical', f'order {rid}: Kalshi outcome could not be confirmed, NOT resent: {reason[:200]}', expected='order outcome confirmed', observed='outcome unknown after reconcile', context={'id': rid}, money=True, entity=str(rid), suggested_action='check Kalshi resting orders / fills for this client_order_id before refiling')
    except Exception as ex:
        lb_warn('receipt hooks', ex)


def lb_packet_hook(d, g):
    """Game packet finalize: envelope, the agent focus stamp, stale-feed anomaly."""
    try:
        lb_envelope(d, kind=d.get('kind') or 'game_packet', severity='medium', summary=f"{g.get('label') or g.get('key')}: game packet ({d.get('readiness_card', {}).get('status') if isinstance(d.get('readiness_card'), dict) else 'packet'})", dedupe_key=f"line_bookie:game_packet:{g.get('key')}")
        ms = meeting_state()
        if ms.get('focus'):
            d['agent_focus'] = ms.get('focus')
        fr = d.get('data_freshness') if isinstance(d.get('data_freshness'), dict) else {}
        if fr and fr.get('ok') is False and fr.get('stale'):
            lb_anomaly('stale_feed', 'warn', f"{g.get('label') or g.get('key')}: packet built on stale feeds {fr.get('stale')}", expected='fresh feeds', observed=f"stale {fr.get('stale')}", context={'game_key': g.get('key'), 'ages_h': fr.get('ages_h')}, entity=f"{g.get('key')}")
    except Exception as ex:
        lb_warn('packet hook', ex)


# ---- bot_restart packet + last-good snapshot (template: bots\agent_browser.py _lu_on_boot) ----
def _lb_self():
    return ROOT / 'line_bookie.py'


def _lb_hash(p=None):
    try:
        return _lb_hashlib.sha256(Path(p or _lb_self()).read_bytes()).hexdigest()[:12]
    except OSError:
        return '?'


_LB_BOOT_HASH = _lb_hash()


def _lb_marker():
    return Path(os.environ.get('LB_RELOAD_MARKER') or ROOT / 'state' / 'reload_marker.json')


def _lb_last_good_dir():
    return Path(os.environ.get('LB_LAST_GOOD_DIR') or ROOT / 'state' / 'last_good')


def lb_reload_marker():
    """Written on a reload exit (code changed): the next boot that reaches the scheduler reports bot_restart."""
    try:
        m = _lb_marker()
        m.parent.mkdir(parents=True, exist_ok=True)
        tmp = m.with_suffix('.tmp')
        tmp.write_text(json.dumps({'from_hash': _LB_BOOT_HASH, 'detected_at': _lb_now(), 'pid': os.getpid()}), encoding='utf-8')
        os.replace(tmp, m)
    except Exception as ex:
        lb_warn('reload marker', ex)


def lb_write_report(kind, severity, summary, detail, auto_resume=None):
    """Shared-envelope markdown packet to owner_inbox: 'line_bookie - <kind>_<ts>.md'."""
    try:
        inbox = _lb_owner_inbox()
        inbox.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        out = inbox / f'line_bookie - {kind}_{ts}.md'
        dk = f"line_bookie:{kind}:{detail.get('to_hash', _LB_BOOT_HASH)}"
        lines = ['---', f'kind: {kind}', f'severity: {severity}', f'dedupe_key: {dk}', f'source_skill: {LB_SOURCE_SKILL}', f'summary: {summary}', f'auto_resume: {auto_resume if auto_resume else "null"}', f'ts: {_lb_now()}', '---', '', f'# {kind} - line_bookie', '', f'**Time:** {_lb_now()}', f'**Summary:** {summary}', '', '## Detail', '']
        lines += [f'- **{k}:** {v}' for k, v in detail.items()]
        tmp = out.with_suffix('.tmp')
        tmp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        os.replace(tmp, out)
        bookie_log(f'{kind} report: {out.name}')
        return out
    except Exception as ex:
        lb_warn(f'owner_inbox report {kind}', ex)
        return None


def lb_snapshot_last_good():
    """Copy the running line_bookie.py to state\\last_good (only after a boot reached the scheduler)."""
    try:
        d = _lb_last_good_dir()
        d.mkdir(parents=True, exist_ok=True)
        _lb_shutil.copy2(_lb_self(), d / 'line_bookie.py')
        (d / 'last_good.json').write_text(json.dumps({'hash': _LB_BOOT_HASH, 'at': _lb_now()}), encoding='utf-8')
    except Exception as ex:
        lb_warn('last-good snapshot', ex)


def lb_on_boot(mode='menu'):
    """Scheduler acquired the lock = healthy boot. A reload marker -> bot_restart packet + ack; cold boot -> quiet.
    Always refreshes the last-good snapshot."""
    try:
        m = _lb_marker()
        marker = None
        if m.exists():
            try:
                marker = json.loads(m.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                marker = {'from_hash': '?'}
        if marker is not None:
            lb_write_report('bot_restart', 'low', f'line_bookie reloaded to {_LB_BOOT_HASH} ({mode}), scheduler healthy', {'from_hash': marker.get('from_hash', '?'), 'to_hash': _LB_BOOT_HASH, 'detected_at': marker.get('detected_at', '?'), 'mode': mode, 'pid': os.getpid()})
            try:
                ja = _lb_bus_mod('agent_ack')
                bd = _lb_bus_dir()
                bd.mkdir(parents=True, exist_ok=True)
                ja.ack_patch_landed(bot_name='line_bookie', from_hash=marker.get('from_hash', '?'), to_hash=_LB_BOOT_HASH, bus=str(bd / 'agent_acks.jsonl'))
            except Exception as ex:
                lb_warn('restart ack', ex)
            try:
                m.unlink()
            except OSError as ex:
                lb_warn('reload marker clear', ex)
        lb_snapshot_last_good()
    except Exception as ex:
        lb_warn('boot hook', ex)
    lb_recover_orders()


def lb_recover_orders():
    """2026-11-13 boot recovery: reconcile every unfinished order attempt (sending / outcome_unknown / unknown /
    accepting in logs\\kalshi\\order_attempts.json) left by a process that is gone. Never sends. Anything still
    unresolved raises a CRITICAL anomaly. Runs under the intake lock so no order is filed meanwhile. Never raises."""
    try:
        with _ORDERS_LOCK:
            res = orders.recover_unfinished()
        if res.get('checked'):
            bookie_log(f"boot order recovery: {res['checked']} unfinished attempt(s): landed {len(res['landed'])}, clear {len(res['clear'])}, unknown {len(res['unknown'])}")
        for u in res.get('unknown') or []:
            lb_anomaly('order_outcome_unknown', 'critical', f"boot recovery: order {u.get('packet_id')} ({u.get('ticker')}) was interrupted mid-send and its Kalshi outcome could not be confirmed ({str(u.get('error'))[:160]}); NOT resent", expected='order outcome confirmed at boot', observed='unresolved after reconcile', context=u, money=True, entity=str(u.get('packet_id')), suggested_action=f"check Kalshi resting orders / fills for client_order_id {u.get('client_order_id')} before refiling")
        return res
    except Exception as ex:
        lb_warn('boot order recovery', ex)
        lb_anomaly('order_recovery_failed', 'critical', f'boot order recovery did not run: {type(ex).__name__}: {str(ex)[:160]}', expected='unfinished orders reconciled at boot', observed='recovery error', money=True, entity='boot_recovery')
        return None


def lb_restart_failed(rc):
    """Supervisor: the child died with an error. If a reload marker is still there the new code never reached the
    scheduler -> bot_restart_failed (high) with the last-good path for a manual roll back."""
    try:
        if not _lb_marker().exists():
            return
        lg = _lb_last_good_dir() / 'line_bookie.py'
        lb_write_report('bot_restart_failed', 'high', f'line_bookie reload failed (exit {rc}): new code {_lb_hash()} did not reach the scheduler', {'exit_code': rc, 'to_hash': _lb_hash(), 'last_good': str(lg) if lg.exists() else 'none', 'action': 'fix line_bookie.py or copy the last_good file back, then start Line Bookie'}, auto_resume='line_bookie restarts and reports bot_restart')
    except Exception as ex:
        lb_warn('restart failed report', ex)


# ---- The agent meeting / control lane ----
LB_MEETING_INTENTS = ('status', 'focus', 'clear_focus', 'pause', 'resume', 'note')


def _lb_meeting_file():
    return Path(os.environ.get('LB_MEETING_FILE') or Path(P.json_relay) / 'line_bookie_meeting.json')


def _lb_meeting_response():
    return Path(os.environ.get('LB_MEETING_RESPONSE') or Path(P.json_relay) / 'line_bookie_meeting_response.json')


def _lb_meeting_state_path():
    return Path(os.environ.get('LB_MEETING_STATE') or ROOT / 'state' / 'meeting_state.json')


def meeting_state():
    try:
        d = json.loads(_lb_meeting_state_path().read_text(encoding='utf-8-sig'))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _lb_meeting_save(st):
    p = _lb_meeting_state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(st, indent=1, default=str), encoding='utf-8')
    os.replace(tmp, p)


def meeting_paused():
    """True while the agent paused the cadence through the meeting lane. `pause_until` (ISO) auto-resumes."""
    st = meeting_state()
    if not st.get('paused'):
        return False
    until = st.get('pause_until')
    if until:
        try:
            if datetime.now() >= datetime.fromisoformat(str(until)).replace(tzinfo=None):
                st.update(paused=False, resumed_at=_lb_now(), resumed_by='pause_until elapsed')
                _lb_meeting_save(st)
                bookie_log('meeting lane: pause_until elapsed, cadence resumed')
                return False
        except ValueError:
            pass
    return True


def lb_status_snapshot():
    """Read-only facts for the agent: execution switch, scheduler, queues, meeting state."""
    try:
        ex_on = orders.agent_enabled()
    except Exception as ex:
        ex_on = f'unreadable ({type(ex).__name__})'
    def _n(p, pat='*.json'):
        try:
            return len(list(Path(p).glob(pat)))
        except OSError:
            return None
    try:
        hb = json.loads(_hb_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        hb = {}
    return {'agent_execution_enabled': ex_on, 'scheduler_pid': lock_owner(), 'scheduler': hb.get('scheduler'), 'heartbeat_ts': hb.get('ts'), 'tick_error_streak': _TICK.get('errors'), 'orders_queued': _n(ROOT / 'comms' / 'orders'), 'inbox_packets': _n(ROOT / 'comms' / 'inbox'), 'meeting': meeting_state(), 'code_hash': _LB_BOOT_HASH}


def meeting_lane_check():
    """Process bots\\json_relay\\line_bookie_meeting.json if present (oldest-only, one request file). Writes the
    response + ack, archives the request. Never places orders. Never raises."""
    f = _lb_meeting_file()
    if not f.exists() or not _LB_MEETING_LOCK.acquire(blocking=False):
        return None
    try:
        claim = f.with_name(f.name + f'.{os.getpid()}.claimed')
        try:
            os.replace(f, claim)
        except OSError:
            return None
        err = 'empty request (JSON null)'
        try:
            raw = json.loads(claim.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as ex:
            raw = None
            err = f'{type(ex).__name__}: {ex}'
        resp = {'kind': 'meeting_response', 'from': 'line_bookie', 'at': _lb_now(), 'request': raw}
        rid = ((raw.get('id') or raw.get('request_id')) if isinstance(raw, dict) else None) or f'meeting_{datetime.now():%Y%m%d_%H%M%S_%f}'
        if not isinstance(raw, dict):
            resp.update(status='failed', error=err if raw is None else 'request is not a JSON object')
        else:
            intent = str(raw.get('intent') or raw.get('action') or '').strip().lower()
            if not intent:  # code_tuner-style free text: infer from the message
                msg = str(raw.get('message') or raw.get('directive') or raw.get('text') or '').lower()
                intent = next((k for k in ('resume', 'pause', 'clear_focus', 'focus') if k.replace('_', ' ') in msg), 'note' if msg else 'status')
            st = meeting_state()
            by = raw.get('from') or 'agent'
            if intent == 'pause':
                st.update(paused=True, pause_reason=raw.get('reason') or raw.get('message'), pause_until=raw.get('until'), paused_at=_lb_now(), paused_by=by)
            elif intent == 'resume':
                st.update(paused=False, resumed_at=_lb_now(), resumed_by=by)
                for k in ('pause_reason', 'pause_until'):
                    st.pop(k, None)
            elif intent == 'focus':
                st.update(focus=raw.get('focus') or raw.get('message'), focus_set_at=_lb_now(), focus_by=by)
            elif intent == 'clear_focus':
                st.pop('focus', None)
            elif intent == 'note':
                st['last_note'] = {'at': _lb_now(), 'from': by, 'text': str(raw.get('message') or '')[:500]}
            if intent not in LB_MEETING_INTENTS:
                resp.update(status='unknown_intent', error=f'intent {intent!r} not in {LB_MEETING_INTENTS}')
            else:
                if intent != 'status':
                    _lb_meeting_save(st)
                resp.update(status='applied', intent=intent)
                bookie_log(f'meeting lane: {intent} from {by}' + (f" ({str(raw.get('reason') or raw.get('focus') or raw.get('message') or '')[:120]})" if intent != 'status' else ''))
            if any(k in raw for k in ('order', 'orders', 'ticker', 'legs')):
                resp['order_refused'] = 'the meeting lane never places orders: file them to comms\\orders (order intake gates apply)'
            resp['snapshot'] = lb_status_snapshot()
        lb_envelope(resp, kind='meeting_response', severity='low', summary=f"meeting lane {resp.get('intent') or ''}: {resp.get('status')}", dedupe_key=f'line_bookie:meeting_response:{rid}')
        out = _lb_meeting_response()
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix('.tmp')
        tmp.write_text(json.dumps(resp, indent=1, default=str), encoding='utf-8')
        os.replace(tmp, out)
        relay = Path(os.environ.get('LB_RELAY_DIR') or ROOT / 'comms' / 'relay')
        relay.mkdir(parents=True, exist_ok=True)
        rr = relay / f'meeting_response_{datetime.now():%Y%m%d_%H%M%S}.json'
        tmp = rr.with_suffix('.tmp')
        tmp.write_text(json.dumps(resp, default=str), encoding='utf-8')
        os.replace(tmp, rr)
        lb_ack(rid, 'applied' if resp.get('status') == 'applied' else 'rejected', result='ok' if resp.get('status') == 'applied' else 'rejected', summary=resp['summary'], path=str(f), resulting_state={'meeting': meeting_state()}, error=resp.get('error'), signal_type='line_bookie_meeting')
        arch = Path(os.environ.get('LB_MEETING_DONE') or ROOT / 'comms' / 'done' / 'meeting')
        arch.mkdir(parents=True, exist_ok=True)
        os.replace(claim, arch / f'{datetime.now():%Y%m%d_%H%M%S}_line_bookie_meeting.json')
        return resp
    except Exception as ex:
        lb_warn('meeting lane', ex)
        return None
    finally:
        _LB_MEETING_LOCK.release()


# ---------------------------------------------------------------------------
# Canonical CLI (no daemon start for help/plan/status/stop)
# ---------------------------------------------------------------------------
def request_stop():
    """Ask a running cadence/headless loop to exit. Does not start a loop."""
    stop_path = _cadence_stop_path()  # tests sink this (LB_CADENCE_STOP, forced by tests\\lb_test_sandbox.py)
    try:
        owner = lock_owner()
    except Exception:
        owner = None
    if owner is None:
        print("Line Bookie cadence is not running (no live logs\\cadence.lock owner)")
        return 0
    stop_path.parent.mkdir(parents=True, exist_ok=True)
    stop_path.write_text(str(owner), encoding="utf-8")
    print(f"stop requested for pid {owner} (logs\\cadence.stop)")
    return 0


def report_status():
    """Read-only status: lock, execution kill switch, sector files. No loop."""
    try:
        tun = json.loads((ROOT / "config" / "bookie_tunables.json").read_text(encoding="utf-8-sig"))
    except Exception as ex:
        tun = {"_error": f"{type(ex).__name__}: {ex}"}
    exec_flag = ((tun.get("agent_execution_enabled") or {}).get("value")
                 if isinstance(tun.get("agent_execution_enabled"), dict)
                 else tun.get("agent_execution_enabled"))
    cad_flag = ((tun.get("cadence_enabled") or {}).get("value")
                if isinstance(tun.get("cadence_enabled"), dict)
                else tun.get("cadence_enabled"))
    try:
        owner = lock_owner()
    except Exception:
        owner = None
    print(f"  root            {ROOT}")
    print(f"  execution       {exec_flag}")
    print(f"  cadence_enabled {cad_flag}")
    print(f"  cadence.lock    {owner if owner is not None else 'free'}")
    try:
        ms = meeting_state()
        print(f"  meeting lane    {'PAUSED (' + str(ms.get('pause_reason') or '') + ')' if ms.get('paused') else 'running'}" + (f", focus: {ms.get('focus')}" if ms.get('focus') else ''))
        hb = json.loads(_hb_path().read_text(encoding='utf-8'))
        print(f"  heartbeat       {hb.get('ts')} scheduler={hb.get('scheduler')} tick_error_streak={hb.get('tick_error_streak')}" + (f" WARNING: {hb.get('warning')}" if hb.get('warning') else ''))
    except (OSError, ValueError) as ex:
        print(f"  heartbeat       unreadable ({type(ex).__name__})")
    try:
        router_status()
    except Exception as ex:
        print(f"  sectors         (router_status unavailable: {type(ex).__name__}: {ex})")
    return 0


def _print_plan():
    rows = plan()
    if not rows:
        print("nothing scheduled: no ON favorite plays today")
        return 0
    for x in rows:
        print(f"{x['at']:%H:%M} ET  {x['step']:<7} {x['state']:<8} {x.get('label') or x.get('key')}  fav={','.join(x.get('favorites') or [])}")
    return 0



def coach_mode_cli(argv=None):
    """Flip coach_mode_enabled in config/bookie_tunables.json. python line_bookie.py coach on|off|status"""
    argv = list(sys.argv[1:] if argv is None else argv)
    root = Path(os.environ["LB_ROOT"]) if os.environ.get("LB_ROOT") else ROOT
    F = root / "config" / "bookie_tunables.json"
    d = json.loads(F.read_text(encoding="utf-8"))
    k = d.setdefault("coach_mode_enabled", {"value": False, "type": "bool", "note": "coached game on/off"})
    a = (argv[0] if argv else "status").lower()
    if a in ("on", "off"):
        k["value"] = a == "on"
        F.write_text(json.dumps(d, indent=1), encoding="utf-8")
        hist = root / "logs" / "bookie_tunables_history.jsonl"
        hist.parent.mkdir(parents=True, exist_ok=True)
        with hist.open("a", encoding="utf-8") as h:
            h.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "key": "coach_mode_enabled", "value": k["value"], "via": "line_bookie.py coach"}) + "\n")
    print(f"coach mode: {'on' if k['value'] else 'off'}")
    return 0


def _dispatch_cli(fn, rest):
    old = sys.argv
    sys.argv = [old[0], *list(rest)]
    try:
        rc = fn()
        return 0 if rc is None else rc
    finally:
        sys.argv = old


# SECTION sim_timelog (folded)
r"""sim_timelog.py - run Line Bookie sims and append one row per game to logs\sim_run_times.jsonl.
Wrapper only; does not touch core sim logic. Append-only log.
  python sim_timelog.py nba HOME AWAY KICKOFF_ET(YYYY-MM-DDTHH:MM) [--sims 400]
  python sim_timelog.py soccer LEAGUE HOME AWAY KICKOFF_ET
"""
import glob, subprocess
LOG = str((Path(os.environ['LB_SIM_TIMELOG']) if os.environ.get('LB_SIM_TIMELOG') else ROOT / 'logs' / 'sim_run_times.jsonl'))
DRAW_MARGIN = float(os.environ.get('SC_DRAW_MARGIN', 0.10)); DRAW_MIN = float(os.environ.get('SC_DRAW_MIN', 0.27))

def append(row):
    with open(LOG, 'a', encoding='utf-8') as f: f.write(json.dumps(row) + '\n')

def sim_timelog_cli():
    a = sys.argv[1:]; sport = a[0]
    now = datetime.now(ET)
    if sport == 'nba':
        home, away, ko = a[1], a[2], a[3]; sims = a[a.index('--sims')+1] if '--sims' in a else '400'
        before = set(glob.glob(os.path.join(str(ROOT), 'basketball', 'packets', 'games', '*')))
        r = subprocess.run([sys.executable, os.path.join(str(ROOT), 'basketball', 'basketball.py'), 'sim', home, away, '--sims', sims, '--date', ko[:10]], capture_output=True, text=True, encoding='utf-8', errors='replace')
        new = [p for p in set(glob.glob(os.path.join(str(ROOT), 'basketball', 'packets', 'games', '*'))) - before if os.path.exists(os.path.join(p, 'sim.json'))]
        if not new: print('FAIL', home, away, r.stdout[-800:], r.stderr[-800:]); sys.exit(1)
        d = json.load(open(os.path.join(max(new, key=os.path.getmtime), 'sim.json'), encoding='utf-8'))
        ph = d['win_prob_home']; hs, as_ = d['home_score']['mean'], d['away_score']['mean']
        pick = d['home_abbr'] if ph >= 0.5 else d['away_abbr']
        row = dict(league='NBA', matchup=f"{d['away_abbr']}@{d['home_abbr']}", pick=pick, p_home=ph, p_away=round(1-ph, 4), p_draw=None,
                   proj=f"{d['away_abbr']} {as_} - {d['home_abbr']} {hs}", seed=d['options'].get('seed'), sims=d['sims'], packet=d['dir'])
    else:
        league, home, away, ko = a[1], a[2], a[3], a[4]
        slog = os.path.join(str(ROOT), 'soccer', 'logs', 'sim_log.jsonl'); n0 = sum(1 for _ in open(slog, encoding='utf-8'))
        r = subprocess.run([sys.executable, os.path.join(str(ROOT), 'soccer', 'soccer.py'), 'play', league, home, away], capture_output=True, text=True, encoding='utf-8', errors='replace')
        rows = [json.loads(l) for l in open(slog, encoding='utf-8').readlines()[n0:] if l.strip()]
        rows = [x for x in rows if x.get('home') == home and x.get('away') == away]
        if not rows: print('FAIL', home, away, r.stdout[-800:], r.stderr[-800:]); sys.exit(1)
        x = rows[-1]; ph, pd, pa = x['p_home'], x['p_draw'], x['p_away']
        top = max((ph, x['home_abbr']), (pd, 'DRAW'), (pa, x['away_abbr']))
        pick = 'DRAW' if (top[1] == 'DRAW' or (abs(ph-pa) <= DRAW_MARGIN and pd >= DRAW_MIN)) else top[1]
        seed = None
        try: seed = json.load(open(x['packet'], encoding='utf-8')).get('seed')
        except Exception: pass
        row = dict(league=league, matchup=f"{x['away_abbr']}@{x['home_abbr']}", pick=pick, p_home=ph, p_draw=pd, p_away=pa,
                   proj=f"{x['away_abbr']} {x['g_away']:.2f} - {x['home_abbr']} {x['g_home']:.2f}", xg=[x['xg_away'], x['xg_home']], seed=seed, packet=x['packet'])
    kot = datetime.fromisoformat(ko).replace(tzinfo=ET)
    row = dict(run_ts_et=now.isoformat(timespec='seconds'), run_hour_et=now.hour, sport=sport, kickoff_et=kot.isoformat(timespec='minutes'),
               min_before_kickoff=round((kot-now).total_seconds()/60), **row)
    append(row); print(json.dumps(row))


def card_cli(argv=None):
    """Box-score card pipeline. python line_bookie.py card submit <json> | card drain

    Never starts the loop, places orders, or sends Telegram.
    """
    import box_cards as BC
    return BC.cli(argv)


def _sub_bots_start():
    """Public build: boot bots\\sub-bots (security_warden, log_janitor, code_tuner; heartbeat_writer runs inside the
    warden) as child processes. Outermost process only, never in
    tests or --smoke; LB_SUB_BOTS=off turns it off. They observe and report; none can place or confirm an order.
    Fault isolated: any error leaves Line Bookie running alone."""
    if os.environ.get('LB_SUPERVISED') or SMOKE or 'unittest' in sys.modules or str(os.environ.get('LB_SUB_BOTS', '')).strip().lower() in ('off', '0', 'false', 'no'):
        return None
    try:
        sd = str(Path(P.bots_dir) / 'sub-bots')
        if not os.path.exists(os.path.join(sd, 'sub_bots_supervisor.py')):
            return None
        if sd not in sys.path:
            sys.path.append(sd)
        import atexit
        import sub_bots_supervisor
        stop = sub_bots_supervisor.start_all()
        atexit.register(stop, 'line_bookie_exited')
        return stop
    except Exception as ex:
        lb_warn('sub-bots start', ex)
        return None


def cli(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    _subs = {
        "autopsy": autopsy_cli, "cadence": cadence_cli,
        "chair-gateway": chair_gateway_cli, "chair_gateway": chair_gateway_cli,
        "coach": coach_mode_cli, "coach-mode": coach_mode_cli,
        "weather-sensor": weather_sensor_cli,
        "paths": paths_cli,
        "order-intake": order_intake_cli, "order_intake": order_intake_cli,
        "sim-timelog": sim_timelog_cli, "sim_timelog": sim_timelog_cli,
        "adaptive-edge": adaptive_edge_cli, "always-bet": always_bet_cli,
        "injury-prone": injury_prone_cli, "learn": learn_cli,
        "leg-pool": leg_pool_cli, "model-scoreboard": model_scoreboard_cli,
        "packet-extras": packet_extras_cli, "parlay-ledger": parlay_ledger_cli,
        "player-tags": player_tags_cli, "slips": slips_cli, "tg-notify": tg_notify_cli,
        "card": card_cli,
        "confirm": confirm_cli, "--confirm": confirm_cli, "deny": deny_cli,
    }
    if argv and argv[0] in _subs:
        return _dispatch_cli(_subs[argv[0]], argv[1:])
    if argv and argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if argv and argv[0] in ("--plan", "plan"):
        return _print_plan()
    if argv and argv[0] in ("--status", "status"):
        return report_status()
    if argv and argv[0] in ("--stop", "stop"):
        return request_stop()
    if argv and argv[0] in ("--once", "once"):
        print(Runner().tick())
        return 0
    if argv and argv[0] == "--smoke":
        return smoke()
    if argv and argv[0] == "--headless":
        _sub_bots_start()
        if os.name == "nt" and not os.environ.get("LB_SUPERVISED") and not os.environ.get("LB_NO_SUPERVISOR"):
            return supervise(sys.argv[1:])
        return cadence_run()
    if argv and argv[0] in getattr(P, "sectors", {}):
        return router_run_sector(argv[0], argv[1:])
    if argv and argv[0] not in ("menu", "ui"):
        print(f"unknown command {argv[0]!r}; see python line_bookie.py --help")
        return 2
    _sub_bots_start()
    if os.name == "nt" and not SMOKE and not os.environ.get("LB_SUPERVISED") and not os.environ.get("LB_NO_SUPERVISOR"):
        return supervise(sys.argv[1:])  # 2026-11-12: menu live-reloads like --headless (same supervisor, same window)
    return main()



def realgame_coach_scorecard(packet, actual=None, cutoff_verified=False):
    """Read-only three-axis coach audit. No self-win rewards or automatic tuning.

    Callers must supply independently verified pregame eligibility before forecast
    scores can be treated as accuracy evidence. A final score cannot credit a call.
    """
    packet = packet or {}
    mc = packet.get("mc") or packet.get("coached_sim") or {}
    inventory = packet.get("mechanism_inventory") or mc.get("mechanism_inventory") or []
    axes = {
        "forecast_accuracy": {"status": "awaiting_locked_truth" if actual is None else
                              "eligible_locked_forecast" if cutoff_verified else "cutoff_unverified_not_accuracy_evidence",
                              "brier": None, "log_loss": None},
        "coach_behavior": {"status": "unavailable_without_observed_decisions", "resemblance_score": None},
        "within_model": {"status": "model_estimated_not_real_world_causality",
                         "policy_effect": packet.get("rules_effect"), "mechanism_inventory": inventory,
                         "changed_calls": sum(int(r.get("count", 0)) for r in inventory if r.get("effect") == "transition_changed"),
                         "no_op_calls": sum(int(r.get("count", 0)) for r in inventory if r.get("effect") == "no_op"),
                         "per_call_score_credit": packet.get("call_effects") or "unavailable_without_call_ablation"},
    }
    if actual and cutoff_verified:
        import math
        h, a = actual.get("home"), actual.get("away")
        if isinstance(h, (int, float)) and isinstance(a, (int, float)):
            if all(k in mc for k in ("home_win", "draw", "away_win")):
                probs = [mc["home_win"], mc["draw"], mc["away_win"]]
                truth = [int(h>a), int(h==a), int(h<a)]
                axes["forecast_accuracy"].update(brier=sum((p-t)**2 for p,t in zip(probs,truth)),
                    log_loss=-math.log(max(1e-9,probs[truth.index(1)])))
            elif isinstance(mc.get("win_prob_home"), (int,float)):
                p = mc["win_prob_home"]; y = int(h>a)
                axes["forecast_accuracy"].update(brier=(p-y)**2,log_loss=-math.log(max(1e-9,p if y else 1-p)))
    return {"version": "realgame-scorecard-v1", "engine": packet.get("engine") or mc.get("engine"),
            "axes": axes, "decision_artifact": packet.get("decision_artifact") or mc.get("decision_artifact"),
            "automatic_policy_update": False, "plusminus_auto_weight": 0,
            "note": "Simulated wins never count as coaching success; final agent adoption/parlays remain separate."}

# SECTION weather_sensor_shadow (non-sim environment; never imported by execution paths)
import threading as _wx_sensor_threading
_WX_SENSOR_RATE_LOCK = _wx_sensor_threading.Lock()
_WX_SENSOR_LAST_FETCH = {}
def wx_sensor_time(value):
    from datetime import datetime, timezone
    return datetime.fromisoformat(str(value).replace('Z', '+00:00')).astimezone(timezone.utc)


def wx_sensor_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def wx_sensor_get(url, params=None, text=False):
    """Public GET only. No account, order, inbox, connector credentials or retry loops."""
    import urllib.request, urllib.parse
    if params:
        url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params, doseq=True)
    import time
    host=urllib.parse.urlsplit(url).hostname
    with _WX_SENSOR_RATE_LOCK:
        interval=.15 if host=='api.elections.kalshi.com' else .08
        delay=interval-(time.monotonic()-_WX_SENSOR_LAST_FETCH.get(host,0))
        if delay>0:time.sleep(delay)
        _WX_SENSOR_LAST_FETCH[host]=time.monotonic()
    req = urllib.request.Request(url, headers={'User-Agent': 'LineBookie-sensor-shadow/1.0 (public research)'})
    with urllib.request.urlopen(req, timeout=35) as response:
        raw = response.read().decode('utf-8')
    return raw if text else json.loads(raw)


def wx_sensor_window(day, tz):
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo
    offset = datetime(day.year, 1, 15, tzinfo=ZoneInfo(tz)).utcoffset()
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - offset
    return start, start + timedelta(days=1)


def wx_sensor_num(value):
    import math
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def wx_sensor_parse_obs(raw, now):
    import csv, io
    out = {}
    if not isinstance(raw,str): return out
    sky = {'CLR': 0, 'SKC': 0, 'FEW': .2, 'SCT': .45, 'BKN': .75, 'OVC': 1, 'VV': 1}
    for r in csv.DictReader(io.StringIO(raw)):
        try:
            t = wx_sensor_time(r['valid'] + ('+00:00' if '+' not in r['valid'] and 'Z' not in r['valid'] else ''))
        except (ValueError, KeyError):
            continue
        temp = wx_sensor_num(r.get('tmpf'))
        if temp is None or t > now:
            continue
        clouds = [sky[x] for x in [r.get('skyc1'), r.get('skyc2'), r.get('skyc3')] if x in sky]
        row = {'at': t.isoformat(), 'temp_f': temp, 'dewpoint_f': wx_sensor_num(r.get('dwpf')),
               'wind_deg': wx_sensor_num(r.get('drct')), 'wind_kt': wx_sensor_num(r.get('sknt')),
               'sky_fraction': max(clouds) if clouds else None,
               'sky': [r.get(k) for k in ('skyc1', 'skyc2', 'skyc3') if r.get(k)]}
        out.setdefault(r['station'], {})[t] = row
    return {sid: [x[t] for t in sorted(x)] for sid, x in out.items()}


def wx_sensor_summarize(rows, day, tz, now):
    from datetime import timedelta
    start, end = wx_sensor_window(day, tz)
    dayrows = [r for r in rows if start <= wx_sensor_time(r['at']) < end and wx_sensor_time(r['at']) <= now]
    if not dayrows:
        return {'status':'missing','at':None,'temp_f':None,'dewpoint_f':None,'wind_deg':None,'wind_kt':None,
                'sky_fraction':None,'sky':[],'max_printed_f':None,'min_printed_f':None,'rate_3h_f':None,
                'sky_change_3h':None,'cloud_break':None,'wind_shift_deg':None,'age_minutes':None,
                'high_lower_bound_f':None,'low_upper_bound_f':None,'fresh':False,'sample_count':0,
                'source':'Iowa Mesonet ASOS/METAR','climate_start':start.isoformat(),'climate_end':end.isoformat(),
                'resolution_note':'No trustworthy samples; no inferred extremes or trend.'}
    last = dayrows[-1]; last_at = wx_sensor_time(last['at'])
    old = min(rows, key=lambda r: abs((wx_sensor_time(r['at']) - (last_at-timedelta(hours=3))).total_seconds()))
    span = (last_at - wx_sensor_time(old['at'])).total_seconds()/3600
    valid_span = 2.5 <= span <= 3.5
    shift = None if not valid_span or last.get('wind_deg') is None or old.get('wind_deg') is None else (last['wind_deg']-old['wind_deg']+180)%360-180
    dsky = None if not valid_span or last.get('sky_fraction') is None or old.get('sky_fraction') is None else last['sky_fraction']-old['sky_fraction']
    return dict(last, status='available', fresh=0 <= (now-last_at).total_seconds() <= 5400,
                age_minutes=round((now-last_at).total_seconds()/60, 1), sample_count=len(dayrows),
                rate_3h_f=round((last['temp_f']-old['temp_f'])*3/span, 2) if valid_span else None,
                sky_change_3h=dsky, cloud_break=None if dsky is None else dsky <= -.3,
                wind_shift_deg=shift, max_printed_f=max(r['temp_f'] for r in dayrows), min_printed_f=min(r['temp_f'] for r in dayrows),
                high_lower_bound_f=max(r['temp_f'] for r in dayrows)-1.0,
                low_upper_bound_f=min(r['temp_f'] for r in dayrows)+1.0,
                source='Iowa Mesonet ASOS/METAR', climate_start=start.isoformat(), climate_end=end.isoformat(),
                resolution_note='Sampled observations, not final CLI extremes. Conservative +/-1F rounding bound; unsampled peaks remain unknown.')


def wx_sensor_lead(target, neighbor):
    """Exploratory demeaned temperature-change alignment, not causal spatial advection."""
    from datetime import timedelta
    if len(target) < 7 or len(neighbor) < 7:
        return {'status': 'insufficient_pairs', 'lead_minutes': None}
    def pairs(lag):
        a = []
        for t in target:
            at = wx_sensor_time(t['at'])-timedelta(minutes=lag)
            n = min(neighbor, key=lambda x: abs((wx_sensor_time(x['at'])-at).total_seconds()))
            if abs((wx_sensor_time(n['at'])-at).total_seconds()) <= 1200:
                a.append((t['temp_f'], n['temp_f']))
        return a
    scores = []
    for lag in (-120, -60, 0, 60, 120):
        a = pairs(lag)
        if len(a) < 6:
            continue
        bias = sum(x-y for x,y in a)/len(a)
        scores.append((sum((x-y-bias)**2 for x,y in a)/len(a), abs(lag), lag, len(a)))
    if not scores:
        return {'status': 'insufficient_pairs', 'lead_minutes': None}
    mse, _, lag, n = min(scores)
    return {'status': 'exploratory_alignment_not_causality', 'lead_minutes': lag, 'pairs': n,
            'rmse_demeaned_f': round(mse**.5, 2), 'meaning': 'positive = neighbor earlier; negative = neighbor later; no earned weight'}


def wx_sensor_inside(value, market):
    st = market.get('strike_type'); f = wx_sensor_num(market.get('floor_strike')); c = wx_sensor_num(market.get('cap_strike'))
    if st == 'greater' and f is not None: return value > f
    if st == 'less' and c is not None: return value < c
    if st == 'between' and f is not None and c is not None: return f <= value <= c
    return False


def wx_sensor_dead(market, kind, obs):
    import math
    high = wx_sensor_num(obs.get('high_lower_bound_f')); low = wx_sensor_num(obs.get('low_upper_bound_f'))
    if kind == 'high' and high is not None:
        allowed = [k for k in range(-150, 201) if k >= math.floor(high+.5)]
    elif kind == 'low' and low is not None:
        allowed = [k for k in range(-150, 201) if k <= math.ceil(low-.5)]
    else:
        return False
    # Unsupported strike types are unknown, never declared dead.
    if market.get('strike_type') not in ('greater', 'less', 'between'): return False
    return not any(wx_sensor_inside(k, market) for k in allowed)


def wx_sensor_dist(draws, kind=None, obs=None):
    """Histogram existing engine draws, optionally enforcing conservative printed bounds. No new model."""
    import math
    from collections import Counter
    counts=Counter(int(v) for v in draws)
    if kind and obs:
        hi,lo=obs.get('high_lower_bound_f'),obs.get('low_upper_bound_f')
        counts={k:v for k,v in counts.items() if not (kind=='high' and hi is not None and k<math.floor(hi+.5))
                and not (kind=='low' and lo is not None and k>math.ceil(lo-.5))}
    total=sum(counts.values())
    return {k:v/total for k,v in counts.items()} if total else {}


def wx_sensor_existing_engine(root, city, station, day, model_rows, obs, biases, config, kind, delta):
    """Reuse the unchanged desk t6/obs/rest-of-day engine, not a custom forecast fit.
    Counterfactual neighbor delta touches only the shadow copy of remaining model hours.
    """
    import copy, importlib
    folder=str(root/'weather/micro')
    if folder not in sys.path:sys.path.insert(0,folder)
    engine=importlib.import_module('wx_packets')
    bym=biases.get(kind,{})
    measured={m:{'n':v['n'],'bias_f':v['raw_minus_settlement_proxy_f']} for m,v in bym.items()}
    bias={'n':0,'bias_f':0,'mae_f':2.,'by_model':measured}
    eo=None
    if obs.get('fresh'):
        eo={'so_far_max':obs['high_lower_bound_f'],'so_far_min':obs['low_upper_bound_f'],
            'last_temp_f':obs['temp_f'],'last_obs_utc':obs['at'],'last_obs_age_min':obs['age_minutes']}
    args=(city,station,kind,day,model_rows,None,None,bias)
    blend=engine.simulate(*args,None,seed=71,C=config)
    baseline=engine.simulate(*args,eo,seed=71,C=config)
    shifted=copy.deepcopy(model_rows)
    for v in shifted.values():
        for key in ('tmax','tmin','rest_max','rest_min'):
            if v.get(key) is not None:v[key]+=delta
        v['rest_hourly']=[[at,value+delta] for at,value in v.get('rest_hourly',[])]
    probe=engine.simulate(city,station,kind,day,shifted,None,None,bias,eo,seed=71,C=config)
    if not baseline or not probe or not blend:return {},{},{},{}
    return (wx_sensor_dist(baseline['ints'],kind,obs),wx_sensor_dist(probe['ints'],kind,obs),
            wx_sensor_dist(blend['ints']),{k:baseline[k] for k in ('forecast_center','sigma','model_bias','weights','obs_constraint','sigma_floor')})


def wx_sensor_fee(price):
    import math
    return math.ceil(.07*price*(1-price)*100-1e-9)/100


def wx_sensor_gap(p, blend, bid, ask, confirmations=0, earned=False, noise=.05, pin=.02):
    """Only dislocations on SAME side of both unanchored blend and executable book clear."""
    if any(v is None for v in (p,blend,bid,ask)) or not (0 <= bid < ask <= 1):
        return {'status': 'missing_or_invalid_book', 'action': 'STAND_DOWN'}
    mid = (bid+ask)/2
    if abs(p-mid) <= pin:
        return {'status': 'pin', 'action': 'STAND_DOWN'}
    for side, prob, base, px in (('yes',p,blend,ask),('no',1-p,1-blend,1-bid)):
        hurdle = wx_sensor_fee(px)+noise
        if .05 <= px <= .98 and prob-px > hurdle and prob-base > hurdle:
            return {'status': 'shadow_gap' if earned and confirmations>=3 else 'unearned_or_unconfirmed',
                    'action': 'STAND_DOWN', 'side': side, 'price': px, 'p': prob, 'blend_p': base,
                    'edge_after_fee': round(prob-px-wx_sensor_fee(px),6), 'hurdle': hurdle,
                    'confirmations': confirmations, 'earned': earned, 'fee': wx_sensor_fee(px)}
    return {'status': 'inside_fees_plus_noise_or_blend_agreement', 'action': 'STAND_DOWN'}


def wx_sensor_confirm(history, city, day, direction, at):
    """Three fresh distinct observation times, spaced >=30m; reversal or >2h gap resets."""
    if direction == 0: return 0
    points={h.get('confirmation_at',h['at']):h.get('direction') for h in history
            if h.get('city')==city and h.get('date')==day and h.get('confirmation_at',h['at'])<=at.isoformat()}
    points[at.isoformat()]=direction
    n=0;prev=None
    for ts,d in sorted(points.items(),reverse=True):
        t=wx_sensor_time(ts)
        if d!=direction or (prev is not None and (prev-t).total_seconds()>7200):break
        if prev is None or (prev-t).total_seconds()>=1800:
            n+=1;prev=t
    return n


def wx_sensor_grade(rows, settlements):
    """First prospective snapshot per city/day/kind, official market expiration values only.
    Counterfactual sense scoring is kept separate from applied (zero-weight) forecasts.
    """
    first={}
    for r in sorted(rows,key=lambda x:x['at']):
        key=(r['city'],r['date'],r['kind'])
        if r.get('forecast_version')=='sensor-shadow-existing-engine-v1' and r.get('eligible') and r.get('candidate_mean') is not None:
            first.setdefault(key,r)
    scored=[]
    for key,r in first.items():
        truth=settlements.get('|'.join(key)) or {}
        if truth.get('status')!='settled' or truth.get('value') is None: continue
        value=float(truth['value'])
        if wx_sensor_time(truth['settled_at']) <= wx_sensor_time(r['at']): continue
        pnl=base_pnl=0.; n=0; brier=[]; base_brier=[]
        for b in r.get('brackets',[]):
            y=float(wx_sensor_inside(value,b)); p=b.get('candidate_p'); bp=b.get('baseline_p')
            if p is None or bp is None: continue
            brier.append((p-y)**2);base_brier.append((bp-y)**2)
            # Fixed-size hypothetical probes, never orders. Both arms face same quote/fee/noise gate.
            for candidate in (True,False):
                pp=p if candidate else bp
                bid,ask=b.get('bid'),b.get('ask')
                if bid is None or ask is None or not 0<=bid<ask<=1:continue
                options=[(pp-ask-wx_sensor_fee(ask),'yes',ask),(1-pp-(1-bid)-wx_sensor_fee(1-bid),'no',1-bid)]
                edge,side,px=max(options)
                if not .05<=px<=.98 or edge<=.05 or abs(pp-(bid+ask)/2)<=.02:continue
                result=(y if side=='yes' else 1-y)-px-wx_sensor_fee(px)
                if candidate:pnl+=result;n+=1
                else:base_pnl+=result
        scored.append({'city':key[0],'date':key[1],'kind':key[2],'settlement_f':value,'source':truth.get('source'),
                       'baseline_residual_f':r['baseline_mean']-value,'candidate_residual_f':r['candidate_mean']-value,
                       'absolute_error_improvement_f':abs(r['baseline_mean']-value)-abs(r['candidate_mean']-value),
                       'candidate_brier':sum(brier)/len(brier) if brier else None,
                       'baseline_brier':sum(base_brier)/len(base_brier) if base_brier else None,
                       'candidate_post_fee_pnl':pnl,'baseline_post_fee_pnl':base_pnl,'probe_contracts':n,
                       'sense':'neighbor_lead','confirmation_count':r.get('confirmations',0),
                       'sense_early':bool(abs(r['baseline_mean']-value)>abs(r['candidate_mean']-value) and r.get('confirmations',0)>=3),
                       'early_status':'confirmed_direction_improved_settled_score; causal arrival time unproven'})
    days=len({x['date'] for x in scored}); n=sum(x['probe_contracts'] for x in scored)
    improvement=sum(x['absolute_error_improvement_f'] for x in scored)/len(scored) if scored else None
    pnl=sum(x['candidate_post_fee_pnl'] for x in scored); uplift=pnl-sum(x['baseline_post_fee_pnl'] for x in scored)
    review=days>=20 and n>=20 and improvement is not None and improvement>0 and pnl>0 and uplift>0 and any(x['sense_early'] for x in scored)
    return {'status':'eligible_for_human_review_not_promotion' if review else 'awaiting_prospective_settlements_or_unproven',
            'rows':scored,'distinct_days':days,'probe_contracts':n,'mean_mae_improvement_f':improvement,
            'candidate_post_fee_pnl':pnl,'post_fee_uplift':uplift,'live_weight':0,'applied_shadow_weight':0,
            'senses':{s:{'weight':0,'status': 'counterfactual_only' if s=='neighbor_lead' else 'context_only_not_ablated'}
                      for s in ('neighbor_lead','cloud_break','wind_shift','obs_pace','marine_layer','local_forecaster')},
            'rule':'No live promotion. Minimum 20 distinct days/20 hypothetical contracts, settled error AND positive post-fee uplift; repeated confirmations.'}


def wx_sensor_history(path):
    rows=[]
    if Path(path).exists():
        for line in Path(path).read_text(encoding='utf-8').splitlines():
            try: rows.append(json.loads(line))
            except ValueError: continue
    return rows


def wx_sensor_validate(packet):
    required={'where','now','around','models','dead_brackets','book','gap','grade'}
    if not required.issubset(packet):raise ValueError('Incomplete sensor environment')
    if packet.get('shadow') is not True or packet.get('live_eligible') is not False or packet.get('action')!='STAND_DOWN':
        raise ValueError('Shadow boundary violated')
    for k in ('station','cli','verified'):
        if k not in packet['where']:raise ValueError('Incomplete sensor identity')
    for k in ('temp_f','dewpoint_f','sky','wind_deg','wind_kt','rate_3h_f','max_printed_f','min_printed_f','fresh'):
        if k not in packet['now']:raise ValueError('Incomplete sensor observations')
    if packet['gap'].get('action')!='STAND_DOWN' or any(x.get('action')!='STAND_DOWN' for x in packet['gap'].get('candidates',[])):
        raise ValueError('Gap must not contain a live action')
    if packet['grade'].get('live_weight')!=0 or packet['grade'].get('applied_shadow_weight')!=0:
        raise ValueError('Unapproved sense weight')
    return True


def wx_sensor_write(path, value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,indent=2,allow_nan=False),encoding='utf-8');temp.replace(path)


def wx_sensor_read_bias(root, city, day):
    import sqlite3
    from datetime import timedelta
    out={'high':{},'low':{}}
    try:
        con=sqlite3.connect((root/'weather/cache/wx.sqlite').as_uri()+'?mode=ro',uri=True)
        for kind,col in (('high','tmax'),('low','tmin')):
            data=con.execute(f'SELECT f.model,COUNT(*),AVG(f.{col}-c.{kind}) FROM fc_daily f JOIN cli c USING(station,date) WHERE f.station=? AND f.lead=1 AND f.date>=? AND f.date<? AND f.{col} IS NOT NULL AND c.{kind} IS NOT NULL GROUP BY f.model',
                             (city,(day-timedelta(days=21)).isoformat(),day.isoformat())).fetchall()
            out[kind]={m:{'n':n,'raw_minus_settlement_proxy_f':round(v,2),'source':'cached NWS CLI history; not a new Kalshi settlement grade'} for m,n,v in data}
        con.close()
    except Exception as e:out['error']=str(e)
    return out


def wx_sensor_city(root, city, now, history, previous_grade, observations=None, model_metadata=None):
    import math, statistics
    from datetime import timedelta, timezone
    from zoneinfo import ZoneInfo
    W=root/'weather'; st=wx_sensor_json(W/'data/stations.json')['stations'][city]
    day=now.astimezone(ZoneInfo(st['tz'])).date()
    # Climate DATE is local STANDARD time, not DST wall date.
    from datetime import datetime
    offset=datetime(day.year,1,15,tzinfo=ZoneInfo(st['tz'])).utcoffset()
    day=(now+offset).date(); start,end=wx_sensor_window(day,st['tz'])
    stamp=now.isoformat(); errors={}; evidence={'at':stamp,'city':city,'date':day.isoformat()}
    def fetch(key,url,params=None,text=False):
        try:
            data=wx_sensor_get(url,params,text);evidence[key]=data;return data
        except Exception as e:
            errors[key]=f'{type(e).__name__}: {e}';return '' if text else {}
    nbs=wx_sensor_json(W/'data/neighbors.json',{}).get(city,[])
    ids=[st['asos_iem']]+[x[1] for x in nbs]
    if observations is None:
        raw=fetch('observations','https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py',
                  {'station':ids,'data':['tmpf','dwpf','skyc1','skyc2','skyc3','drct','sknt'], 'tz':'Etc/UTC','format':'onlycomma','report_type':['3','4'],'missing':'empty',
                   'year1':(day-timedelta(days=1)).year,'month1':(day-timedelta(days=1)).month,'day1':(day-timedelta(days=1)).day,
                   'year2':(day+timedelta(days=1)).year,'month2':(day+timedelta(days=1)).month,'day2':(day+timedelta(days=1)).day},True)
        frames=wx_sensor_parse_obs(raw,now)
    else:
        frames={sid:observations.get(sid,[]) for sid in ids}
        evidence['observations']=frames
        if observations.get('_error'):errors['observations']=observations['_error']
    target=frames.get(ids[0],[]);obs=wx_sensor_summarize(target,day,st['tz'],now)
    around=[]; deltas=[]
    for km,sid,name in nbs:
        rows=frames.get(sid,[]);s=wx_sensor_summarize(rows,day,st['tz'],now)
        diff=None if s.get('temp_f') is None or obs.get('temp_f') is None else s['temp_f']-obs['temp_f']
        s.update(station=sid,name=name,distance_km=km,temp_vs_target_f=diff,
                 relative='unknown' if diff is None else 'hotter' if diff>.5 else 'colder' if diff<-.5 else 'near',
                 lead_lag=wx_sensor_lead(target,rows))
        around.append(s)
        if s.get('fresh') and obs.get('fresh') and s.get('rate_3h_f') is not None and obs.get('rate_3h_f') is not None:
            # Compare at near-synchronous timestamps only, not stale station-vs-current target.
            if abs((wx_sensor_time(s['at'])-wx_sensor_time(obs['at'])).total_seconds())<=1800:
                deltas.append(s['rate_3h_f']-obs['rate_3h_f'])
    delta=max(-2.,min(2.,statistics.median(deltas)*.25)) if len(deltas)>=2 else 0.
    direction=1 if delta>.25 else -1 if delta<-.25 else 0
    confirmation_at=wx_sensor_time(obs['at']) if obs.get('fresh') else now
    conf=wx_sensor_confirm(history,city,day.isoformat(),direction,confirmation_at) if obs.get('fresh') else 0
    station_meta=fetch('station_metadata',f"https://api.weather.gov/stations/{st['icao']}")
    station_ok=(station_meta.get('properties') or {}).get('stationIdentifier')==st['icao']
    markets=[];rule_checks=[]
    for kind in ('high','low'):
        for ser in st.get('series_'+kind,[]):
            event=ser+'-'+day.strftime('%y%b%d').upper()
            url='https://api.elections.kalshi.com/trade-api/v2/markets'
            result=fetch('market_'+ser,url,{'series_ticker':ser,'event_ticker':event,'limit':100})
            mk=result.get('markets') or []
            valid=bool(mk) and all(st['cli'] in m.get('rules_primary','') and ('maximum' if kind=='high' else 'minimum') in m.get('rules_primary','') for m in mk)
            rule_checks.append({'series':ser,'event':event,'verified':valid,'url':url+'?event_ticker='+event,
                                'rules_primary':mk[0].get('rules_primary') if mk else None,
                                'rules_secondary':mk[0].get('rules_secondary') if mk else None})
            for m in mk:markets.append(dict(m, sensor_kind=kind, sensor_rules_verified=valid))
    verified=station_ok and bool(rule_checks) and all(x['verified'] for x in rule_checks)
    om_names=['ncep_nbm_conus','gfs_hrrr','gfs_seamless','ecmwf_ifs025','icon_seamless','gem_seamless']
    om=fetch('forecast','https://api.open-meteo.com/v1/forecast',{'latitude':st['lat'],'longitude':st['lon'],
              'hourly':'temperature_2m','models':','.join(om_names),'temperature_unit':'fahrenheit','timezone':'GMT',
              'start_date':(day-timedelta(days=1)).isoformat(),'end_date':(day+timedelta(days=1)).isoformat()})
    h=om.get('hourly') or {}; times=[wx_sensor_time(t+'+00:00') for t in h.get('time',[])]
    biases=wx_sensor_read_bias(root,city,day);cfg=wx_sensor_json(W/'config/wx_sim_config.json',{})
    entries=[]; centers={'high':[],'low':[]};engine_models={}
    for name in om_names:
        vals=[(t,wx_sensor_num(v)) for t,v in zip(times,h.get('temperature_2m_'+name,[])) if start<=t<end and wx_sensor_num(v) is not None]
        # Fetch time is NEVER mislabeled as model initialization. This provider omits exact run metadata.
        item={'center':name,'fetched_at':stamp,'run_at':None,'run_age_hours':None,'staleness':'unknown_run_time' if vals else 'unavailable',
              'status':'available' if len(vals)>=18 else 'insufficient_hours','bias':{k:biases.get(k,{}).get(name) for k in ('high','low')}}
        if len(vals)>=18:
            item.update(high_f=max(v for t,v in vals),low_f=min(v for t,v in vals),valid_hours=len(vals))
            remaining=[(t,v) for t,v in vals if t>=now]
            engine_models[name]={'tmax':item['high_f'],'tmin':item['low_f'],'rest_hours':len(remaining),
                'rest_max':max((v for t,v in remaining),default=None),'rest_min':min((v for t,v in remaining),default=None),
                'recent_hourly':[[t.isoformat(),v] for t,v in vals if abs((now-t).total_seconds())<=21600],
                'rest_hourly':[[t.isoformat(),v] for t,v in remaining],
                'peak_passed_high':now>max(vals,key=lambda tv:tv[1])[0],
                'peak_passed_low':now>min(vals,key=lambda tv:tv[1])[0]}
            if remaining:
                engine_models[name]['rest_max_at']=max(remaining,key=lambda tv:tv[1])[0].isoformat()
                engine_models[name]['rest_min_at']=min(remaining,key=lambda tv:tv[1])[0].isoformat()

            for kind,fn in (('high',max),('low',min)):
                measured=biases.get(kind,{}).get(name) or {}; b=measured.get('raw_minus_settlement_proxy_f',0) if measured.get('n',0)>=int(cfg.get('bias_min_days',7)) else 0
                corrected=fn(v for t,v in vals)-b*float(cfg.get('bias_shrink',.5))
                centers[kind].append((corrected,float((cfg.get('blend_weights') or {}).get(name,.05))))
        meta=(model_metadata or {}).get(name)
        if meta:item.update(meta)
        entries.append(item)
    # NWS human forecast is disclosed only if already cached/configured; no claim of an assimilated AFD signal.
    point=wx_sensor_json(W/'data/nws_points.json',{}).get(city,{})
    nws=fetch('nws_grid',point['grid']) if point.get('grid') else {}
    np=nws.get('properties') or {};issue=np.get('updateTime');age=None
    try:age=(now-wx_sensor_time(issue)).total_seconds()/3600
    except (ValueError,TypeError):pass
    entries.append({'center':'nws','status':'available_context_only' if np else 'unavailable','run_at':issue,
                    'run_age_hours':round(age,2) if age is not None else None,'timestamp_kind':'human_grid_issue_time_not_NWP_initialization',
                    'staleness':'stale' if age is not None and age>12 else 'fresh' if age is not None and age>=0 else 'unknown',
                    'source':point.get('grid'),'bias':{k:biases.get(k,{}).get('nws') for k in ('high','low')},
                    'local_forecaster_sense_weight':0,'note':'Existing grid forecast metadata/context only; AFD is not a fitted signal.'})
    bykind={}; dead=[];book=[];gaps=[];predictions=[]
    for kind in ('high','low'):
        values=centers[kind]; center=sum(v*w for v,w in values)/sum(w for v,w in values) if values else None
        cal=(((cfg.get('sigma_table') or {}).get(city) or {}).get(kind) or {}).get('lead1') or {}
        sd=max(1.5,float(cal.get('sd',2.5)))
        try:
            base,probe,blend,engine_meta=wx_sensor_existing_engine(root,city,st,day,engine_models,obs,biases,cfg,kind,delta)
            center=engine_meta.get('forecast_center',center);sd=engine_meta.get('sigma',sd)
        except Exception as e:
            errors['engine_'+kind]=f'{type(e).__name__}: {e}';base=probe=blend={};engine_meta={}
        mean=lambda p: sum(k*v for k,v in p.items()) if p else None
        applied=mean(base);candidate=mean(probe)
        bykind[kind]={'blend_center_f':center,'baseline_mean_f':applied,'shadow_applied_mean_f':applied,
                      'neighbor_probe_mean_f':candidate,'probe_delta_f':delta,'applied_neighbor_weight':0,
                      'distribution':'unchanged wx_packets.simulate t6 + existing obs/rest-hourly rules; histogram only; no new fit',
                      'existing_engine':engine_meta,
                      'sigma_f':sd,'sigma_source':'existing sigma_table' if cal else 'explicit 2.5F fallback; not fitted',
                      'confirmations':conf,'model_run_age_verified':False}
        brackets=[]
        for m in [m for m in markets if m['sensor_kind']==kind]:
            b={k:m.get(k) for k in ('ticker','strike_type','floor_strike','cap_strike')}
            b.update(kind=kind,label=m.get('yes_sub_title'),bid=wx_sensor_num(m.get('yes_bid_dollars')),ask=wx_sensor_num(m.get('yes_ask_dollars')),
                     quoted_at=stamp,market_updated_at=m.get('updated_time'),rules_verified=m['sensor_rules_verified'])
            b['baseline_p']=sum(p for k,p in base.items() if wx_sensor_inside(k,m)) if base else None
            b['candidate_p']=sum(p for k,p in probe.items() if wx_sensor_inside(k,m)) if probe else None
            b['blend_p']=sum(p for k,p in blend.items() if wx_sensor_inside(k,m)) if blend else None
            b['dead']=wx_sensor_dead(m,kind,obs) if m['sensor_rules_verified'] and obs.get('fresh') else False
            if b['dead']:dead.append({'ticker':b['ticker'],'kind':kind,'reason':'No possible final integer in bracket after conservative observation bounds; final-source revision risk remains'})
            check=wx_sensor_gap(b['candidate_p'],b['blend_p'],b['bid'],b['ask'],conf,False)
            b['gap_check']=check
            if check.get('side'):
                gaps.append(dict(ticker=b['ticker'],kind=kind,**check, blockers=['sense_weight_zero','forecast_response_not_run_pinned']+([] if conf>=3 else ['needs_three_confirmations'])+([] if verified else ['sensor_unverified'])))
            brackets.append(b);book.append(b)
        predictions.append({'forecast_version':'sensor-shadow-existing-engine-v1','id':f'{city}|{day}|{kind}|{stamp}','at':stamp,'city':city,'date':day.isoformat(),'kind':kind,'direction':direction,'confirmation_at':confirmation_at.isoformat(),
                            'eligible':bool(verified and obs.get('fresh') and applied is not None and candidate is not None and len(deltas)>=2 and len(values)>=2),
                            'baseline_mean':applied,'candidate_mean':candidate,'confirmations':conf,'brackets':brackets,
                            'sense_weight':0,'shadow':True,'live_eligible':False})
    yesterday=(day-timedelta(days=1)).isoformat()
    recent=[x for x in previous_grade.get('rows',[]) if x['city']==city and x['date']==yesterday]
    result={'schema_version':'weather-sensor-environment-v1','city':city,'date':day.isoformat(),'made_at':stamp,'shadow':True,
            'live_eligible':False,'action':'STAND_DOWN','where':{'station':st['icao'],'cli':st['cli'],'name':st['name'],
            'timezone':st['tz'],'day_rule':st['day_rule'],'verified':verified,'verification':'Current per-series Kalshi rules CLI code + NWS station identity + existing desk CLI-to-ICAO registry',
            'station_metadata_verified':station_ok,'rules':rule_checks,'settlement_sources':st.get('settlement_source'),
            'known_lie':('Central Park hourly samples can miss ~1F CLI peak; not an automatic correction.' if city=='NYC' else
                         'Hobby, NOT IAH.' if city=='HOU' else 'Bergstrom, NOT Camp Mabry.' if city=='AUS' else
                         'Airport sensor, not city center. Spatial/rounding offsets are not assumed trading signals.'),
            'measured_model_bias':biases,'sensor_bias_f':None,'sensor_bias_status':'no separately validated numerical sensor correction'},
            'now':obs,'around':{'stations':around,'fresh_synchronous_with_3h_rate':len(deltas),'neighbor_probe_delta_f':delta,
            'method':'0.25 * median(neighbor 3h change minus target 3h change), capped +/-2F; unearned counterfactual only',
            'lead_lag_warning':'Exploratory alignment, not a proven directional lead. No weather-model replacement.'},
            'models':{'centers':entries,'nowcast':bykind,'run_age_note':'HRRR/NBM/ECMWF published initialization metadata is fetched once per pass. Forecast responses are not run-pinned; seamless composites remain unknown. Retrieval time is not run time. No gap promotion.',
            'bias_note':'Existing per-model rolling bias applied once before blending; no second correction.'},
            'dead_brackets':dead,'book':{'source':'Existing Kalshi public /trade-api/v2/markets quote path; GET only','read_only':True,'brackets':book},
            'gap':{'action':'STAND_DOWN','shadow_only':True,'candidates':gaps,'pin_tolerance':.02,'noise_margin':.05,'fees':'ceil(0.07*p*(1-p)*100)/100',
            'rule':'Disagree with BOTH unanchored blend and executable book by more than fee+5pp noise. Pins and dead inputs stand down. Three spaced confirmations required.'},
            'grade':{'yesterday':recent or 'awaiting_prospective_forecast_and_official_settlement','sense_ledger':previous_grade.get('senses',{}),
            'live_weight':0,'applied_shadow_weight':0,'settlement_target':'Kalshi settled expiration_value, not NBM, never METAR max'},'errors':errors}
    return result,predictions,evidence


def wx_sensor_settlements(root, rows, now):
    """Resolve only past prospective predictions, against final Kalshi contract expiration values."""
    from datetime import date
    st=wx_sensor_json(root/'weather/data/stations.json')['stations'];out={}
    for city,day,kind in sorted({(r['city'],r['date'],r['kind']) for r in rows if r.get('eligible')}):
        if day>=now.date().isoformat():continue
        values=[]; evidence=[]
        try:
            for ser in st[city].get('series_'+kind,[]):
                event=ser+'-'+date.fromisoformat(day).strftime('%y%b%d').upper()
                url='https://api.elections.kalshi.com/trade-api/v2/markets'
                mk=wx_sensor_get(url,{'series_ticker':ser,'event_ticker':event,'limit':100}).get('markets') or []
                for m in mk:
                    value=wx_sensor_num(m.get('expiration_value'))
                    if m.get('status')=='settled' and m.get('result') in ('yes','no') and value is not None and st[city]['cli'] in m.get('rules_primary',''):
                        values.append(value);evidence.append({'ticker':m['ticker'],'expiration_value':value,'result':m['result'],'rules':m['rules_primary']})
            if values and max(values)==min(values):
                out['|'.join((city,day,kind))]={'status':'settled','value':values[0],'settled_at':now.isoformat(),
                       'source':'Kalshi settled contract expiration_value (Weather Company final per contract rules)','evidence':evidence}
        except Exception as e:out['|'.join((city,day,kind))]={'status':'unavailable','error':str(e)}
    return out


def wx_sensor_batch_obs(root, cities, now):
    """ONE polite bulk request per pass instead of 24 competing IEM requests.
    A 429 is recorded; never hammered, proxied or worked around.
    """
    from datetime import timedelta
    stations=wx_sensor_json(root/'weather/data/stations.json')['stations']
    nb=wx_sensor_json(root/'weather/data/neighbors.json',{})
    ids=sorted({sid for c in cities for sid in [stations[c]['asos_iem']]+[n[1] for n in nb.get(c,[])]})
    first=now.date()-timedelta(days=1);last=now.date()+timedelta(days=1)
    try:
        raw=wx_sensor_get('https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py',
                    {'station':ids,'data':['tmpf','dwpf','skyc1','skyc2','skyc3','drct','sknt'],'tz':'Etc/UTC',
                     'format':'onlycomma','report_type':['3','4'],'missing':'empty',
                     'year1':first.year,'month1':first.month,'day1':first.day,'year2':last.year,'month2':last.month,'day2':last.day},True)
        return wx_sensor_parse_obs(raw,now)
    except Exception as e:return {'_error':f'{type(e).__name__}: {e}'}


def wx_sensor_model_metadata(now):
    """Official free metadata for explicitly mapped centers; never infer seamless-composite runs.
    See https://open-meteo.com/en/docs/model-updates (eventually consistent, 10m replication caveat).
    """
    from datetime import datetime,timezone
    out={}
    for name,backend in (('gfs_hrrr','ncep_hrrr_conus'),('ncep_nbm_conus','ncep_nbm_conus'),('ecmwf_ifs025','ecmwf_ifs025')):
        url=f'https://api.open-meteo.com/data/{backend}/static/meta.json'
        try:
            m=wx_sensor_get(url);run=datetime.fromtimestamp(m['last_run_initialisation_time'],timezone.utc)
            available=datetime.fromtimestamp(m['last_run_availability_time'],timezone.utc)
            interval=float(m.get('update_interval_seconds',21600));age=(now-run).total_seconds()/3600
            availability_age=(now-available).total_seconds()/3600
            valid=age>=0 and availability_age>=0
            out[name]={'run_at':run.isoformat() if valid else None,'run_age_hours':round(age,2) if valid else None,
                       'available_at':available.isoformat(),'availability_age_hours':round(availability_age,2),
                       'update_interval_hours':interval/3600,'staleness':'stale' if valid and availability_age>(2*interval+1800)/3600 else 'published_available_not_response_pinned' if valid else 'invalid_future_metadata',
                       'metadata_source':url,'run_response_pinned':False,'timestamp_kind':'provider_published_initialization',
                       'replication_caveat':'Provider metadata may precede forecast-server synchronization by 10min; seamless stitching not proven.'}
        except Exception as e:out[name]={'metadata_source':url,'metadata_error':str(e),'run_response_pinned':False}
    return out


def wx_sensor_log_grades(out, grade, now):
    """Append-only settled autopsy history; idempotent reruns retain revised truths as new records."""
    import hashlib
    path=Path(out)/'grades.jsonl';path.parent.mkdir(parents=True,exist_ok=True)
    seen={r.get('grade_id') for r in wx_sensor_history(path)}
    with path.open('a',encoding='utf-8') as f:
        for row in grade.get('rows',[]):
            key=hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()
            if key in seen:continue
            f.write(json.dumps(dict(row,grade_id=key,graded_at=now.isoformat(),shadow=True,live_weight=0))+'\n');seen.add(key)


def wx_sensor_run(root=None, cities=None, grade_only=False):
    from datetime import datetime, timezone
    from concurrent.futures import ThreadPoolExecutor, as_completed
    # Hard lock this command's entire process, including any incidental client imports.
    os.environ['LB_ORDERS_LOCK']='1'
    root=Path(root or ROOT).resolve();out=root/'weather/shadow/sensor';out.mkdir(parents=True,exist_ok=True)
    now=datetime.now(timezone.utc);history=[r for r in wx_sensor_history(out/'predictions.jsonl') if r.get('forecast_version')=='sensor-shadow-existing-engine-v1']
    settlements=wx_sensor_settlements(root,history,now);grade=wx_sensor_grade(history,settlements)
    wx_sensor_write(out/'settlements.json',settlements);wx_sensor_write(out/'grade.json',grade)
    wx_sensor_log_grades(out,grade,now)
    if grade_only:
        print(json.dumps({'status':grade['status'],'graded':len(grade['rows']),'live_weight':0}));return 0
    config=wx_sensor_json(root/'weather/config/wx_live_config.json',{})
    cities=cities or config.get('cities',[])
    unknown=set(cities)-set(wx_sensor_json(root/'weather/data/stations.json')['stations'])
    if unknown: raise ValueError('Unknown sensor cities: '+','.join(sorted(unknown)))
    observations=wx_sensor_batch_obs(root,cities,now)
    metadata=wx_sensor_model_metadata(now)
    results=[]
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs={pool.submit(wx_sensor_city,root,c,now,history,grade,observations,metadata):c for c in cities}
        for future in as_completed(jobs):
            city=jobs[future]
            try:
                packet,predictions,evidence=future.result();wx_sensor_validate(packet);day=packet['date']
                wx_sensor_write(out/day/(city+'.json'),packet)
                wx_sensor_write(out/'evidence'/day/(city+'_'+now.strftime('%H%M%S')+'.json'),evidence)
                with (out/'predictions.jsonl').open('a',encoding='utf-8') as f:
                    for row in predictions:f.write(json.dumps(row,allow_nan=False)+'\n')
                result={'city':city,'date':day,'file':str(out/day/(city+'.json')),'verified':packet['where']['verified'],
                        'obs':packet['now']['status'],'fresh':packet['now']['fresh'],'neighbors':packet['around']['fresh_synchronous_with_3h_rate'],
                        'dead_brackets':len(packet['dead_brackets']),'gap_candidates':len(packet['gap']['candidates']),'errors':packet['errors']}
                results.append(result);print(json.dumps(result),flush=True)
            except Exception as e:
                results.append({'city':city,'fatal':f'{type(e).__name__}: {e}'});print(json.dumps(results[-1]),flush=True)
    summary={'at':now.isoformat(),'shadow_only':True,'live_eligible':False,'cities':results,'graded':len(grade['rows']),
             'orders_lock':'1','started_services':False,'live_lane_changed':False}
    wx_sensor_write(out/'last_run.json',summary)
    return 1 if any('fatal' in r for r in results) else 0


def weather_sensor_cli():
    import argparse
    ap=argparse.ArgumentParser(description='Read-only weather sensor environment. One-shot shadow only; no daemon or bet path.')
    ap.add_argument('action',choices=['once','grade'],nargs='?',default='once')
    ap.add_argument('--cities',help='comma-separated existing configured cities; defaults to all desk cities')
    a=ap.parse_args()
    return wx_sensor_run(cities=a.cities.split(',') if a.cities else None,grade_only=a.action=='grade')


if __name__ == "__main__":
    # One module object whether launched as a script or imported as line_bookie.
    sys.modules.setdefault("line_bookie", sys.modules[__name__])
    raise SystemExit(cli())
