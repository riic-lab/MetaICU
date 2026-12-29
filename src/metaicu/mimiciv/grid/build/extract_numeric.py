"""Aggregate MIMIC-IV observations by ICU stay, tag and hour.

Scan each source table once for all requested items. Convert units and
exclude out-of-range observations before taking hourly medians.
For categorical observations use the mode of the mapped chart labels.
"""

import logging

import polars as pl

from .raw_csv import scan_raw_table, admission_filter
from metaicu.common.grid.plausibility_bounds import resolve_bounds
from .unit_conversion_overrides import (
    CONDITIONAL_PERCENT_ITEMIDS,
    CONDITIONAL_PERCENT_THRESHOLD,
)

HOUR_MS = 3_600_000
log = logging.getLogger(__name__)

# Map manifest aliases to physical source tables.
TABLE_ALIASES = {
    "chartevents_main": "chartevents",
    "chartevents_value": "chartevents",
    "chartevents": "chartevents",
    "labs": "labevents",
    "labevents": "labevents",
    "outputevents": "outputevents",
}
# outputevents stores numeric readings in value.
VALUE_COLUMN = {
    "chartevents": "valuenum",
    "labevents": "valuenum",
    "outputevents": "value",
}


def _collect_matches(matches):
    """Return numeric and categorical item matches and the category label mapping.

    The mapping uses (itemid, raw_value) as its key. Unmapped labels pass
    through unchanged.
    """
    numeric_pairs, categorical_pairs, label_map = [], [], {}
    for tag, info in matches.items():
        rt = info["reconstruction_type"]
        if rt not in ("direct_numeric", "derived_output_rate", "categorical"):
            continue
        for m in info["keep_matches"]:
            table = TABLE_ALIASES.get(m["table"])
            if table is None:
                log.warning(f"SKIPPED (unrecognized table for {rt}): {tag} {m}")
                continue
            itemid = int(m["itemid"])
            (categorical_pairs if rt == "categorical" else numeric_pairs).append(
                (tag, table, itemid)
            )
            if (
                rt == "categorical"
                and m.get("raw_value")
                and m.get("standardized_label")
            ):
                label_map[(itemid, m["raw_value"])] = m["standardized_label"]
    return numeric_pairs, categorical_pairs, label_map


