"""Aggregate treatment rates by admission, tag and hour.

Apply the drug-specific duration filters, conversions and rate limits in
treatment_rate_formulas. Average rates over records covering each hour.
For ultrafiltration, take the hourly median of recorded fluid output.
"""

import logging

import polars as pl

from .raw_csv import scan_raw_table, admission_filter as _admission_filter
from .treatment_rate_formulas import (
    TREATMENT_RATE_MATCHES,
    MIN_DURATION_SECONDS,
    RATE_CEILING,
)

HOUR_MS = 3_600_000
log = logging.getLogger(__name__)

_FORMULA_EXPR = (
    pl.when(pl.col("formula") == "raw_rate")
    .then(pl.col("rate") * pl.col("factor"))
    .when(pl.col("formula") == "dose_over_duration")
    .then(pl.col("dose") / (pl.col("duration") / 60) * pl.col("factor"))
    .when(pl.col("formula") == "dose_over_duration_x60")
    .then(pl.col("dose") / (pl.col("duration") / 60) * 60 * pl.col("factor"))
    .when(pl.col("formula") == "dose_over_duration_x1000")
    .then(pl.col("dose") / (pl.col("duration") / 60) * 1000 * pl.col("factor"))
    .otherwise(None)
)


def _explode_interval_mean(df):
    """Expand each treatment interval into one row per covered hour."""
    df = df.with_columns(
        pl.col("start_h").floor().cast(pl.Int64).alias("hour_start"),
    )
    df = df.with_columns(
        pl.when(pl.col("stop_h") <= pl.col("start_h"))
        .then(pl.col("hour_start") + 1)
        .otherwise(pl.col("stop_h").ceil().cast(pl.Int64))
        .alias("hour_stop")
    )
    df = df.with_columns(
        pl.int_ranges(pl.col("hour_start"), pl.col("hour_stop")).alias("hour")
    )
    return df.select(
        ["admissionid", "tag", "match_key", "hour", "converted_value"]
    ).explode("hour")


def _extract_drugitems_matches(
    raw_data_dir, admissions, admission_ids, in_scope_tags, raw_shards_dir=None
):
    """Scan drugitems once and join each item and order category to its rate formulas."""
    match_rows = [
        {
            "itemid": m["itemid"],
            "ordercategoryid": m["ordercategoryid"],
            "tag": tag,
            "formula": m["formula"],
            "factor": m["factor"],
            "match_key": f"{m['itemid']}_{m['ordercategoryid']}",
            "min_duration": MIN_DURATION_SECONDS.get(tag, 0.0),
        }
        for tag, matches in TREATMENT_RATE_MATCHES.items()
        if tag in in_scope_tags
        for m in matches
        if m["table"] == "drugitems"
    ]
    if not match_rows:
        return None
    lookup = pl.DataFrame(match_rows).with_columns(
        pl.col("ordercategoryid").cast(pl.Int64)
    )
    itemids = lookup["itemid"].unique().to_list()

    lf = (
        scan_raw_table(raw_data_dir, "drugitems", admissions, raw_shards_dir)
        .filter(pl.col("itemid").is_in(itemids) & _admission_filter(admission_ids))
        .select(
            [
                "admissionid",
                "itemid",
                "ordercategoryid",
                "start_admission_relative_ms",
                "stop_admission_relative_ms",
                "duration",
                "rate",
                "dose",
            ]
        )
    )
    df = lf.collect(engine="streaming")
    log.info(
        f"drugitems rows scanned (post-itemid-filter, batched across {lookup.height} matches): {df.height}"
    )

    df = df.join(lookup, on=["itemid", "ordercategoryid"], how="inner")
    # Exclude intervals at or below the minimum duration for each drug.
    df = df.filter(pl.col("duration") > pl.col("min_duration"))
    df = df.with_columns(
        (pl.col("start_admission_relative_ms") / HOUR_MS).alias("start_h"),
        (pl.col("stop_admission_relative_ms") / HOUR_MS).alias("stop_h"),
        _FORMULA_EXPR.alias("converted_value"),
    )

    # Exclude out-of-range rates before aggregation.
    if RATE_CEILING:
        before = df.height
        hi_map = {tag: ceil for tag, ceil in RATE_CEILING.items()}
        df = df.filter(
            (~pl.col("tag").is_in(list(hi_map)))
            | pl.col("converted_value").is_between(
                0.0,
                pl.col("tag").replace_strict(
                    hi_map, default=None, return_dtype=pl.Float64
                ),
            )
        )
        log.info(
            f"rate ceiling filter: dropped {before - df.height} of {before} rows "
            f"outside [0, ceiling] for their tag"
        )

    counts = df.group_by(
        ["tag", "itemid", "ordercategoryid", "formula", "factor"]
    ).len()
    seen = set()
    for row in counts.iter_rows(named=True):
        seen.add((row["tag"], row["itemid"], row["ordercategoryid"]))
        log.info(
            f"{row['tag']}: itemid={row['itemid']} ocid={row['ordercategoryid']} formula={row['formula']} "
            f"factor={row['factor']} -> {row['len']} rows"
        )
    for m in match_rows:
        key = (m["tag"], m["itemid"], m["ordercategoryid"])
        if key not in seen:
            log.warning(
                f"{m['tag']}: itemid={m['itemid']} ocid={m['ordercategoryid']} -- 0 rows"
            )

    return _explode_interval_mean(df)


