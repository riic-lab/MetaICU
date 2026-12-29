"""Aggregate treatment rates by ICU stay, tag and hour.

Convert inputevents rates to the configured units and average the rates
of records overlapping each hour. For ultrafiltration use the median
of the point measurements in chartevents.
"""

import logging

import polars as pl

from .raw_csv import scan_raw_table, admission_filter
from .unit_conversion_overrides import (
    PER_KG_RATE_MASS_SCALE,
    PER_KG_RATE_TIME_SCALE,
    RATE_TIME_SCALE,
)

HOUR_MS = 3_600_000
log = logging.getLogger(__name__)


def _apply_rate_unit_conversions(df):
    """Convert rates by tag, item ID and recorded unit.

    For weight-normalized rates multiply by patient weight and the unit factor.
    Time-only conversions use the factor alone. Unmapped units pass through.
    """
    for (tag, itemid), scale_map in PER_KG_RATE_MASS_SCALE.items():
        for rateuom, mass_scale in scale_map.items():
            mask = (
                (pl.col("tag") == tag)
                & (pl.col("itemid") == itemid)
                & (pl.col("rateuom") == rateuom)
            )
            n = df.filter(mask).height
            if n:
                df = df.with_columns(
                    pl.when(mask)
                    .then(pl.col("rate") * mass_scale * pl.col("patientweight"))
                    .otherwise(pl.col("rate"))
                    .alias("rate")
                )
                log.info(
                    f"{tag} itemid {itemid}: converted {n} per-kg rows (rateuom={rateuom}, "
                    f"mass_scale={mass_scale}) to absolute rate via x patientweight"
                )
    for (tag, itemid), scale_map in PER_KG_RATE_TIME_SCALE.items():
        for rateuom, rate_scale in scale_map.items():
            mask = (
                (pl.col("tag") == tag)
                & (pl.col("itemid") == itemid)
                & (pl.col("rateuom") == rateuom)
            )
            n = df.filter(mask).height
            if n:
                df = df.with_columns(
                    pl.when(mask)
                    .then(pl.col("rate") * rate_scale * pl.col("patientweight"))
                    .otherwise(pl.col("rate"))
                    .alias("rate")
                )
                log.info(
                    f"{tag} itemid {itemid}: converted {n} per-kg/time rows "
                    f"(rateuom={rateuom}, rate_scale={rate_scale}) via x patientweight"
                )
    for (tag, itemid), scale_map in RATE_TIME_SCALE.items():
        for rateuom, scale in scale_map.items():
            mask = (
                (pl.col("tag") == tag)
                & (pl.col("itemid") == itemid)
                & (pl.col("rateuom") == rateuom)
            )
            n = df.filter(mask).height
            if n:
                df = df.with_columns(
                    pl.when(mask)
                    .then(pl.col("rate") * scale)
                    .otherwise(pl.col("rate"))
                    .alias("rate")
                )
                log.info(
                    f"{tag} itemid {itemid}: converted {n} rows (rateuom={rateuom}, "
                    f"scale={scale}) to target time base"
                )
    return df


def _collect_matches(matches):
    """Return separate (tag, itemid) pairs for inputevents and chartevents."""
    inputevents_pairs, chartevents_pairs = [], []
    for tag, info in matches.items():
        if info["reconstruction_type"] != "treatment_rate":
            continue
        for m in info["keep_matches"]:
            table = m["table"]
            itemid = int(m["itemid"])
            if table == "inputevents":
                inputevents_pairs.append((tag, itemid))
            elif table in ("chartevents", "chartevents_main", "chartevents_value"):
                chartevents_pairs.append((tag, itemid))
            else:
                log.warning(
                    f"SKIPPED (unrecognized table for treatment_rate): {tag} {m}"
                )
    return inputevents_pairs, chartevents_pairs


