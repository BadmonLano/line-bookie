# -*- coding: utf-8 -*-
r"""
sc_venues.py - home ground table for all 106 clubs (2026-10-17, Phase 4b).
club key -> (stadium, lat, lon, roof, surface, (length_m, width_m), tz offset vs UTC in season)
roof: 'open' | 'retractable' | 'closed'  (retractable/closed grounds are weather-exempt)
surface: 'grass' | 'hybrid' | 'turf'     (turf = artificial, MLS mostly)
Coordinates are stadium-level (+-1 km), good enough for weather. Pitch sizes: 105x68 unless noted.
"""
STD = (105, 68)
V = {
    # Serie A (Phase 4c)
    "ac_milan": ("San Siro", 45.478, 9.124, "open", "hybrid", STD, 2),
    "inter_milan": ("San Siro", 45.478, 9.124, "open", "hybrid", STD, 2),
    "as_roma": ("Stadio Olimpico", 41.934, 12.455, "open", "hybrid", STD, 2),
    "lazio_rome": ("Stadio Olimpico", 41.934, 12.455, "open", "hybrid", STD, 2),
    "atalanta": ("Gewiss Stadium", 45.709, 9.681, "open", "hybrid", STD, 2),
    "bologna": ("Stadio Renato Dall'Ara", 44.492, 11.310, "open", "grass", STD, 2),
    "c_unione_venezia": ("Stadio Pier Luigi Penzo", 45.428, 12.364, "open", "grass", (105, 66), 2),
    "cagliari": ("Unipol Domus", 39.200, 9.137, "open", "hybrid", STD, 2),
    "como": ("Stadio Giuseppe Sinigaglia", 45.814, 9.072, "open", "hybrid", (100, 65), 2),
    "fiorentina": ("Stadio Artemio Franchi", 43.781, 11.282, "open", "grass", STD, 2),
    "frosinone": ("Stadio Benito Stirpe", 41.637, 13.351, "open", "hybrid", STD, 2),
    "genoa": ("Stadio Luigi Ferraris", 44.416, 8.953, "open", "hybrid", (105, 66), 2),
    "juventus": ("Allianz Stadium", 45.110, 7.641, "open", "hybrid", STD, 2),
    "lecce": ("Stadio Via del Mare", 40.365, 18.209, "open", "grass", STD, 2),
    "monza": ("U-Power Stadium", 45.583, 9.308, "open", "hybrid", STD, 2),
    "napoli": ("Stadio Diego Armando Maradona", 40.828, 14.193, "open", "hybrid", STD, 2),
    "parma": ("Stadio Ennio Tardini", 44.795, 10.338, "open", "hybrid", STD, 2),
    "sassuolo": ("Mapei Stadium", 44.715, 10.649, "open", "hybrid", STD, 2),
    "torino": ("Stadio Olimpico Grande Torino", 45.042, 7.650, "open", "hybrid", STD, 2),
    "udinese": ("Bluenergy Stadium", 46.082, 13.200, "open", "hybrid", STD, 2),
    # EPL
    "arsenal": ("Emirates Stadium", 51.555, -0.108, "open", "hybrid", STD, 1),
    "aston_villa": ("Villa Park", 52.509, -1.885, "open", "hybrid", STD, 1),
    "bournemouth": ("Vitality Stadium", 50.735, -1.838, "open", "hybrid", STD, 1),
    "brentford": ("Gtech Community Stadium", 51.491, -0.289, "open", "hybrid", STD, 1),
    "brighton": ("Amex Stadium", 50.862, -0.083, "open", "hybrid", STD, 1),
    "chelsea": ("Stamford Bridge", 51.482, -0.191, "open", "hybrid", (103, 67), 1),
    "coventry": ("Coventry Building Society Arena", 52.448, -1.496, "open", "hybrid", STD, 1),
    "crystal_palace": ("Selhurst Park", 51.398, -0.086, "open", "hybrid", (101, 68), 1),
    "everton": ("Hill Dickinson Stadium", 53.426, -3.004, "open", "hybrid", STD, 1),
    "fulham": ("Craven Cottage", 51.475, -0.222, "open", "hybrid", (100, 65), 1),
    "hull": ("MKM Stadium", 53.746, -0.368, "open", "hybrid", STD, 1),
    "ipswich": ("Portman Road", 52.055, 1.145, "open", "hybrid", (102, 68), 1),
    "leeds": ("Elland Road", 53.778, -1.572, "open", "hybrid", STD, 1),
    "liverpool": ("Anfield", 53.431, -2.961, "open", "hybrid", (101, 68), 1),
    "man_city": ("Etihad Stadium", 53.483, -2.200, "open", "hybrid", STD, 1),
    "man_utd": ("Old Trafford", 53.463, -2.291, "open", "hybrid", STD, 1),
    "newcastle": ("St James' Park", 54.976, -1.622, "open", "hybrid", STD, 1),
    "nottm_forest": ("City Ground", 52.940, -1.133, "open", "hybrid", STD, 1),
    "sunderland": ("Stadium of Light", 54.915, -1.388, "open", "hybrid", STD, 1),
    "tottenham": ("Tottenham Hotspur Stadium", 51.604, -0.066, "open", "grass", STD, 1),
    # La Liga
    "alaves": ("Mendizorroza", 42.837, -2.688, "open", "grass", STD, 2),
    "athletic_club": ("San Mames", 43.264, -2.950, "open", "hybrid", STD, 2),
    "atletico_madrid": ("Metropolitano", 40.436, -3.600, "open", "hybrid", STD, 2),
    "barcelona": ("Spotify Camp Nou", 41.381, 2.123, "open", "hybrid", STD, 2),
    "betis_sevilla": ("La Cartuja", 37.416, -6.004, "open", "grass", STD, 2),
    "celta_vigo": ("Balaidos", 42.212, -8.740, "open", "grass", STD, 2),
    "deportivo_coruna": ("Riazor", 43.369, -8.417, "open", "grass", STD, 2),
    "elche": ("Martinez Valero", 38.267, -0.663, "open", "grass", STD, 2),
    "espanyol": ("RCDE Stadium", 41.348, 2.075, "open", "grass", STD, 2),
    "fc_sevilla": ("Ramon Sanchez-Pizjuan", 37.384, -5.971, "open", "grass", STD, 2),
    "getafe": ("Coliseum", 40.326, -3.715, "open", "grass", STD, 2),
    "levante": ("Ciutat de Valencia", 39.495, -0.364, "open", "grass", STD, 2),
    "malaga": ("La Rosaleda", 36.734, -4.426, "open", "grass", STD, 2),
    "osasuna": ("El Sadar", 42.797, -1.637, "open", "grass", STD, 2),
    "racing_santander": ("El Sardinero", 43.476, -3.794, "open", "grass", STD, 2),
    "rayo_vallecano": ("Vallecas", 40.392, -3.659, "open", "grass", (100, 65), 2),
    "real_madrid": ("Santiago Bernabeu", 40.453, -3.688, "retractable", "hybrid", STD, 2),
    "real_sociedad": ("Anoeta", 43.301, -1.974, "open", "hybrid", STD, 2),
    "valencia": ("Mestalla", 39.475, -0.358, "open", "grass", STD, 2),
    "villarreal": ("La Ceramica", 39.944, -0.104, "open", "grass", STD, 2),
    # Bundesliga
    "1_fc_kln": ("RheinEnergieStadion", 50.934, 6.875, "open", "hybrid", STD, 2),
    "bayern_munich": ("Allianz Arena", 48.219, 11.625, "open", "hybrid", STD, 2),
    "borussia_mgladbach": ("Borussia-Park", 51.175, 6.385, "open", "hybrid", STD, 2),
    "dortmund": ("Signal Iduna Park", 51.493, 7.452, "open", "hybrid", STD, 2),
    "fc_augsburg": ("WWK Arena", 48.323, 10.886, "open", "hybrid", STD, 2),
    "fc_union_berlin": ("An der Alten Forsterei", 52.457, 13.568, "open", "grass", STD, 2),
    "frankfurt": ("Deutsche Bank Park", 50.069, 8.646, "retractable", "hybrid", STD, 2),
    "freiburg": ("Europa-Park Stadion", 48.022, 7.830, "open", "hybrid", STD, 2),
    "hamburg": ("Volksparkstadion", 53.587, 9.899, "open", "hybrid", STD, 2),
    "leverkusen": ("BayArena", 51.038, 7.002, "open", "hybrid", STD, 2),
    "mainz": ("Mewa Arena", 49.984, 8.224, "open", "hybrid", STD, 2),
    "rb_leipzig": ("Red Bull Arena", 51.346, 12.348, "open", "hybrid", STD, 2),
    "sc_paderborn_07": ("Home Deluxe Arena", 51.731, 8.711, "open", "grass", STD, 2),
    "schalke_04": ("Veltins-Arena", 51.554, 7.068, "retractable", "grass", STD, 2),
    "stuttgart": ("MHPArena", 48.792, 9.232, "open", "hybrid", STD, 2),
    "sv_07_elversberg": ("Ursapharm-Arena", 49.317, 7.110, "open", "grass", STD, 2),
    "tsg_hoffenheim": ("PreZero Arena", 49.238, 8.888, "open", "hybrid", STD, 2),
    "werder_bremen": ("Weserstadion", 53.066, 8.838, "open", "hybrid", STD, 2),
    # Ligue 1
    "angers": ("Raymond Kopa", 47.461, -0.531, "open", "grass", STD, 2),
    "auxerre": ("Abbe-Deschamps", 47.787, 3.589, "open", "grass", STD, 2),
    "brest": ("Francis-Le Ble", 48.403, -4.462, "open", "grass", STD, 2),
    "le_havre_ac": ("Stade Oceane", 49.499, 0.170, "open", "grass", STD, 2),
    "le_mans": ("MMArena", 47.959, 0.224, "open", "grass", STD, 2),
    "lens": ("Bollaert-Delelis", 50.433, 2.815, "open", "grass", STD, 2),
    "lille": ("Pierre-Mauroy", 50.612, 3.130, "retractable", "hybrid", STD, 2),
    "lorient": ("Moustoir", 47.749, -3.369, "open", "turf", STD, 2),
    "lyon": ("Groupama Stadium", 45.765, 4.982, "open", "hybrid", STD, 2),
    "marseille": ("Velodrome", 43.270, 5.396, "open", "hybrid", STD, 2),
    "monaco": ("Louis II", 43.728, 7.416, "open", "grass", STD, 2),
    "nice": ("Allianz Riviera", 43.705, 7.193, "open", "hybrid", STD, 2),
    "paris_fc": ("Stade Jean-Bouin", 48.843, 2.253, "open", "grass", STD, 2),
    "psg": ("Parc des Princes", 48.841, 2.253, "open", "hybrid", STD, 2),
    "rennes": ("Roazhon Park", 48.108, -1.713, "open", "hybrid", STD, 2),
    "strasbourg": ("La Meinau", 48.560, 7.755, "open", "grass", STD, 2),
    "toulouse": ("Stadium de Toulouse", 43.583, 1.434, "open", "grass", STD, 2),
    "troyes": ("Stade de l'Aube", 48.308, 4.099, "open", "grass", STD, 2),
    # MLS
    "atlanta_united_fc": ("Mercedes-Benz Stadium", 33.755, -84.401, "retractable", "turf", STD, -4),
    "austin_fc": ("Q2 Stadium", 30.388, -97.719, "open", "grass", STD, -5),
    "charlotte_fc": ("Bank of America Stadium", 35.226, -80.853, "open", "turf", STD, -4),
    "chicago": ("Soldier Field", 41.862, -87.617, "open", "grass", STD, -5),
    "colorado": ("Dick's Sporting Goods Park", 39.806, -104.892, "open", "grass", STD, -6),
    "columbus": ("Lower.com Field", 39.968, -83.017, "open", "grass", STD, -4),
    "dallas": ("Toyota Stadium", 33.154, -96.835, "open", "grass", STD, -5),
    "dc_united": ("Audi Field", 38.868, -77.013, "open", "grass", STD, -4),
    "fc_cincinnati": ("TQL Stadium", 39.111, -84.522, "open", "grass", STD, -4),
    "houston": ("Shell Energy Stadium", 29.752, -95.352, "open", "grass", STD, -5),
    "inter_miami": ("Chase Stadium", 26.193, -80.161, "open", "grass", STD, -4),
    "kansas_city": ("Children's Mercy Park", 39.122, -94.823, "open", "grass", STD, -5),
    "lafc": ("BMO Stadium", 34.013, -118.285, "open", "grass", STD, -7),
    "los_angeles": ("Dignity Health Sports Park", 33.864, -118.261, "open", "grass", STD, -7),
    "louis_city_sc": ("Energizer Park", 38.631, -90.211, "open", "grass", STD, -5),
    "minnesota_united_fc": ("Allianz Field", 44.953, -93.165, "open", "grass", STD, -5),
    "montreal": ("Stade Saputo", 45.563, -73.553, "open", "grass", STD, -4),
    "nashville_sc": ("GEODIS Park", 36.130, -86.766, "open", "grass", STD, -5),
    "new_england": ("Gillette Stadium", 42.091, -71.264, "open", "turf", STD, -4),
    "new_york": ("Sports Illustrated Stadium", 40.737, -74.150, "open", "grass", STD, -4),
    "nyc_fc": ("Yankee Stadium", 40.829, -73.926, "open", "grass", (100, 64), -4),
    "orlando_city_sc": ("Inter&Co Stadium", 28.541, -81.389, "open", "grass", STD, -4),
    "philadelphia": ("Subaru Park", 39.832, -75.379, "open", "grass", STD, -4),
    "portland": ("Providence Park", 45.521, -122.692, "open", "turf", (101, 64), -7),
    "real_salt_lake": ("America First Field", 40.583, -111.893, "open", "grass", STD, -6),
    "san_diego_fc": ("Snapdragon Stadium", 32.784, -117.123, "open", "grass", STD, -7),
    "san_jose": ("PayPal Park", 37.351, -121.925, "open", "grass", STD, -7),
    "seattle": ("Lumen Field", 47.595, -122.332, "open", "turf", STD, -7),
    "toronto_fc": ("BMO Field", 43.633, -79.419, "open", "hybrid", STD, -4),
    "vancouver": ("BC Place", 49.277, -123.112, "retractable", "turf", STD, -7),
}
FIELDS = ("stadium", "lat", "lon", "roof", "surface", "dims", "utc")


