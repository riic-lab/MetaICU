"""Extract admission-level demographics and admission context from admissions.csv.

Keep missing values as nulls. AmsterdamUMCdb records nationality, so the
shared ethnicity field remains missing. Admission urgency and origin are
separate categorical features.
"""

import logging

import polars as pl

log = logging.getLogger(__name__)

AGE_BIN_MEDIAN = {
    "18-39": 28.5,
    "40-49": 44.5,
    "50-59": 54.5,
    "60-69": 64.5,
    "70-79": 74.5,
    "80+": 84.5,
}
WEIGHT_BIN_MEDIAN = {
    "59-": 54.5,
    "60-69": 64.5,
    "70-79": 74.5,
    "80-89": 84.5,
    "90-99": 94.5,
    "100-109": 104.5,
    "110+": 114.5,
}
HEIGHT_BIN_MEDIAN = {
    "159-": 154.0,
    "160-169": 164.5,
    "170-179": 174.5,
    "180-189": 184.5,
    "190+": 194.5,
}
# The shared transferred category includes ward transfers here and
# inter-facility transfers in MIMIC-IV. This avoids a cohort-specific
# category. Unknown non-null origins map to other.
ORIGIN_TOP4 = {
    "Verpleegafdeling zelfde ziekenhuis": "transferred",
    "Eerste Hulp afdeling zelfde ziekenhuis": "ed",
    "CCU/IC zelfde ziekenhuis": "icu_ccu",
}
URGENCY_LABEL = {0: "elective", 1: "emergency"}
# Normalize Dutch source labels to the F/M schema shared with MIMIC-IV; blank remains missing.
SEX_LABEL = {"Man": "M", "Vrouw": "F", "": None}

# Fixed vocabularies keep columns stable across splits. The encoder adds a null class.
SEX_CATEGORIES = ["F", "M"]
ETHNIC_CATEGORIES = ["ASIAN", "BLACK", "HISPANIC_LATINO", "OTHER", "WHITE"]
ADM_URGENCY_CATEGORIES = ["elective", "emergency"]
ADM_ORIGIN_CATEGORIES = ["ed", "icu_ccu", "other", "transferred"]
STATIC_CATEGORICAL_VOCAB = {
    "sex": SEX_CATEGORIES,
    "adm_urgency": ADM_URGENCY_CATEGORIES,
    "adm_origin": ADM_ORIGIN_CATEGORIES,
    "ethnic": ETHNIC_CATEGORIES,
}


def extract_static_features(admissions):
    """Return one row per admission using the original demographic and context fields."""
    origin_collapsed = (
        pl.when(pl.col("origin").is_null())
        .then(pl.lit(None, dtype=pl.Utf8))
        .otherwise(
            pl.col("origin").replace_strict(
                ORIGIN_TOP4, default="other", return_dtype=pl.Utf8
            )
        )
    )
    df = admissions.with_columns(
        pl.col("agegroup")
        .replace_strict(AGE_BIN_MEDIAN, default=None, return_dtype=pl.Float64)
        .alias("age"),
        pl.col("weightgroup")
        .replace_strict(WEIGHT_BIN_MEDIAN, default=None, return_dtype=pl.Float64)
        .alias("weight"),
        pl.col("heightgroup")
        .replace_strict(HEIGHT_BIN_MEDIAN, default=None, return_dtype=pl.Float64)
        .alias("height"),
        pl.col("gender").replace_strict(SEX_LABEL, return_dtype=pl.String).alias("sex"),
        pl.col("urgency")
        .replace_strict(URGENCY_LABEL, default=None, return_dtype=pl.Utf8)
        .alias("adm_urgency"),
        origin_collapsed.alias("adm_origin"),
        pl.lit(None, dtype=pl.String).alias("ethnic"),
    )

    out = df.select(
        [
            "admissionid",
            "age",
            "weight",
            "height",
            "sex",
            "adm_urgency",
            "adm_origin",
            "ethnic",
        ]
    )
    for col in [
        "age",
        "weight",
        "height",
        "sex",
        "adm_urgency",
        "adm_origin",
        "ethnic",
    ]:
        log.info(
            f"static feature {col}: {out[col].null_count()} nulls out of {out.height}"
        )
    return out