def _build_numeric_for_table(
    raw_data_dir, table, pairs, admissions, admission_ids, bounds, raw_shards_dir=None
):
    """Join each item ID in the source table to every applicable feature tag."""
    if not pairs:
        return None
    itemids = list({itemid for _, itemid in pairs})
    lookup = pl.DataFrame(
        {"itemid": [i for _, i in pairs], "tag": [t for t, _ in pairs]},
        schema={"itemid": pl.Int64, "tag": pl.String},
    ).unique()

    lf = scan_raw_table(raw_data_dir, table, admissions, raw_shards_dir)
    value_col = VALUE_COLUMN[table]
    lf = lf.filter(
        pl.col("itemid").is_in(itemids)
        & (pl.col("admission_relative_ms") >= 0)
        & admission_filter(admission_ids)
    ).with_columns((pl.col("admission_relative_ms") // HOUR_MS).alias("hour"))
    df = lf.select(["admissionid", "itemid", "hour", value_col]).collect(
        engine="streaming"
    )
    df = df.rename({value_col: "value"}).with_columns(
        pl.col("value").cast(pl.Float64, strict=False)
    )
    df = df.join(lookup, on="itemid", how="inner")
    if df.height == 0:
        return None
    log.info(f"{table} numeric: {df.height} rows across {df['tag'].n_unique()} tags")

    affected = [(t, i) for t, i in pairs if (t, i) in CONDITIONAL_PERCENT_ITEMIDS]
    if affected:
        before_frac = df.filter(
            pl.struct(["tag", "itemid"]).is_in(
                [{"tag": t, "itemid": i} for t, i in affected]
            )
            & (pl.col("value") <= CONDITIONAL_PERCENT_THRESHOLD)
        ).height
        df = df.with_columns(
            pl.when(
                pl.struct(["tag", "itemid"]).is_in(
                    [{"tag": t, "itemid": i} for t, i in affected]
                )
                & (pl.col("value") >= 0)
                & (pl.col("value") <= CONDITIONAL_PERCENT_THRESHOLD)
            )
            .then(pl.col("value") * 100.0)
            .otherwise(pl.col("value"))
            .alias("value")
        )
        log.info(
            f"{table} conditional-percent conversion: {before_frac} fraction-scale rows "
            f"(value<={CONDITIONAL_PERCENT_THRESHOLD}) x100'd for itemids {affected}"
        )

    tag_bounds = {
        tag: b for tag, b in bounds.items() if any(t == tag for t, _ in pairs)
    }
    if tag_bounds:
        before = df.height
        lo_map = {t: b[0] for t, b in tag_bounds.items()}
        hi_map = {t: b[1] for t, b in tag_bounds.items()}
        df = df.filter(
            (~pl.col("tag").is_in(list(tag_bounds)))
            | pl.col("value").is_between(
                pl.col("tag").replace_strict(
                    lo_map, default=None, return_dtype=pl.Float64
                ),
                pl.col("tag").replace_strict(
                    hi_map, default=None, return_dtype=pl.Float64
                ),
            )
        )
        log.info(
            f"{table} plausibility filter: dropped {before - df.height} of {before} rows "
            f"({len(tag_bounds)} tags bounded)"
        )
    return df.select(["admissionid", "tag", "hour", "value"])


def _build_categorical_for_table(
    raw_data_dir,
    table,
    pairs,
    admissions,
    admission_ids,
    label_map=None,
    raw_shards_dir=None,
):
    if not pairs:
        return None
    itemids = list({itemid for _, itemid in pairs})
    lookup = pl.DataFrame(
        {"itemid": [i for _, i in pairs], "tag": [t for t, _ in pairs]},
        schema={"itemid": pl.Int64, "tag": pl.String},
    ).unique()

    lf = scan_raw_table(raw_data_dir, table, admissions, raw_shards_dir)
    lf = lf.filter(
        pl.col("itemid").is_in(itemids)
        & (pl.col("admission_relative_ms") >= 0)
        & admission_filter(admission_ids)
    ).with_columns((pl.col("admission_relative_ms") // HOUR_MS).alias("hour"))
    df = lf.select(["admissionid", "itemid", "hour", "value"]).collect(
        engine="streaming"
    )
    df = df.join(lookup, on="itemid", how="inner")
    if df.height == 0:
        return None
    # Strip trailing spaces before matching chart labels such as "Trach mask ".
    df = df.with_columns(pl.col("value").str.strip_chars())

    table_label_map = {k: v for k, v in (label_map or {}).items() if k[0] in itemids}
    if table_label_map:
        map_df = pl.DataFrame(
            {
                "itemid": [k[0] for k in table_label_map],
                "value": [k[1] for k in table_label_map],
                "std_label": list(table_label_map.values()),
            },
            schema={"itemid": pl.Int64, "value": pl.String, "std_label": pl.String},
        )
        df = df.join(map_df, on=["itemid", "value"], how="left")
        df = df.with_columns(pl.coalesce(["std_label", "value"]).alias("value")).drop(
            "std_label"
        )

    log.info(
        f"{table} categorical: {df.height} rows across {df['tag'].n_unique()} tags"
    )
    return df.select(["admissionid", "tag", "hour", "value"]).rename({"value": "label"})


def extract_numeric_categorical(
    matches, raw_data_dir, admissions, admission_ids=None, raw_shards_dir=None
):
    """Return numeric and categorical hourly aggregates for the selected admissions.

    A group with no matching features returns None.
    """
    numeric_pairs, categorical_pairs, label_map = _collect_matches(matches)
    log.info(
        f"numeric/derived_output_rate match count: {len(numeric_pairs)}, "
        f"categorical match count: {len(categorical_pairs)}"
    )

    bounds = resolve_bounds(matches)
    log.info(f"plausibility bounds resolved for {len(bounds)} tags")

    numeric_parts = []
    for table in sorted({t for _, t, _ in numeric_pairs}):
        pairs = [(tag, itemid) for tag, tb, itemid in numeric_pairs if tb == table]
        part = _build_numeric_for_table(
            raw_data_dir,
            table,
            pairs,
            admissions,
            admission_ids,
            bounds,
            raw_shards_dir,
        )
        if part is not None:
            numeric_parts.append(part)
    numeric_long = None
    if numeric_parts:
        numeric_long = (
            pl.concat(numeric_parts)
            .group_by(["tag", "admissionid", "hour"])
            .agg(pl.col("value").median().alias("agg_value"))
        )
        log.info(
            f"numeric_long: {numeric_long.height} rows, {numeric_long['tag'].n_unique()} tags"
        )

    categorical_parts = []
    for table in sorted({t for _, t, _ in categorical_pairs}):
        pairs = [(tag, itemid) for tag, tb, itemid in categorical_pairs if tb == table]
        part = _build_categorical_for_table(
            raw_data_dir,
            table,
            pairs,
            admissions,
            admission_ids,
            label_map,
            raw_shards_dir,
        )
        if part is not None:
            categorical_parts.append(part)
    categorical_long = None
    if categorical_parts:
        # Break mode ties alphabetically so parallel scans give identical results.
        categorical_long = (
            pl.concat(categorical_parts)
            .group_by(["tag", "admissionid", "hour"])
            .agg(pl.col("label").mode().sort().first().alias("agg_label"))
        )
        log.info(
            f"categorical_long: {categorical_long.height} rows, {categorical_long['tag'].n_unique()} tags"
        )

    return numeric_long, categorical_long
