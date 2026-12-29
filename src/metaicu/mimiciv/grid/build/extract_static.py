"""Extract demographics and admission context for each MIMIC-IV ICU stay.

Use charted admission weight and height. Keep urgency and origin separate.
MIMIC-IV records the hospital referral source, whereas AmsterdamUMCdb
records the preceding department. The shared icu_ccu category includes
PACU in MIMIC-IV and ICU/CCU in AmsterdamUMCdb. The transferred category
combines inter-facility and within-hospital ward transfers, respectively.

Group reported race into five categories plus missing. An unrecognized
source label raises an error.
"""

import logging

import polars as pl

from .raw_csv import scan_raw_table, admission_filter

log = logging.getLogger(__name__)

WEIGHT_ITEMID = 226512  # Admission Weight (Kg)
HEIGHT_ITEMID = 226730  # Height (cm)
WEIGHT_VALID_RANGE_KG = (30.0, 300.0)
HEIGHT_VALID_RANGE_CM = (100.0, 250.0)

# Group admission types by urgency.
URGENCY_LABEL = {
    "ELECTIVE": "elective",
    "SURGICAL SAME DAY ADMISSION": "elective",
    "AMBULATORY OBSERVATION": "elective",
    "DIRECT OBSERVATION": "elective",
    "OBSERVATION ADMIT": "elective",
    "EU OBSERVATION": "emergency",
    "EW EMER.": "emergency",
    "DIRECT EMER.": "emergency",
    "URGENT": "emergency",
}

# Unmapped origins, including INFORMATION NOT AVAILABLE, use the missing category.
ORIGIN_COLLAPSED = {
    "EMERGENCY ROOM": "ed",
    "PACU": "icu_ccu",
    "TRANSFER FROM HOSPITAL": "transferred",
    "TRANSFER FROM SKILLED NURSING FACILITY": "transferred",
    "AMBULATORY SURGERY TRANSFER": "transferred",
    "CLINIC REFERRAL": "other",
    "PHYSICIAN REFERRAL": "other",
    "PROCEDURE SITE": "other",
    "WALK-IN/SELF REFERRAL": "other",
    "INTERNAL TRANSFER TO OR FROM PSYCH": "other",
}

SEX_CATEGORIES = ["F", "M"]
ADM_URGENCY_CATEGORIES = ["elective", "emergency"]
ADM_ORIGIN_CATEGORIES = ["ed", "icu_ccu", "other", "transferred"]
ETHNIC_CATEGORIES = ["ASIAN", "BLACK", "HISPANIC_LATINO", "OTHER", "WHITE"]
RACE_GROUP_BY_SOURCE_LABEL = {
    None: None,
    "UNKNOWN": None,
    "UNABLE TO OBTAIN": None,
    "PATIENT DECLINED TO ANSWER": None,
    "WHITE": "WHITE",
    "WHITE - OTHER EUROPEAN": "WHITE",
    "WHITE - RUSSIAN": "WHITE",
    "WHITE - EASTERN EUROPEAN": "WHITE",
    "WHITE - BRAZILIAN": "WHITE",
    "BLACK/AFRICAN AMERICAN": "BLACK",
    "BLACK/CAPE VERDEAN": "BLACK",
    "BLACK/CARIBBEAN ISLAND": "BLACK",
    "BLACK/AFRICAN": "BLACK",
    "HISPANIC OR LATINO": "HISPANIC_LATINO",
    "HISPANIC/LATINO - PUERTO RICAN": "HISPANIC_LATINO",
    "HISPANIC/LATINO - DOMINICAN": "HISPANIC_LATINO",
    "HISPANIC/LATINO - GUATEMALAN": "HISPANIC_LATINO",
    "HISPANIC/LATINO - SALVADORAN": "HISPANIC_LATINO",
    "HISPANIC/LATINO - CUBAN": "HISPANIC_LATINO",
    "HISPANIC/LATINO - COLUMBIAN": "HISPANIC_LATINO",
    "HISPANIC/LATINO - MEXICAN": "HISPANIC_LATINO",
    "HISPANIC/LATINO - HONDURAN": "HISPANIC_LATINO",
    "HISPANIC/LATINO - CENTRAL AMERICAN": "HISPANIC_LATINO",
    "ASIAN": "ASIAN",
    "ASIAN - CHINESE": "ASIAN",
    "ASIAN - SOUTH EAST ASIAN": "ASIAN",
    "ASIAN - ASIAN INDIAN": "ASIAN",
    "ASIAN - KOREAN": "ASIAN",
    "OTHER": "OTHER",
    "PORTUGUESE": "OTHER",
    "AMERICAN INDIAN/ALASKA NATIVE": "OTHER",
    "NATIVE HAWAIIAN OR OTHER PACIFIC ISLANDER": "OTHER",
    "SOUTH AMERICAN": "OTHER",
    "MULTIPLE RACE/ETHNICITY": "OTHER",
}
STATIC_CATEGORICAL_VOCAB = {
    "sex": SEX_CATEGORIES,
    "adm_urgency": ADM_URGENCY_CATEGORIES,
    "adm_origin": ADM_ORIGIN_CATEGORIES,
    "ethnic": ETHNIC_CATEGORIES,
}


