"""Filter numeric observations and output rates before hourly aggregation.

Apply inclusive bounds after unit conversion. Discard readings outside
the bounds so they do not enter the hourly median. These limits screen
for recording artifacts and allow values outside normal clinical ranges.

For example, the 150 mmHg intracranial pressure ceiling excludes sustained
plateaus around 250–300 mmHg in AmsterdamUMCdb item 8835. Treatment
rates have separate source-specific filters.
"""

PERCENT_RANGE = (0.0, 100.0)

# value dropped (treated as missing) if outside [lo, hi]
PLAUSIBLE_RANGE = {
    # hemodynamics / vitals
    "hr": (0.0, 300.0),
    "sbp": (0.0, 300.0),
    "dbp": (0.0, 200.0),
    "map": (0.0, 250.0),
    "cvp": (-10.0, 40.0),
    "icp": (-40.0, 150.0),
    "mpap": (-10.0, 150.0),
    "dpap": (-10.0, 150.0),
    "spap": (-10.0, 150.0),
    "pcwp": (-10.0, 60.0),
    "cout": (0.0, 20.0),
    "resp": (0.0, 100.0),
    "temp": (20.0, 45.0),
    "etco2": (0.0, 100.0),
    "pco2": (0.0, 200.0),
    "po2": (0.0, 700.0),
    "ph": (6.0, 7.8),
    # ventilator mechanics
    # The 1,800 mL limit excludes the separate cluster near 2 L in item 8851.
    "tv": (0.0, 1800.0),
    "peak": (0.0, 80.0),
    "peep": (0.0, 80.0),
    "ps": (0.0, 80.0),
    "plateau": (0.0, 80.0),
    "urine_rate": (0.0, 2000.0),
    # electrolytes / renal
    "na": (90.0, 200.0),
    "k": (1.0, 15.0),
    "cl": (50.0, 200.0),
    "ca": (2.0, 20.0),
    "cai": (0.2, 3.5),
    "mg": (0.0, 15.0),
    "phos": (0.0, 20.0),
    "crea": (0.0, 40.0),
    "bun": (0.0, 300.0),
    # acid-base
    "be": (-40.0, 40.0),
    "bicar": (0.0, 60.0),
    # hematology
    "hgb": (0.0, 25.0),
    "wbc": (0.0, 500.0),
    "plt": (0.0, 3000.0),
    "rbc": (0.0, 10.0),
    "esr": (0.0, 200.0),
    # coagulation
    "ptt": (0.0, 300.0),
    "inr_pt": (0.0, 20.0),
    # liver / pancreas
    "alt": (0.0, 100000.0),
    "ast": (0.0, 100000.0),
    "alp": (0.0, 5000.0),
    "ygt": (0.0, 5000.0),
    "bili": (0.0, 80.0),
    "amyl": (0.0, 20000.0),
    "lip": (0.0, 20000.0),
    "alb": (0.0, 10.0),
    "fgn": (0.0, 2000.0),
    # other labs
    "amm": (0.0, 1000.0),
    "lact": (0.0, 30.0),
    "crp": (0.0, 1000.0),
    "glu": (0.0, 2000.0),
    "ckmb": (0.0, 1000.0),
    "ck": (0.0, 1000000.0),
    "tnt": (0.0, 150.0),
    "tri": (0.0, 150.0),
}


def resolve_bounds(matches):
    """Return inclusive bounds by tag for numeric observations and output rates.

    Use [0, 100] for percentages without explicit bounds. Omit other
    unlisted tags so their values pass through unfiltered.
    """
    bounds = {}
    for tag, info in matches.items():
        if info["reconstruction_type"] not in ("direct_numeric", "derived_output_rate"):
            continue
        if tag in PLAUSIBLE_RANGE:
            bounds[tag] = PLAUSIBLE_RANGE[tag]
        elif (info["target_unit"] or "").strip() == "%":
            bounds[tag] = PERCENT_RANGE
    return bounds