def get(club):
    v = V.get(club)
    if v:
        return dict(zip(FIELDS, v))
    return _light(club)


def _light(club):
    """Phase 4c: European / cup clubs keep their venue in data\\<tier>\\<club>\\team.json (ESPN venue +
    Open-Meteo geocoding, city level)."""
    try:
        import sc_common as C
        for tier in C.LIGHT:
            tj = C.read_json(C.DATA / tier / club / "team.json", None)
            if not tj:
                continue
            ven = tj.get("venue") or {}
            if ven.get("lat") is None:
                return None
            utc = 0
            try:
                from datetime import datetime
                from zoneinfo import ZoneInfo
                utc = round(datetime.now(ZoneInfo(ven["tz"])).utcoffset().total_seconds() / 3600) if ven.get("tz") else 0
            except Exception:                           # noqa: BLE001
                pass
            return {"stadium": ven.get("stadium"), "lat": ven["lat"], "lon": ven["lon"], "roof": ven.get("roof") or "open",
                    "surface": ven.get("surface") or "grass", "dims": tuple(ven.get("dims") or (105, 68)), "utc": utc,
                    "city": ven.get("city"), "coord_source": ven.get("coord_source")}
    except Exception:                                   # noqa: BLE001
        return None
    return None


def coverage(clubs):
    return sum(1 for c in clubs if c in V), len(clubs)
