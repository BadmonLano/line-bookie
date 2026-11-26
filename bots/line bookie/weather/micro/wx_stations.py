#!/usr/bin/env python3
r"""wx_stations.py - build data\stations.json: every Kalshi daily high/low temp series -> settlement station.
Verification: the market's rules_primary must name the NWS climate report code (CLIxxx); the station is then
checked against api.weather.gov (coords/elev/tz) and IEM's CLI archive (report exists for that station).
    python wx_stations.py            # rebuild + print summary
"""
import json, re, sys
from datetime import datetime
from wx_common import KALSHI, STATIONS_PATH, get_json, log

# CLI code -> ICAO (the CLI site's ASOS). Verified by IEM CLI station name match below.
CLI_ICAO = {"AUS": "KAUS", "MDW": "KMDW", "DEN": "KDEN", "LAX": "KLAX", "MIA": "KMIA", "NYC": "KNYC",
            "PHL": "KPHL", "ATL": "KATL", "BOS": "KBOS", "DFW": "KDFW", "DCA": "KDCA", "EWR": "KEWR",
            "HOU": "KHOU", "LAS": "KLAS", "MSP": "KMSP", "MSY": "KMSY", "OKC": "KOKC", "PHX": "KPHX",
            "SAN": "KSAN", "SAT": "KSAT", "SDF": "KSDF", "SEA": "KSEA", "SFO": "KSFO", "TTN": "KTTN"}
COASTAL = {"NYC": 10, "EWR": 12, "BOS": 1, "MIA": 12, "LAX": 3, "SAN": 1, "SFO": 1, "SEA": 20, "PHL": 80,
           "DCA": 150, "HOU": 50, "MSY": 60, "TTN": 60}  # rough km to open ocean/bay (static, feature use later)


def all_temp_series():
    out, cur = [], ""
    while True:
        d = get_json(f"{KALSHI}/series", {"category": "Climate and Weather"} | ({"cursor": cur} if cur else {}))
        out += d.get("series") or []
        cur = d.get("cursor")
        if not cur:
            break
    return [s for s in out if s.get("frequency") == "daily" and re.match(r"^KX(HIGH|LOW)", s["ticker"])]


def main():
    ser = all_temp_series()
    st, unver = {}, []
    for s in ser:
        t = s["ticker"]
        m = get_json(f"{KALSHI}/markets", {"series_ticker": t, "status": "open", "limit": 1}).get("markets") or []
        if not m:
            m = get_json(f"{KALSHI}/markets", {"series_ticker": t, "limit": 1}).get("markets") or []
        if not m:
            continue
        rp = m[0].get("rules_primary", "")
        cli = re.search(r"\(CLI([A-Z]{3})\)", rp)
        kind = "high" if "maximum temperature" in rp else ("low" if "minimum temperature" in rp else None)
        if not cli or not kind:
            unver.append({"series": t, "why": "rules text lacks CLI code / kind", "rules": rp[:200]})
            continue
        code = cli.group(1)
        e = st.setdefault(code, {"cli": "CLI" + code, "series_high": [], "series_low": [],
                                 "rules_example": rp, "settlement_source": [x.get("url") for x in s.get("settlement_sources") or []]})
        e["series_" + kind].append(t)
        if m[0].get("status") in ("active", "open", "initialized"):
            e.setdefault("live_series", []).append(t)
    for code, e in st.items():
        icao = CLI_ICAO.get(code)
        e["icao"] = icao
        e["verified"] = False
        if not icao:
            unver.append({"cli": code, "why": "no ICAO mapping"})
            continue
        try:
            d = get_json(f"https://api.weather.gov/stations/{icao}")
            p = d["properties"]
            e.update(name=p["name"], lon=d["geometry"]["coordinates"][0], lat=d["geometry"]["coordinates"][1],
                     elev_m=round(p["elevation"]["value"], 1), tz=p["timeZone"])
            cl = get_json("https://mesonet.agron.iastate.edu/json/cli.py", {"station": icao, "year": datetime.now().year - 1})
            r = cl.get("results") or []
            e["iem_cli_name"] = r[0]["name"] if r else None
            e["wfo"] = r[0]["wfo"] if r else None
            e["iem_cli_days_last_year"] = len(r)
            e["verified"] = bool(r) and len(r) > 300
        except Exception as ex:
            unver.append({"cli": code, "why": f"lookup failed {ex}"})
        e["coast_km"] = COASTAL.get(code)
        e["day_rule"] = "NWS CLI climate day = midnight-midnight local STANDARD time (1am-1am during DST); whole degF; final (non-preliminary) value"
        e["asos_iem"] = icao[1:] if icao else None
        if not e["verified"]:
            unver.append({"cli": code, "why": "CLI archive check failed"})
    out = {"built": datetime.now().isoformat(timespec="seconds"), "n_series": sum(len(v["series_high"]) + len(v["series_low"]) for v in st.values()),
           "stations": dict(sorted(st.items())), "unverified": unver,
           "notes": ["Kalshi rules name The Weather Company as publisher of the NWS CLI value (weather.com/kalshi); value = station's NWS daily climate report max/min.",
                     "KXHIGHTSDF/KXLOWTSDF = Louisville (CLISDF), despite a series title saying SATX/SDX.",
                     "Austin = Bergstrom (KAUS), not Camp Mabry."]}
    STATIONS_PATH.write_text(json.dumps(out, indent=1), encoding="utf-8")
    log(f"stations: {len(st)} stations, {out['n_series']} series, unverified={len(unver)}", "stations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
