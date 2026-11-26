# -*- coding: utf-8 -*-
r"""
providers.py - coach matchups by provider (2026-10-17).

Menu picks each coach's provider: Grok (xAI, default), Claude (Anthropic) or OpenAI.
  gork           Grok vs Gork  ("Gork mode", both xAI - the original setup, default)
  grok_claude    Grok vs Claude
  grok_openai    Grok vs OpenAI
  claude_claude  Claude vs Claude
  openai_openai  OpenAI vs OpenAI
config.json coach.matchup holds the choice. The FIRST provider coaches the coin-flip 'grok side'.
Claude / OpenAI are disabled unless their key is present in the environment or bots\.env
(presence only - keys are never tested or printed here). A matchup whose key is missing, and any
failed Claude/OpenAI call, falls back to Grok (xAI) and is logged (coach_brief.log + coach_sides).

2026-11-13: the fixed pairs above are legacy (compact/legacy briefs). The product path picks the HOME
coach and the AWAY coach separately from REGISTRY (any provider vs any provider, any model id typed in):
config.json coach_matchup.home / .away = {provider, model, persona[, base_url, key_env]}. Grok vs Gork stays
the one-key default. A seat whose key is missing, or any failed non-Grok call, falls back to Grok and is logged.
"""
PROVIDERS = {
    "grok":   {"label": "Grok",   "prov": "xai",       "keys": ["XAI_API_KEY", "GROK_API_KEY", "THEXAIAPI_KEY"],
               "enable": "add XAI_API_KEY to bots\\.env"},
    "claude": {"label": "Claude", "prov": "anthropic", "keys": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"],
               "enable": "add ANTHROPIC_API_KEY to bots\\.env to enable"},
    "openai": {"label": "OpenAI", "prov": "openai",    "keys": ["OPENAI_API_KEY"],
               "enable": "add OPENAI_API_KEY to bots\\.env to enable"},
}
MATCHUPS = [
    ("gork",          "Grok vs Gork (Gork mode)", ("grok", "grok")),
    ("grok_claude",   "Grok vs Claude",           ("grok", "claude")),
    ("grok_openai",   "Grok vs OpenAI",           ("grok", "openai")),
    ("claude_claude", "Claude vs Claude",         ("claude", "claude")),
    ("openai_openai", "OpenAI vs OpenAI",         ("openai", "openai")),
]
DEFAULT = "gork"
SPEC = {"claude": "anthropic:claude", "openai": "openai:gpt"}


def has_key(name):
    """True when the provider's key is present. Presence only; the value is never returned."""
    p = PROVIDERS.get(name)
    if not p:
        return False
    try:
        import brain2
        return bool(brain2._dotenv_lookup(p["keys"]))
    except Exception:                                # noqa: BLE001
        return False


def matchup(mid):
    return next((m for m in MATCHUPS if m[0] == mid), MATCHUPS[0])


def available(mid):
    """(ok, note). Grok-only matchups are always selectable (the xAI key is checked at call time)."""
    _, _, pair = matchup(mid)
    miss = [PROVIDERS[p] for p in set(pair) if p != "grok" and not has_key(p)]
    if miss:
        return False, "; ".join(f"{m['label']}: {m['enable']}" for m in miss)
    return True, ""


def menu_rows(current):
    """[(id, text, enabled)] for the coach matchup menu."""
    rows = []
    for mid, label, _ in MATCHUPS:
        ok, note = available(mid)
        mark = "*" if mid == current else " "
        rows.append((mid, f"{mark} {label}" + ("" if ok else f"   (disabled - {note})"), ok))
    return rows


def specs(mid, sides):
    """(home_spec, away_spec, info). The first provider coaches sides['grok_side']."""
    mid = mid if any(m[0] == mid for m in MATCHUPS) else DEFAULT
    info = {"matchup": mid, "fallback": None}
    ok, note = available(mid)
    if not ok:
        info["fallback"] = f"{mid} unavailable ({note}) -> gork"
        mid = DEFAULT
        info["matchup_used"] = DEFAULT
    first, second = matchup(mid)[2]
    a = "xai:grok" if first == "grok" else SPEC[first]
    b = ("xai:gork" if first == "grok" else "xai:grok") if second == "grok" else SPEC[second]
    gh = sides.get("grok_side") == "home"
    return (a, b, info) if gh else (b, a, info)