def _extract_ufilt(raw_data_dir, admissions, admission_ids, raw_shards_dir=None):
    """Pool ultrafiltration readings because the raw table does not distinguish routes."""
    m = TREATMENT_RATE_MATCHES["ufilt"][0]
    df = (
        scan_raw_table(raw_data_dir, "numericitems", admissions, raw_shards_dir)
        .filter((pl.col("itemid") == m["itemid"]) & _admission_filter(admission_ids))
        .select(["admissionid", "value", "admission_relative_ms"])
        .collect(engine="streaming")
    )
    log.info(
        f"ufilt: itemid={m['itemid']} (unfiltered, see docstring) -> {df.height} rows"
    )
    if df.height == 0:
        return None

    # Discard negative fluid output readings.
    before = df.height
    df = df.filter(pl.col("value") >= 0.0)
    log.info(f"ufilt: dropped {before - df.height} rows with negative value")
    hour = (df["admission_relative_ms"] / HOUR_MS).floor().cast(pl.Int64)
    return df.with_columns(
        hour.alias("hour"),
        pl.col("value").alias("converted_value"),
        pl.lit("ufilt").alias("tag"),
        pl.lit("8805_fluidoutput").alias("match_key"),
    ).select(["admissionid", "tag", "match_key", "hour", "converted_value"])


def extract_treatment_rate(
    raw_data_dir,
    admissions,
    admission_ids=None,
    tags=None,
    raw_shards_dir=None,
):
    """Return hourly rates as (admissionid, tag, hour, agg_value).

    TREATMENT_RATE_MATCHES defines the source records and conversions.
    By default, extract all treatment tags for all admissions.
    """
    in_scope_tags = (
        set(TREATMENT_RATE_MATCHES)
        if tags is None
        else set(tags) & set(TREATMENT_RATE_MATCHES)
    )

    rate_long = None
    drugitems_long = _extract_drugitems_matches(
        raw_data_dir,
        admissions,
        admission_ids,
        in_scope_tags - {"ufilt"},
        raw_shards_dir,
    )
    if drugitems_long is not None:
        rate_long = drugitems_long.group_by(["tag", "admissionid", "hour"]).agg(
            pl.col("converted_value").mean().alias("agg_value")
        )
        log.info(
            f"treatment_rate (drugitems-sourced): {rate_long.height} rows, "
            f"{rate_long['tag'].n_unique()} tags"
        )

    ufilt_raw = (
        _extract_ufilt(raw_data_dir, admissions, admission_ids, raw_shards_dir)
        if "ufilt" in in_scope_tags
        else None
    )
    ufilt_long = None
    if ufilt_raw is not None:
        ufilt_long = ufilt_raw.group_by(["tag", "admissionid", "hour"]).agg(
            pl.col("converted_value").median().alias("agg_value")
        )
        log.info(f"ufilt: {ufilt_long.height} rows")

    parts_out = [p for p in [rate_long, ufilt_long] if p is not None]
    return pl.concat(parts_out) if parts_out else None
