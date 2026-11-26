#!/usr/bin/env python3
r"""wx_afd.py - SI read of NWS Area Forecast Discussions with LOCAL Ollama (no paid calls). Paper/backtest only.
    python wx_afd.py fetch --off BOX --from 2026-06-15        IEM AFOS archive -> cache\afd\AFD<off>_raw.txt
    python wx_afd.py read --st BOS --kind high --days 90 [--model qwen3:14b-q4_K_M]   -> cache\afd\signals_<st>_<kind>.jsonl
Per target day D: the latest AFD issued before 6pm local on D-1. Signal: lean vs guidance for D's high (or the D low),
in F (-3..+3), confidence 0-1, factors (sea_breeze, marine_fog, clouds, front, wind_off_water, precip, other)."""
import argparse, json, re, time, urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from wx_common import CACHE, UTC, get_text, stations

AFD = CACHE / "afd"; AFD.mkdir(exist_ok=True)
OLLAMA = "http://127.0.0.1:11434/api/generate"
MODEL = "qwen3:14b-q4_K_M"
MON = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
TZA = {"EDT": -4, "EST": -5, "CDT": -5, "CST": -6, "MDT": -6, "MST": -7, "PDT": -7, "PST": -8}


def fetch(off, start, end=None):
    t = get_text("https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py", {"pil": "AFD" + off, "sdate": start,
                 "edate": end or (date.today() + timedelta(days=1)).isoformat(), "fmt": "text", "limit": "9999"}, timeout=300)
    (AFD / f"AFD{off}_raw.txt").write_text(t, encoding="utf-8")
    return t


def parse(off):
    t = (AFD / f"AFD{off}_raw.txt").read_text(encoding="utf-8")
    out = []
    for chunk in re.split(r"\n(?=\d{3}\s*\nFXUS\d\d )|\x01", t):
        m = re.search(r"\n(\d{1,4}) (AM|PM) ([A-Z]{3}) \w{3} (\w{3}) (\d{1,2}) (\d{4})", chunk)
        if not m or m.group(3) not in TZA:
            continue
        hm = m.group(1).zfill(4); h = int(hm[:-2]) % 12 + (12 if m.group(2) == "PM" else 0)
        loc = datetime(int(m.group(6)), MON[m.group(4).upper()], int(m.group(5)), h, int(hm[-2:]))
        out.append((loc - timedelta(hours=TZA[m.group(3)]), chunk))
    return sorted([(u.replace(tzinfo=UTC), c) for u, c in out], key=lambda x: x[0])


def pick(afds, D, tz):
    cut = datetime(D.year, D.month, D.day, 18, tzinfo=ZoneInfo(tz)).astimezone(UTC) - timedelta(days=1)
    c = [x for x in afds if x[0] <= cut and x[0] > cut - timedelta(hours=14)]
    return c[-1] if c else None


def trim(txt, n=7000):
    keep = []
    for sec in re.split(r"\n(?=\.[A-Z][A-Z /]+\.\.\.)", txt):
        if re.match(r"\.(SYNOPSIS|KEY MESSAGES|NEAR TERM|SHORT TERM|DISCUSSION|UPDATE)", sec.strip()):
            keep.append(sec.strip())
    s = "\n\n".join(keep) or txt
    return re.sub(r"[ \t]+", " ", s)[:n]


def prompt(txt, D, kind, city):
    what = f"the daily HIGH temperature on {D:%A %b %d}" if kind == "high" else f"the daily LOW temperature on {D:%A %b %d} (usually early that morning / the night before)"
    return f"""You read an NWS Area Forecast Discussion for {city}. Target: {what}.
Judge ONLY from the text whether the forecaster expects that temperature to come in WARMER or COOLER than the automated model guidance (NBM/MOS/blends), and why.
Reply with JSON only: {{"lean_f": number from -3 to 3 (positive = warmer than guidance, 0 = follows guidance or not discussed), "confidence": 0-1, "factors": list from ["sea_breeze","marine_fog","clouds","front","wind_off_water","precip","heat","cold_air","other"], "quote": "<=20 words from the text supporting the lean"}}

AFD:
{txt}"""


def ask(p, model=MODEL, timeout=300):
    body = json.dumps({"model": model, "prompt": p, "stream": False, "format": "json", "think": False,
                       "options": {"temperature": 0, "num_ctx": 8192}}).encode()
    t0 = time.time()
    with urllib.request.urlopen(urllib.request.Request(OLLAMA, body, {"Content-Type": "application/json"}), timeout=timeout) as r:
        d = json.loads(r.read())
    try:
        j = json.loads(d.get("response") or "{}")
    except Exception:
        j = {}
    return j, time.time() - t0


def read(st, kind, days, model):
    S = stations()["stations"][st]; off = S["wfo"]
    afds = parse(off)
    path = AFD / f"signals_{st}_{kind}.jsonl"
    done = {json.loads(l)["date"] for l in path.open(encoding="utf-8")} if path.exists() else set()
    D0 = date.today() - timedelta(days=1)
    n = 0
    for i in range(days):
        D = D0 - timedelta(days=i)
        if D.isoformat() in done:
            continue
        a = pick(afds, D, S["tz"])
        if not a:
            continue
        j, dt = ask(prompt(trim(a[1]), D, kind, S["name"]), model)
        rec = {"date": D.isoformat(), "afd_utc": a[0].isoformat(), "model": model, "secs": round(dt, 1),
               "lean_f": float(max(-3, min(3, float(j.get("lean_f", 0) or 0)))) if isinstance(j.get("lean_f", 0), (int, float, str)) and str(j.get("lean_f", 0)).replace('.', '', 1).lstrip('-').isdigit() else 0.0,
               "confidence": float(j.get("confidence", 0) or 0) if str(j.get("confidence", 0)).replace('.', '', 1).isdigit() else 0.0,
               "factors": j.get("factors") if isinstance(j.get("factors"), list) else [], "quote": str(j.get("quote", ""))[:200]}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        n += 1
        if n % 10 == 0:
            print(f"{st} {kind}: {n} read, last {dt:.1f}s", flush=True)
    print(f"{st} {kind}: {n} new, cache {path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("job", choices=["fetch", "read"]); ap.add_argument("--off"); ap.add_argument("--from", dest="start", default="2026-06-15")
    ap.add_argument("--st"); ap.add_argument("--kind", default="high"); ap.add_argument("--days", type=int, default=90); ap.add_argument("--model", default=MODEL)
    a = ap.parse_args()
    if a.job == "fetch":
        print(len(fetch(a.off, a.start)))
    else:
        read(a.st, a.kind, a.days, a.model)