def label(spec, persona=None):
    """'xai:grok' -> 'Grok', 'xai:gork' -> 'Gork', 'anthropic:*' -> 'Claude', 'openai:*' -> 'OpenAI'."""
    s = str(spec or "")
    prov, _, tail = s.partition(":")
    if prov == "xai":
        return "Gork" if (tail or persona) == "gork" else "Grok"
    if prov == "anthropic":
        return "Claude"
    if prov == "openai":
        return "OpenAI"
    if prov in ("heuristic", "stub"):
        return "Grok" if persona == "grok" else ("Gork" if persona == "gork" else prov.title())
    if prov in REGISTRY:
        return REGISTRY[prov]["short"]
    return prov.title() or "Coach"


# ── per-side coach identity (2026-11-12): data-driven provider / model / persona ─────
# basketball\config.json "coach_matchup" overrides these. "home"/"away" describe the default seating
# (Grok seat home, Gork seat away); when the coin flip (coach.sides) puts the Grok seat away, the two
# entries swap sides. Renderers read label/model from here; nothing about the coach is hardcoded there,
# so a Bedrock model (e.g. {"provider": "bedrock", "model": "anthropic.claude-sonnet...", "persona": "claude"})
# can be swapped in once coach_brief.call_model has that transport.
COACH_MATCHUP_DEFAULT = {
    "home": {"provider": "xai", "model": "grok-4.7", "persona": "grok"},
    "away": {"provider": "xai", "model": "grok-4.7", "persona": "gork"},
    "timeout_call_seconds": 120,
    # 2026-11-13 per-game coaching budget: 4 same-tip games must fit the T-90..T-60 sims window (30 min)
    "game_deadline_seconds": 360,
    "pregame_call_seconds": 60,
}
PERSONA_LABEL = {"grok": "Grok", "gork": "Gork", "claude": "Claude", "nova": "Nova", "openai": "OpenAI",
                 "anthropic": "Claude", "gemini": "Gemini", "deepseek": "DeepSeek", "mistral": "Mistral", "groq": "Groq",
                 "together": "Together", "openrouter": "OpenRouter", "bedrock": "Bedrock", "ollama_local": "Ollama",
                 "custom": "Custom"}


