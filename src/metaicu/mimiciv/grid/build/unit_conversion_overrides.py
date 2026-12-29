"""Convert MIMIC-IV observations and treatment rates to the shared target units.

FiO2 items 223835 and 229280 mix fractions and percentages. Multiply
readings at or below 1.5 by 100 before applying percentage bounds.
Keep values from item 229841 on their recorded percentage scale.
"""

CONDITIONAL_PERCENT_ITEMIDS = {("fio2", 223835), ("fio2", 229280)}
CONDITIONAL_PERCENT_THRESHOLD = 1.5

# The rate unit can vary within an item ID. Multiply the listed per-kg
# rates by patient weight and the mass conversion factor before aggregation.
# Unlisted units pass through, including rare propofol rates in mg/hour
# and heparin rates in units/kg/hour or units/min.
PER_KG_RATE_MASS_SCALE = {
    ("norepi", 221906): {"mcg/kg/min": 1.0, "mg/kg/min": 1000.0},
    ("dobu", 221653): {"mcg/kg/min": 1.0},
    ("dopa", 221662): {"mcg/kg/min": 1.0},
    ("epi", 221289): {"mcg/kg/min": 1.0},
    ("milrin", 221986): {"mcg/kg/min": 1.0},
    ("prop", 222168): {"mcg/kg/min": 1.0},
}

# Aminophylline is recorded per kg and per hour, while the shared theophylline target is an
# absolute mg/min rate. The factor combines hour->minute conversion with the weight expansion.
PER_KG_RATE_TIME_SCALE = {
    ("teophyllin", 221342): {"mg/kg/hour": 1.0 / 60.0},
}

# Convert vasopressin from units/hour to units/min without a weight adjustment.
RATE_TIME_SCALE = {
    ("adh", 222315): {"units/hour": 1.0 / 60.0},
}
