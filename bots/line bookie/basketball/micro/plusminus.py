"""On-court score accounting and deliberately weak, non-causal coach context."""
import math

CONTEXT_WEIGHT = 0.05
CONTEXT_PM_CAP = 20.0
NOTE = ("Plus/minus is lineup/team-margin context, NOT proof of individual impact. "
        "Simulated pm is not an independent talent signal. Supporting evidence only: "
        "never bench, feature, change minutes, size a bet or move a dial from pm alone. "
        "Missing is unknown, not zero; no automatic pm decision rule.")


def credit(home_box, away_box, home_five, away_five, points, home_scored):
    """Credit the ten identities actually used for THIS scoring event, not a later floor."""
    if not points:
        return
    for box, five in ((home_box, home_five), (away_box, away_five)):
        if len(five) != 5 or len(set(five)) != 5 or any(n not in box for n in five):
            raise ValueError("plus/minus requires five distinct, known players per side")
    delta = points if home_scored else -points
    for name in home_five:
        home_box[name]["pm"] = home_box[name].get("pm", 0) + delta
    for name in away_five:
        away_box[name]["pm"] = away_box[name].get("pm", 0) - delta


def context(rows, source="simulated"):
    """0.05 advisory salience; bounded +/-0.05 context value, ZERO executable dial weight.

    These are not learned weights, impact estimates or a ranking. Raw pm is retained.
    """
    out = []
    for row in rows or []:
        value = row.get("pm", row.get("PM", row.get("+/-")))
        try:
            value = float(value)
            if not math.isfinite(value):
                value = None
        except (TypeError, ValueError):
            value = None
        out.append({"name": row.get("name"), "pm": value,
                    "context_value": (round(CONTEXT_WEIGHT * max(-1.0, min(1.0, value / CONTEXT_PM_CAP)), 4)
                                      if value is not None else None)})
    return {"source": source, "weight": CONTEXT_WEIGHT, "pm_clip": [-CONTEXT_PM_CAP, CONTEXT_PM_CAP],
            "context_value_bounds": [-CONTEXT_WEIGHT, CONTEXT_WEIGHT], "automatic_dial_weight": 0.0,
            "note": NOTE, "players": out}