def _filter_plausible_weight_height(rows: pl.DataFrame) -> pl.DataFrame:
    """Reject implausible raw measurements before calculating each stay's median."""
    return rows.filter(
        (
            (pl.col("itemid") == WEIGHT_ITEMID)
            & pl.col("valuenum").is_between(*WEIGHT_VALID_RANGE_KG, closed="both")
        )
        | (
            (pl.col("itemid") == HEIGHT_ITEMID)
            & pl.col("valuenum").is_between(*HEIGHT_VALID_RANGE_CM, closed="both")
        )
    )


def _extract_weight_height(
    raw_data_dir, admissions, admission_ids, raw_shards_dir=None
):
    lf = scan_raw_table(raw_data_dir, "chartevents", admissions, raw_shards_dir)
    lf = lf.filter(
        pl.col("itemid").is_in([WEIGHT_ITEMID, HEIGHT_ITEMID])
        & admission_filter(admission_ids)
    )
    df = lf.select(["admissionid", "itemid", "valuenum"]).collect(engine="streaming")
    df = _filter_plausible_weight_height(df)
    if df.height == 0:
        return None
    wide = (
        df.group_by(["admissionid", "itemid"])
        .agg(pl.col("valuenum").median().alias("value"))
        .pivot(index="admissionid", on="itemid", values="value")
    )
    rename = {}
    if WEIGHT_ITEMID in wide.columns or str(WEIGHT_ITEMID) in wide.columns:
        rename[
            WEIGHT_ITEMID if WEIGHT_ITEMID in wide.columns else str(WEIGHT_ITEMID)
        ] = "weight"
    if HEIGHT_ITEMID in wide.columns or str(HEIGHT_ITEMID) in wide.columns:
        rename[
            HEIGHT_ITEMID if HEIGHT_ITEMID in wide.columns else str(HEIGHT_ITEMID)
        ] = "height"
    wide = wide.rename(rename)
    for col in ["weight", "height"]:
        if col not in wide.columns:
            wide = wide.with_columns(pl.lit(None, dtype=pl.Float64).alias(col))
    return wide.select(["admissionid", "weight", "height"])


def extract_static_features(
    raw_data_dir, admissions, admission_ids=None, raw_shards_dir=None
):
    """Return one row per stay with age, weight, height, sex, urgency, origin and ethnicity.

    Unmapped admission types default to emergency. Missing measurements
    remain null.
    """
    urgency = pl.col("admission_type").replace_strict(
        URGENCY_LABEL, default="emergency", return_dtype=pl.Utf8
    )
    origin = pl.col("admission_location").replace_strict(
        ORIGIN_COLLAPSED, default=None, return_dtype=pl.Utf8
    )
    df = admissions.with_columns(
        (
            pl.col("admittime").dt.year()
            - pl.col("year_of_birth").cast(pl.Int64, strict=False)
        ).alias("age"),
        pl.when(pl.col("gender") == "")
        .then(None)
        .otherwise(pl.col("gender"))
        .alias("sex"),
        urgency.alias("adm_urgency"),
        origin.alias("adm_origin"),
        pl.col("race")
        .replace_strict(RACE_GROUP_BY_SOURCE_LABEL, return_dtype=pl.String)
        .alias("ethnic"),
    )

    wh = _extract_weight_height(raw_data_dir, admissions, admission_ids, raw_shards_dir)
    if wh is not None:
        df = df.join(wh, on="admissionid", how="left")
    else:
        df = df.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("weight"),
            pl.lit(None, dtype=pl.Float64).alias("height"),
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
