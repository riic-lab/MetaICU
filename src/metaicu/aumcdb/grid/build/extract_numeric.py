"""Aggregate numeric and categorical observations by admission, tag and hour.

Numeric values use the hourly median. Categorical values use the mode
of standardized labels because value IDs are specific to their item IDs.
"""

import logging

import polars as pl

from .raw_csv import scan_raw_table, admission_filter as _admission_filter
from metaicu.common.grid.plausibility_bounds import resolve_bounds
from .unit_conversion_overrides import (
    UNIT_FACTOR,
    UNIT_AFFINE,
    CATEGORICAL_CONSTANT,
    EXCLUDE_FROM_POOLING,
    CONDITIONAL_PERCENT_ITEMIDS,
    CONDITIONAL_PERCENT_THRESHOLD,
    SENTINEL_VALUES,
)

HOUR_MS = 3_600_000
log = logging.getLogger(__name__)

DIRECT_BILI_FRACTION_ITEMID = 12079
DIRECT_BILI_TOTAL_ITEMIDS = (9945, 6813)
UMOL_L_PER_MG_DL_BILIRUBIN = 17.1


def _derive_direct_bilirubin(raw):
    """Derive direct bilirubin from an exact-time conjugated fraction and total bilirubin."""
    fraction = (
        raw.filter(pl.col("itemid") == DIRECT_BILI_FRACTION_ITEMID)
        .group_by(["admissionid", "admission_relative_ms"])
        .agg(pl.col("value").median().alias("fraction"))
    )
    total = (
        raw.filter(pl.col("itemid").is_in(DIRECT_BILI_TOTAL_ITEMIDS))
        .group_by(["admissionid", "admission_relative_ms"])
        .agg(pl.col("value").median().alias("total_umol_l"))
    )
    joined = fraction.join(
        total, on=["admissionid", "admission_relative_ms"], how="inner"
    )
    valid = joined.filter(
        pl.col("fraction").is_between(0.0, 1.0) & (pl.col("total_umol_l") >= 0)
    )
    log.info(
        f"bili_dir derivation: {fraction.height} fraction timestamps -> {joined.height} exact-time "
        f"total-bilirubin matches -> {valid.height} valid rows; dropped "
        f"{joined.height - valid.height} out-of-range rows"
    )
    return valid.select(
        "admissionid",
        pl.lit("bili_dir").alias("tag"),
        (pl.col("admission_relative_ms") // HOUR_MS).alias("hour"),
        (
            pl.col("fraction") * pl.col("total_umol_l") / UMOL_L_PER_MG_DL_BILIRUBIN
        ).alias("converted_value"),
    )


def _load_matches(matches):
    """Select numeric, output-rate and categorical matches from the manifest."""
    numeric_numericitems, numeric_listitems_const, categorical_listitems = [], [], []
    for tag, info in matches.items():
        rt = info["reconstruction_type"]
        for m in info["keep_matches"]:
            key = (tag, m["itemid"])
            if rt in ("direct_numeric", "derived_output_rate"):
                if key in EXCLUDE_FROM_POOLING:
                    log.info(
                        f"EXCLUDED from pooling (flagged anomaly): {tag} itemid={m['itemid']}"
                    )
                    continue
                if m["table"] == "numericitems":
                    numeric_numericitems.append((tag, m["itemid"]))
                elif m["table"] == "listitems":
                    ckey = (tag, m["itemid"], m["valueid"])
                    if ckey in CATEGORICAL_CONSTANT:
                        numeric_listitems_const.append(
                            (tag, m["itemid"], m["valueid"], CATEGORICAL_CONSTANT[ckey])
                        )
                    else:
                        log.warning(
                            f"SKIPPED (listitems match with no constant-value override): {tag} {m}"
                        )
                else:
                    log.warning(
                        f"SKIPPED (unexpected table for direct_numeric/derived_output_rate): {tag} {m}"
                    )
            elif rt == "categorical":
                if m["table"] == "listitems":
                    label = m["standardized_label"] or m["valueid"]
                    categorical_listitems.append(
                        (tag, m["itemid"], m["valueid"], label)
                    )
                else:
                    log.warning(
                        f"SKIPPED (unexpected table for categorical): {tag} {m}"
                    )
    return numeric_numericitems, numeric_listitems_const, categorical_listitems


def _build_numeric_from_numericitems(
    pairs, raw_data_dir, admissions, admission_ids, bounds, raw_shards_dir=None
):
    """Map each item ID to all applicable tags and apply their configured bounds.

    For example, item 12279 contributes to both fio2 and supp_o2_vent.
    Tags without bounds retain all converted values.
    """
    if not pairs:
        return None
    derive_direct_bili = any(
        tag == "bili_dir" and int(itemid) == DIRECT_BILI_FRACTION_ITEMID
        for tag, itemid in pairs
    )
    ordinary_pairs = [
        (tag, itemid)
        for tag, itemid in pairs
        if not (tag == "bili_dir" and int(itemid) == DIRECT_BILI_FRACTION_ITEMID)
    ]
    itemids = {int(itemid) for _, itemid in ordinary_pairs}
    if derive_direct_bili:
        itemids.update((DIRECT_BILI_FRACTION_ITEMID, *DIRECT_BILI_TOTAL_ITEMIDS))
    itemids = list(itemids)
    lookup = pl.DataFrame(
        {
            "itemid": [int(itemid) for _, itemid in ordinary_pairs],
            "tag": [tag for tag, _ in ordinary_pairs],
        },
        schema={"itemid": pl.Int64, "tag": pl.String},
    ).unique()

    lf = (
        scan_raw_table(raw_data_dir, "numericitems", admissions, raw_shards_dir)
        .filter(
            pl.col("itemid").is_in(itemids)
            & (pl.col("admission_relative_ms") >= 0)
            & _admission_filter(admission_ids)
        )
        .select(["admissionid", "itemid", "value", "admission_relative_ms"])
    )

    raw = lf.collect(engine="streaming")
    log.info(f"numericitems rows scanned (post-itemid-filter): {raw.height}")

    derived_direct_bili = _derive_direct_bilirubin(raw) if derive_direct_bili else None

    df = raw.with_columns((pl.col("admission_relative_ms") // HOUR_MS).alias("hour"))
    df = df.join(lookup, on="itemid", how="inner")

    # Drop raw device error codes before unit conversion.
    sentinel_rows = [
        (tag, int(itemid), float(v))
        for (tag, itemid), vals in SENTINEL_VALUES.items()
        for v in vals
    ]
    if sentinel_rows:
        sentinel_df = pl.DataFrame(
            sentinel_rows, schema=["tag", "itemid", "value"], orient="row"
        ).with_columns(pl.lit(True).alias("_is_sentinel"))
        before = df.height
        df = df.join(sentinel_df, on=["tag", "itemid", "value"], how="left")
        df = df.filter(pl.col("_is_sentinel").is_null()).drop("_is_sentinel")
        log.info(
            f"sentinel-value filter: dropped {before - df.height} of {before} rows "
            f"({len(SENTINEL_VALUES)} tags with a sentinel value)"
        )

    # Some items mix fractions and percentages. Convert only fraction-scale values.
    cond_keys = {f"{tag}||{itemid}" for tag, itemid in CONDITIONAL_PERCENT_ITEMIDS}
    if cond_keys:
        df = df.with_columns(
            pl.when(
                pl.concat_str(
                    [pl.col("tag"), pl.col("itemid").cast(pl.Utf8)], separator="||"
                ).is_in(cond_keys)
                & (pl.col("value") <= CONDITIONAL_PERCENT_THRESHOLD)
            )
            .then(pl.col("value") * 100.0)
            .otherwise(pl.col("value"))
            .alias("value")
        )

    factor_map = {
        str(itemid): f
        for (t, itemid), f in UNIT_FACTOR.items()
        if int(itemid) in itemids
    }
    affine_map = {
        str(itemid): ab
        for (t, itemid), ab in UNIT_AFFINE.items()
        if int(itemid) in itemids
    }
    df = df.with_columns(pl.col("itemid").cast(pl.Utf8).alias("itemid_str"))
    df = df.with_columns(
        pl.when(pl.col("itemid_str").is_in(list(affine_map.keys())))
        .then(
            pl.col("value")
            * pl.col("itemid_str").replace_strict(
                {k: v[0] for k, v in affine_map.items()},
                default=1.0,
                return_dtype=pl.Float64,
            )
            + pl.col("itemid_str").replace_strict(
                {k: v[1] for k, v in affine_map.items()},
                default=0.0,
                return_dtype=pl.Float64,
            )
        )
        .otherwise(
            pl.col("value")
            * pl.col("itemid_str").replace_strict(
                factor_map, default=1.0, return_dtype=pl.Float64
            )
        )
        .alias("converted_value")
    )

    # Exclude out-of-range values before taking the hourly median.
    tag_bounds = {
        tag: b for tag, b in bounds.items() if any(t == tag for t, _ in pairs)
    }
    if tag_bounds:
        before = df.height
        lo_map = {tag: b[0] for tag, b in tag_bounds.items()}
        hi_map = {tag: b[1] for tag, b in tag_bounds.items()}
        df = df.filter(
            (~pl.col("tag").is_in(list(tag_bounds)))
            | pl.col("converted_value").is_between(
                pl.col("tag").replace_strict(
                    lo_map, default=None, return_dtype=pl.Float64
                ),
                pl.col("tag").replace_strict(
                    hi_map, default=None, return_dtype=pl.Float64
                ),
            )
        )
        log.info(
            f"plausibility filter: dropped {before - df.height} of {before} rows "
            f"outside their tag's bound ({len(tag_bounds)} tags bounded)"
        )

    parts = [df.select(["admissionid", "tag", "hour", "converted_value"])]
    if derived_direct_bili is not None:
        parts.append(derived_direct_bili)
    return pl.concat(parts)


def _build_numeric_from_listitems_const(
    triples, raw_data_dir, admissions, admission_ids, raw_shards_dir=None
):
    if not triples:
        return None
    itemids = list({int(t[1]) for t in triples})
    const_map = {
        (str(tag), str(itemid), str(valueid)): const
        for tag, itemid, valueid, const in triples
    }

    lf = (
        scan_raw_table(raw_data_dir, "listitems", admissions, raw_shards_dir)
        .filter(
            pl.col("itemid").is_in(itemids)
            & (pl.col("admission_relative_ms") >= 0)
            & _admission_filter(admission_ids)
        )
        .select(["admissionid", "itemid", "valueid", "admission_relative_ms"])
    )
    df = lf.collect(engine="streaming")
    log.info(f"listitems (numeric-constant) rows scanned: {df.height}")

    df = df.with_columns((pl.col("admission_relative_ms") // HOUR_MS).alias("hour"))
    rows = []
    for (tag, itemid, valueid), const in const_map.items():
        sub = df.filter(
            (pl.col("itemid") == int(itemid)) & (pl.col("valueid") == int(valueid))
        )
        rows.append(
            sub.select(["admissionid", "hour"])
            .with_columns(
                pl.lit(tag).alias("tag"), pl.lit(const).alias("converted_value")
            )
            .select(["admissionid", "tag", "hour", "converted_value"])
        )
    return pl.concat(rows) if rows else None


def _build_categorical(
    quads, raw_data_dir, admissions, admission_ids, raw_shards_dir=None
):
    """Resolve categories by (itemid, valueid) because value IDs are local to an item."""
    if not quads:
        return None
    itemids = list({int(q[1]) for q in quads})
    # Item 6735, value 8 contributes to both verbal GCS and airway status.
    lookup = pl.DataFrame(
        {
            "itemid": [int(q[1]) for q in quads],
            "valueid": [int(float(q[2])) for q in quads],
            "tag": [q[0] for q in quads],
            "label": [q[3] for q in quads],
        }
    )

    lf = (
        scan_raw_table(raw_data_dir, "listitems", admissions, raw_shards_dir)
        .filter(
            pl.col("itemid").is_in(itemids)
            & (pl.col("admission_relative_ms") >= 0)
            & _admission_filter(admission_ids)
        )
        .select(["admissionid", "itemid", "valueid", "admission_relative_ms"])
    )
    df = lf.collect(engine="streaming")
    log.info(f"listitems (categorical) rows scanned: {df.height}")

    df = df.with_columns((pl.col("admission_relative_ms") // HOUR_MS).alias("hour"))
    df = df.join(lookup, on=["itemid", "valueid"], how="inner")
    return df.select(["admissionid", "tag", "hour", "label"])


def extract_numeric_categorical(
    matches,
    raw_data_dir,
    admissions,
    admission_ids=None,
    raw_shards_dir=None,
):
    """Return numeric and categorical hourly aggregates for the selected admissions.

    A group with no matching features returns None.
    """
    numeric_numericitems, numeric_listitems_const, categorical_listitems = (
        _load_matches(matches)
    )
    log.info(f"numeric-via-numericitems match count: {len(numeric_numericitems)}")
    log.info(
        f"numeric-via-listitems-constant match count: {len(numeric_listitems_const)}"
    )
    log.info(f"categorical-via-listitems match count: {len(categorical_listitems)}")

    bounds = resolve_bounds(matches)
    log.info(f"plausibility bounds resolved for {len(bounds)} tags")

    numeric_long = None
    numeric_parts = [
        p
        for p in [
            _build_numeric_from_numericitems(
                numeric_numericitems,
                raw_data_dir,
                admissions,
                admission_ids,
                bounds,
                raw_shards_dir,
            ),
            _build_numeric_from_listitems_const(
                numeric_listitems_const,
                raw_data_dir,
                admissions,
                admission_ids,
                raw_shards_dir,
            ),
        ]
        if p is not None
    ]
    if numeric_parts:
        numeric_long = (
            pl.concat(numeric_parts)
            .group_by(["tag", "admissionid", "hour"])
            .agg(pl.col("converted_value").median().alias("agg_value"))
        )
        log.info(
            f"numeric_long: {numeric_long.height} rows, {numeric_long['tag'].n_unique()} tags"
        )

    categorical_long = None
    categorical_raw = _build_categorical(
        categorical_listitems,
        raw_data_dir,
        admissions,
        admission_ids,
        raw_shards_dir,
    )
    if categorical_raw is not None:
        # Break mode ties alphabetically so parallel scans give identical results.
        categorical_long = categorical_raw.group_by(["tag", "admissionid", "hour"]).agg(
            pl.col("label").mode().sort().first().alias("agg_label")
        )
        log.info(
            f"categorical_long: {categorical_long.height} rows, {categorical_long['tag'].n_unique()} tags"
        )

    return numeric_long, categorical_long