# ── open coach registry (2026-11-13, owner: "what about openai vs claude? ... other models so ppl dont feel
# locked") ─────────────────────────────────────────────────────────────────────────────────────────────────
# ONE table. Add a provider = add one row. kind:
#   openai     OpenAI-compatible POST {base}/chat/completions (most providers; keeps the code small)
#   anthropic  Anthropic Messages API (coach_brief.call_model's existing transport)
#   bedrock    AWS Bedrock Converse via boto3 (AWS_* keys in bots\.env)
# keys = any ONE of these names unlocks it; also = every one of these must ALSO be present.
# Key VALUES are never returned, printed or logged here - only presence and names.
REGISTRY = {
    "xai":          {"label": "Grok (xAI)", "short": "Grok", "kind": "xai", "personas": ["grok", "gork"],
                     "keys": ["XAI_API_KEY", "GROK_API_KEY", "THEXAIAPI_KEY"], "model": "grok-4.7"},
    "openai":       {"label": "OpenAI", "short": "OpenAI", "kind": "openai", "keys": ["OPENAI_API_KEY"],
                     "base": "https://api.openai.com/v1", "base_env": "OPENAI_BASE_URL", "model": "gpt-4.1-mini"},
    "anthropic":    {"label": "Claude (Anthropic)", "short": "Claude", "kind": "anthropic",
                     "keys": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"], "model": "claude-sonnet-4-5"},
    "gemini":       {"label": "Gemini (Google)", "short": "Gemini", "kind": "openai", "keys": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
                     "base": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "gemini-2.5-flash"},
    "deepseek":     {"label": "DeepSeek", "short": "DeepSeek", "kind": "openai", "keys": ["DEEPSEEK_API_KEY"],
                     "base": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    "mistral":      {"label": "Mistral", "short": "Mistral", "kind": "openai", "keys": ["MISTRAL_API_KEY"],
                     "base": "https://api.mistral.ai/v1", "model": "mistral-large-latest"},
    "groq":         {"label": "Groq (open models)", "short": "Groq", "kind": "openai", "keys": ["GROQ_API_KEY"],
                     "base": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile"},
    "together":     {"label": "Together AI (open models)", "short": "Together", "kind": "openai", "keys": ["TOGETHER_API_KEY"],
                     "base": "https://api.together.xyz/v1", "model": "meta-llama/Llama-3.3-70B-Instruct-Turbo"},
    "openrouter":   {"label": "OpenRouter (any model)", "short": "OpenRouter", "kind": "openai", "keys": ["OPENROUTER_API_KEY"],
                     "base": "https://openrouter.ai/api/v1", "model": "anthropic/claude-sonnet-4.5",
                     "hint": "model = vendor/model, e.g. openai/gpt-4.1, google/gemini-2.5-pro"},
    "bedrock":      {"label": "AWS Bedrock", "short": "Bedrock", "kind": "bedrock",
                     "keys": ["AWS_ACCESS_KEY_ID"], "also": ["AWS_SECRET_ACCESS_KEY"], "region_env": "AWS_REGION",
                     "region": "us-east-1", "model": "amazon.nova-pro-v1:0",
                     "hint": "needs Bedrock model access and quota in your AWS account (pip install boto3)"},
    "ollama_local": {"label": "Ollama (local, no key)", "short": "Ollama", "kind": "openai", "keys": [], "local": True,
                     "base": "http://localhost:11434", "base_env": "OLLAMA_BASE_URL", "base_env_aliases": ["OLLAMA_URL", "OLLAMA_LOCAL_URL"], "model": "llama3.1",
                     "model_env": "OLLAMA_MODEL", "hint": "needs Ollama running on this PC"},
    "custom":       {"label": "Custom OpenAI-compatible", "short": "Custom", "kind": "openai", "keys": [], "custom": True,
                     "base": None, "base_env": "CUSTOM_LLM_BASE_URL", "key_env": "CUSTOM_LLM_API_KEY", "model": None,
                     "hint": "any /v1/chat/completions server: base URL + key env name + model"},
}
ORDER = list(REGISTRY)
QUICK_DEFAULT = {"home": {"provider": "xai", "model": "grok-4.7", "persona": "grok"},
                 "away": {"provider": "xai", "model": "grok-4.7", "persona": "gork"}}


def _base_names(e):
    """base URL env name plus accepted old aliases (Ollama: OLLAMA_BASE_URL, then OLLAMA_URL / OLLAMA_LOCAL_URL)."""
    return [e["base_env"], *e.get("base_env_aliases", [])] if e.get("base_env") else []


def _lookup(names):
    try:
        import brain2
        return brain2._dotenv_lookup(list(names))
    except Exception:                                # noqa: BLE001
        import os
        return next((os.environ[n] for n in names if os.environ.get(n)), None)


# ── seat safety (2026-11-13 review): a typo'd or edited seat can never send an arbitrary env var (e.g. a Kalshi
# key) as a Bearer token, or send a key over plain http to a remote host.
import re as _re
_KEY_ENV_RE = _re.compile(r"^[A-Z][A-Z0-9_]*_API_KEY$")
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "[::1]")


def key_env_ok(name):
    """True for a custom seat key_env: UPPER_SNAKE ending in _API_KEY, never KALSHI*, or none/-/'' (no key)."""
    n = str(name or "").strip()
    if n.lower() in ("none", "-", ""):
        return True
    return bool(_KEY_ENV_RE.match(n)) and not n.upper().startswith("KALSHI")


def base_url_ok(url, allow_local_http=False):
    """https:// only; plain http only to localhost when allow_local_http (ollama_local)."""
    from urllib.parse import urlparse
    try:
        u = urlparse(str(url or "").strip())
    except ValueError:
        return False
    if u.scheme == "https" and u.hostname:
        return True
    return bool(allow_local_http and u.scheme == "http" and (u.hostname or "") in _LOCAL_HOSTS)


def _ollama_base(seat=None):
    b = str((seat or {}).get("base_url") or _lookup(_base_names(REGISTRY["ollama_local"])) or REGISTRY["ollama_local"]["base"]).rstrip("/")
    for suf in ("/api/chat", "/api", "/v1/chat/completions", "/v1"):
        if b.endswith(suf):
            b = b[: -len(suf)]
            break
    return b


_OLLAMA_UP = {}


def _ollama_up(base, timeout=0.6):
    """Cached quick probe of a local Ollama (GET /api/tags). No key involved."""
    import time
    import urllib.request
    hit = _OLLAMA_UP.get(base)
    if hit and time.time() - hit[1] < 30:
        return hit[0]
    try:
        with urllib.request.urlopen(base + "/api/tags", timeout=timeout) as r:
            ok = r.status == 200
    except Exception:                                # noqa: BLE001
        ok = False
    _OLLAMA_UP[base] = (ok, time.time())
    return ok


def default_model(pid):
    e = REGISTRY.get(pid) or {}
    return (_lookup([e["model_env"]]) if e.get("model_env") else None) or e.get("model")


def key_names(pid, seat=None):
    """The env NAMES that unlock a provider (custom: the seat's key_env)."""
    e = REGISTRY.get(pid) or {}
    if e.get("custom"):
        return [str((seat or {}).get("key_env") or e["key_env"])]
    return list(e.get("keys") or []) + list(e.get("also") or [])


def status(pid, seat=None, probe=True):
    """(ready, note). note names the exact missing key/setting; never a value."""
    e = REGISTRY.get(pid)
    if not e:
        return False, f"unknown provider {pid!r}"
    seat = seat or {}
    if e.get("custom"):
        base = seat.get("base_url") or _lookup(_base_names(e))
        kenv = str(seat.get("key_env") or e["key_env"])
        if not key_env_ok(kenv):
            return False, f"key_env {kenv!r} refused (must be NAME_API_KEY and never KALSHI*)"
        if base and not base_url_ok(base):
            return False, "base URL refused (https:// only)"
        miss = []
        if not base:
            miss.append(f"base URL (set it here or {e['base_env']} in bots\\.env)")
        if not seat.get("model"):
            miss.append("model id")
        if kenv.lower() not in ("none", "-", "") and not _lookup([kenv]):
            miss.append(kenv)
        return (not miss), ("ready" if not miss else "missing " + ", ".join(miss))
    if e.get("local"):
        base = _ollama_base(seat)
        if not base_url_ok(base, allow_local_http=True):
            return False, "Ollama base URL refused (https://, or http:// to localhost only)"
        if probe and not _ollama_up(base):
            return False, f"Ollama not running at {base} (no key needed)"
        return True, "ready (no key needed)"
    keys, also = list(e.get("keys") or []), list(e.get("also") or [])
    miss = []
    if keys and not _lookup(keys):
        miss.append(keys[0] + (f" (or {'/'.join(keys[1:])})" if len(keys) > 1 else ""))
    miss += [k for k in also if not _lookup([k])]
    if miss:
        return False, "missing " + " + ".join(miss) + " in bots\\.env"
    return True, "ready" + (f" - note: {e['hint']}" if pid == "bedrock" and e.get("hint") else "")


def seat_label(seat):
    """Who coached: 'Grok', 'Gork', 'Claude', 'Gemini', 'OpenRouter', ... (provider identity, model shown separately)."""
    if seat.get("label"):
        return seat["label"]
    prov, persona = str(seat.get("provider") or ""), str(seat.get("persona") or "").lower()
    if prov == "xai" or persona in PERSONA_LABEL:
        return PERSONA_LABEL.get(persona) or (REGISTRY.get(prov) or {}).get("short") or persona.title() or "Coach"
    return (REGISTRY.get(prov) or {}).get("short") or prov.title() or "Coach"


def seat_text(seat):
    """'Claude (Anthropic) - claude-sonnet-4-5' / 'Gork (xAI, Gork mode) - grok-4.7'."""
    prov = seat.get("provider")
    e = REGISTRY.get(prov) or {}
    if prov == "xai":
        name = "Gork (xAI, Gork mode)" if seat.get("persona") == "gork" else "Grok (xAI)"
    else:
        name = e.get("label") or str(prov)
    return f"{name} - {seat.get('model') or default_model(prov) or 'no model'}"


def is_quick_default(cfg):
    """True when both seats are the original Grok-home / Gork-away setup (any grok model)."""
    h, a = (cfg or {}).get("home") or {}, (cfg or {}).get("away") or {}
    return (h.get("provider"), h.get("persona"), a.get("provider"), a.get("persona")) == ("xai", "grok", "xai", "gork")


def matchup_title(cfg):
    if is_quick_default(cfg) and cfg["home"].get("model") == cfg["away"].get("model") == "grok-4.7":
        return "Grok vs Gork (Gork mode)"
    h, a = cfg.get("home") or {}, cfg.get("away") or {}
    return f"home {seat_label(h)} ({h.get('model') or default_model(h.get('provider'))}) vs away {seat_label(a)} ({a.get('model') or default_model(a.get('provider'))})"


def make_seat(pid, model=None, persona=None, base_url=None, key_env=None):
    """Seat dict saved to config.json coach_matchup.home/away."""
    e = REGISTRY[pid]
    persona = persona if (pid == "xai" and persona in ("grok", "gork")) else ("grok" if pid == "xai" else pid)
    seat = {"provider": pid, "model": (model or "").strip() or default_model(pid), "persona": persona}
    if e.get("custom"):
        seat["base_url"] = (base_url or "").strip() or None
        seat["key_env"] = (key_env or "").strip() or e["key_env"]
        if not key_env_ok(seat["key_env"]):
            raise ValueError(f"key_env {seat['key_env']!r} refused: must be NAME_API_KEY and never KALSHI*")
        if seat["base_url"] and not base_url_ok(seat["base_url"]):
            raise ValueError("base URL refused: https:// only")
    elif pid == "ollama_local" and base_url:
        seat["base_url"] = base_url.strip()
        if not base_url_ok(seat["base_url"], allow_local_http=True):
            raise ValueError("Ollama base URL refused: https://, or http:// to localhost only")
    return seat


def _openai_compat(url, key, model, system, user, temperature, timeout, json_mode=True, extra_headers=None):
    import json
    import urllib.error
    import urllib.request
    url = url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    body = {"model": model, "temperature": temperature,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    h = {"Content-Type": "application/json", **(extra_headers or {})}
    if key:
        h["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as ex:             # some servers reject response_format: retry once without it
        if json_mode and ex.code in (400, 422):
            return _openai_compat(url, key, model, system, user, temperature, timeout, False, extra_headers)
        raise
    return d["choices"][0]["message"]["content"]


def _bedrock(model, system, user, temperature, timeout, seat=None):
    import boto3
    from botocore.config import Config
    e = REGISTRY["bedrock"]
    kw = {"region_name": (seat or {}).get("region") or _lookup([e["region_env"]]) or e["region"],
          "aws_access_key_id": _lookup(["AWS_ACCESS_KEY_ID"]), "aws_secret_access_key": _lookup(["AWS_SECRET_ACCESS_KEY"])}
    tok = _lookup(["AWS_SESSION_TOKEN"])
    if tok:
        kw["aws_session_token"] = tok
    c = boto3.client("bedrock-runtime", config=Config(read_timeout=timeout, connect_timeout=10, retries={"max_attempts": 1}), **kw)
    r = c.converse(modelId=model, system=[{"text": system + "\nReply with ONLY the JSON object."}],
                   messages=[{"role": "user", "content": [{"text": user}]}],
                   inferenceConfig={"maxTokens": 1024, "temperature": temperature})
    return "".join(b.get("text", "") for b in ((r.get("output") or {}).get("message") or {}).get("content") or [])


def call(pid, system, user, model=None, temperature=0.2, timeout=None, seat=None):
    """One coach call through the registry -> (text, model). Raises on failure (callers fall back to Grok + log).
    xai / anthropic stay on coach_brief.call_model's existing transport; everything else goes through here."""
    e = REGISTRY.get(pid)
    if not e:
        raise RuntimeError(f"unknown provider {pid!r}")
    seat = dict(seat or {})
    model = model or seat.get("model") or default_model(pid)
    if not model:
        raise RuntimeError(f"{pid}: no model id set")
    timeout = float(timeout or 120)
    ok, note = status(pid, dict(seat, model=model), probe=False)
    if not ok:
        raise RuntimeError(f"{pid}: {note}")
    if e["kind"] == "bedrock":
        return _bedrock(model, system, user, temperature, timeout, seat), model
    if e["kind"] != "openai":
        raise RuntimeError(f"{pid}: kind {e['kind']} uses coach_brief.call_model")
    if e.get("custom"):
        base = seat.get("base_url") or _lookup(_base_names(e))
        kenv = str(seat.get("key_env") or e["key_env"])
        if not key_env_ok(kenv):
            raise RuntimeError(f"{pid}: key_env {kenv!r} refused (must be NAME_API_KEY and never KALSHI*)")
        key = None if kenv.lower() in ("none", "-", "") else _lookup([kenv])
    elif e.get("local"):
        base, key = _ollama_base(seat) + "/v1", None
    else:
        base = (_lookup(_base_names(e)) if e.get("base_env") else None) or e["base"]
        key = _lookup(e["keys"])
    if not base_url_ok(base, allow_local_http=bool(e.get("local"))):
        raise RuntimeError(f"{pid}: base URL refused (https:// only{', or http:// to localhost' if e.get('local') else ''})")
    hdr = {"HTTP-Referer": "https://localhost/line-bookie", "X-Title": "Line Bookie"} if pid == "openrouter" else None
    return _openai_compat(base, key, model, system, user, temperature, timeout, True, hdr), model


def test_seat(seat, timeout=30):
    """One tiny call ('reply {"ok": true}'). -> (ok, message). Messages are redacted; never contain key values."""
    import time
    t0 = time.time()
    try:
        import coach_brief as CB
        text, model = CB.call_model(seat["provider"], "You are a connectivity check. Reply with ONLY a JSON object.",
                                    'Reply with exactly {"ok": true}', model=seat.get("model"), timeout=timeout, seat=seat)
    except Exception as ex:                          # noqa: BLE001
        try:
            import brain2
            msg = brain2._classify_api_error(ex)[0]
        except Exception:                            # noqa: BLE001
            msg = f"{type(ex).__name__}"
        return False, f"FAIL after {time.time() - t0:.1f}s: {msg[:220]}"
    return True, f"OK in {time.time() - t0:.1f}s ({model}): {str(text).strip()[:60]}"


def _cfg_log(msg):
    try:
        import coach_brief as CB
        CB.log(msg)
    except Exception:                                # noqa: BLE001
        pass


def resolve_seat(seat, seat_persona, check_ready=True):
    """A configured seat -> the seat actually used. Not ready / unknown -> Grok (xAI) with the seat's persona,
    recorded in seat['fallback'] and logged. xai is never pre-checked (its key is checked at call time)."""
    seat = dict(seat)
    prov = seat.get("provider")
    if prov in ("xai", "stub", "heuristic"):
        return seat
    if prov not in REGISTRY:
        why = f"unknown provider {prov!r}"
    elif not check_ready:
        return seat
    else:
        ok, why = status(prov, seat)
        if ok:
            return seat
    fb = {"provider": "xai", "model": default_model("xai"), "persona": seat_persona,
          "fallback": {"from": f"{prov}:{seat.get('model')}", "to": f"xai:{seat_persona}", "error": why}}
    _cfg_log(f"coach seat {prov} ({seat.get('model')}) not usable ({why}) -> fallback Grok xai:{seat_persona}")
    return fb


def coach_matchup(sides=None, config=None, check_ready=True):
    """{'home': {provider, model, persona, label, spec}, 'away': {...}, 'timeout_call_seconds': n}."""
    import copy
    import json
    from pathlib import Path
    cfg = copy.deepcopy(COACH_MATCHUP_DEFAULT)
    if config is None:
        try:
            config = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8")).get("coach_matchup") or {}
        except Exception:                            # noqa: BLE001
            config = {}
    for k, v in (config or {}).items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            if k in ("home", "away") and v.get("provider") and v.get("provider") != cfg[k].get("provider"):
                cfg[k] = dict(v)                     # a different provider: don't inherit the default's model
            else:
                cfg[k].update(v)
        else:
            cfg[k] = v
    cfg["home"] = resolve_seat(cfg["home"], "grok", check_ready)
    cfg["away"] = resolve_seat(cfg["away"], "gork", check_ready)
    seat_home, seat_away = cfg["home"], cfg["away"]
    if sides and sides.get("grok_side") == "away":
        seat_home, seat_away = seat_away, seat_home
    out = {"timeout_call_seconds": cfg.get("timeout_call_seconds", 120),
           "game_deadline_seconds": cfg.get("game_deadline_seconds", 360),
           "pregame_call_seconds": cfg.get("pregame_call_seconds", 60)}
    for side, c in (("home", seat_home), ("away", seat_away)):
        c = dict(c)
        c.setdefault("model", default_model(c.get("provider")))
        c.setdefault("label", seat_label(c))
        c["spec"] = f"{c.get('provider')}:{c.get('persona')}"
        out[side] = c
    return out


def coach_line(side, team, c):
    """'AWAY: DET coached by Gork (grok-4.7)'. Reads only the config fields."""
    s = f"{side.upper()}: {team} coached by {c.get('label') or c.get('persona')} ({c.get('model') or c.get('provider') or 'no model'})"
    fb = c.get("fallback")
    if fb:
        s += f" [fallback from {fb.get('from')}]"
    return s