def _extract_inputevents_rate(
    raw_data_dir, pairs, admissions, admission_ids, raw_shards_dir=None
):
    if not pairs:
        return None
    itemids = list({i for _, i in pairs})
    lookup = pl.DataFrame(
        {"itemid": [i for _, i in pairs], "tag": [t for t, _ in pairs]},
        schema={"itemid": pl.Int64, "tag": pl.String},
    ).unique()

    lf = scan_raw_table(raw_data_dir, "inputevents", admissions, raw_shards_dir)
    df = (
        lf.filter(
            pl.col("itemid").is_in(itemids)
            & (pl.col("stop_admission_relative_ms") >= 0)
            & admission_filter(admission_ids)
        )
        .select(
            [
                "admissionid",
                "itemid",
                "rate",
                "rateuom",
                "patientweight",
                "start_admission_relative_ms",
                "stop_admission_relative_ms",
            ]
        )
        .collect(engine="streaming")
    )
    df = df.filter(pl.col("rate").is_not_null()).join(lookup, on="itemid", how="inner")
    if df.height == 0:
        return None
    log.info(
        f"inputevents treatment_rate rows (post rate-not-null filter): {df.height}"
    )

    df = _apply_rate_unit_conversions(df)

    df = df.with_columns(
        pl.max_horizontal(pl.col("start_admission_relative_ms"), 0).alias("start_ms"),
    ).with_columns(
        (pl.col("start_ms") // HOUR_MS).alias("hour_start"),
    )
    df = df.with_columns(
        pl.when(pl.col("stop_admission_relative_ms") <= pl.col("start_ms"))
        .then(pl.col("hour_start") + 1)
        .otherwise((pl.col("stop_admission_relative_ms") + HOUR_MS - 1) // HOUR_MS)
        .alias("hour_stop")
    )
    df = df.with_columns(
        pl.int_ranges(pl.col("hour_start"), pl.col("hour_stop")).alias("hour")
    ).explode("hour")
    return df.select(["admissionid", "tag", "hour", pl.col("rate").alias("value")])


def _extract_chartevents_rate(
    raw_data_dir, pairs, admissions, admission_ids, raw_shards_dir=None
):
    if not pairs:
        return None
    itemids = list({i for _, i in pairs})
    lookup = pl.DataFrame(
        {"itemid": [i for _, i in pairs], "tag": [t for t, _ in pairs]},
        schema={"itemid": pl.Int64, "tag": pl.String},
    ).unique()

    lf = scan_raw_table(raw_data_dir, "chartevents", admissions, raw_shards_dir)
    lf = lf.filter(
        pl.col("itemid").is_in(itemids)
        & (pl.col("admission_relative_ms") >= 0)
        & admission_filter(admission_ids)
    ).with_columns((pl.col("admission_relative_ms") // HOUR_MS).alias("hour"))
    df = lf.select(["admissionid", "itemid", "hour", "valuenum"]).collect(
        engine="streaming"
    )
    df = df.join(lookup, on="itemid", how="inner")
    if df.height == 0:
        return None
    log.info(f"chartevents treatment_rate rows: {df.height}")
    return df.select(["admissionid", "tag", "hour", pl.col("valuenum").alias("value")])


def extract_treatment_rate(
    matches, raw_data_dir, admissions, admission_ids=None, raw_shards_dir=None
):
    """Return (admissionid, tag, hour, agg_value) rows for the selected stays."""
    inputevents_pairs, chartevents_pairs = _collect_matches(matches)
    log.info(
        f"inputevents treatment_rate match count: {len(inputevents_pairs)}, "
        f"chartevents treatment_rate match count: {len(chartevents_pairs)}"
    )

    parts = []
    input_raw = _extract_inputevents_rate(
        raw_data_dir, inputevents_pairs, admissions, admission_ids, raw_shards_dir
    )
    if input_raw is not None:
        parts.append(
            input_raw.group_by(["tag", "admissionid", "hour"]).agg(
                pl.col("value").mean().alias("agg_value")
            )
        )

    chart_raw = _extract_chartevents_rate(
        raw_data_dir, chartevents_pairs, admissions, admission_ids, raw_shards_dir
    )
    if chart_raw is not None:
        parts.append(
            chart_raw.group_by(["tag", "admissionid", "hour"]).agg(
                pl.col("value").median().alias("agg_value")
            )
        )

    if not parts:
        return None
    rate_long = pl.concat(parts)
    log.info(
        f"treatment_rate: {rate_long.height} rows, {rate_long['tag'].n_unique()} tags"
    )
    return rate_long
