"""Map AmsterdamUMCdb treatment records to per-drug rate formulas and units.

Use recorded rates for vasopressors. For dose-based rates divide dose by
duration in minutes, then apply the specified time and unit conversions.
Ultrafiltration uses the recorded numeric value. The factor converts
equivalent drugs to the target scale.
"""

TREATMENT_RATE_MATCHES = {
    "ufilt": [
        # Item 8805 combines routes that cannot be separated in the raw table.
        # Use the hourly median to limit the influence of zero-valued records.
        {
            "table": "numericitems",
            "itemid": 8805,
            "formula": "raw_value_numericitems",
            "factor": 1.0,
        },
    ],
    "dobu": [
        {
            "table": "drugitems",
            "itemid": 7178,
            "ordercategoryid": 65,
            "formula": "raw_rate",
            "factor": 1.0,
        },
    ],
    "norepi": [
        {
            "table": "drugitems",
            "itemid": 7229,
            "ordercategoryid": 65,
            "formula": "raw_rate",
            "factor": 1.0,
        },
    ],
    "epi": [
        {
            "table": "drugitems",
            "itemid": 6818,
            "ordercategoryid": 65,
            "formula": "raw_rate",
            "factor": 1.0,
        },
    ],
    "dopa": [
        {
            "table": "drugitems",
            "itemid": 7179,
            "ordercategoryid": 65,
            "formula": "raw_rate",
            "factor": 1.0,
        },
    ],
    "teophyllin": [
        {
            "table": "drugitems",
            "itemid": 13000,
            "ordercategoryid": 65,
            "formula": "dose_over_duration",
            "factor": 1.0,
        },
        {
            "table": "drugitems",
            "itemid": 7023,
            "ordercategoryid": 65,
            "formula": "dose_over_duration",
            "factor": 0.8,
        },
    ],
    "hep": [
        {
            "table": "drugitems",
            "itemid": 7930,
            "ordercategoryid": 65,
            "formula": "dose_over_duration_x60",
            "factor": 1.0,
        },
    ],
    "prop": [
        {
            "table": "drugitems",
            "itemid": 7480,
            "ordercategoryid": 65,
            "formula": "dose_over_duration_x1000",
            "factor": 1.0,
        },
    ],
    "benzdia": [
        {
            "table": "drugitems",
            "itemid": 7194,
            "ordercategoryid": 65,
            "formula": "dose_over_duration_x60",
            "factor": 1.0,
        },
        # For item 7194, only category 65 records continuous syringe infusions.
        # Categories 23 and 29 record boluses or non-IV doses with a one-second duration.
        {
            "table": "drugitems",
            "itemid": 7165,
            "ordercategoryid": 65,
            "formula": "dose_over_duration_x60",
            "factor": 2.0,
        },
        {
            "table": "drugitems",
            "itemid": 7170,
            "ordercategoryid": 65,
            "formula": "dose_over_duration_x60",
            "factor": 0.4,
        },
    ],
    "loop_diur": [
        {
            "table": "drugitems",
            "itemid": 7244,
            "ordercategoryid": 65,
            "formula": "dose_over_duration_x60",
            "factor": 1.0,
        },
        {
            "table": "drugitems",
            "itemid": 6882,
            "ordercategoryid": 65,
            "formula": "dose_over_duration_x60",
            "factor": 40.0,
        },
    ],
}

TARGET_UNITS = {
    "ufilt": "ml",
    "dobu": "mcg/min",
    "norepi": "mcg/min",
    "epi": "mcg/min",
    "dopa": "mcg/min",
    "teophyllin": "mg/min",
    "hep": "U/h",
    "prop": "mcg/min",
    "benzdia": "mg/h",
    "loop_diur": "mg/h",
}

# Short intervals amplify dose rounding errors. Exclude durations up to
# 60 seconds, including one-second bolus records, and discard rates outside
# [0, RATE_CEILING] in the target units before hourly aggregation.
# These limits filter recording errors. They are not dosing recommendations.
MIN_DURATION_SECONDS = {
    "benzdia": 60.0,
    "hep": 60.0,
    "loop_diur": 60.0,
    "prop": 60.0,
    "dobu": 60.0,
    "norepi": 60.0,
    "epi": 60.0,
    "dopa": 60.0,
    "teophyllin": 60.0,
}
RATE_CEILING = {
    "benzdia": 150.0,
    "hep": 10000.0,
    "prop": 1000.0,
    "loop_diur": 240.0,
    "dobu": 6000.0,
    "norepi": 750.0,
    "epi": 300.0,
    "dopa": 15000.0,
    "teophyllin": 50.0,
}
