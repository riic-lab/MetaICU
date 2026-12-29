"""Impute hourly measurements within admissions after scaling.

Carry observations and categories forward. Before the first observation,
use zero for standardized numeric features and retain nulls for categorical
encoding. Missing treatment indicators and rates receive zero.
"""

import logging

import polars as pl

log = logging.getLogger(__name__)

# supp_o2_vent shares source readings with fio2 in AmsterdamUMCdb. It
# represents treatment, so unrecorded hours receive zero instead of the last FiO2.
ZERO_FILL_TAG_OVERRIDE = {"supp_o2_vent"}


def materialize_structural_zero_columns(grid, matches):
    """Add manifest features absent from this cohort, preserving the shared physical schema."""
    expressions = []
    for tag, info in matches.items():
        if tag in grid.columns:
            continue
        reconstruction_type = info["reconstruction_type"]
        if reconstruction_type == "treatment_indicator":
            expressions.append(pl.lit(0, dtype=pl.Int32).alias(tag))
        elif reconstruction_type == "treatment_rate":
            expressions.append(pl.lit(0, dtype=pl.Float64).alias(tag))
        elif reconstruction_type in ("direct_numeric", "derived_output_rate"):
            value = 0.0 if info.get("structural_zero") else None
            expressions.append(pl.lit(value, dtype=pl.Float64).alias(tag))
        elif reconstruction_type == "categorical":
            expressions.append(pl.lit(None, dtype=pl.String).alias(tag))
    if expressions:
        grid = grid.with_columns(expressions)
        log.info(
            f"materialized {len(expressions)} manifest feature columns absent from this cohort"
        )
    return grid


def capture_presence_mask(grid, matches):
    """Record numeric observations before filling missing values.

    Return the grid and the ordered mask column names. Each Int8 mask
    marks observed hours with 1 and missing hours with 0.
    """
    mask_cols = []
    new_cols = []
    for tag, info in matches.items():
        if tag not in grid.columns:
            continue
        if info["reconstruction_type"] not in ("direct_numeric", "derived_output_rate"):
            continue
        col_name = f"{tag}__observed"
        observed = (
            pl.lit(0, dtype=pl.Int8)
            if info.get("structural_zero")
            else pl.col(tag).is_not_null().cast(pl.Int8)
        )
        new_cols.append(observed.alias(col_name))
        mask_cols.append(col_name)

    if new_cols:
        grid = grid.with_columns(new_cols)
        log.info(
            f"captured presence mask for {len(mask_cols)} continuous/derived-rate columns"
        )
    return grid, mask_cols


def impute_grid(grid, matches, scaled_numeric_tags=()):
    """Impute each feature according to its reconstruction type.

    Only numeric tags in scaled_numeric_tags have zero as the training mean.
    Other numeric observations remain null before the first measurement.
    """
    grid = grid.sort(["admissionid", "hour"])

    numeric_ffill_cols, categorical_ffill_cols, zerofill_cols = [], [], []
    for tag, info in matches.items():
        if tag not in grid.columns:
            continue
        if tag in ZERO_FILL_TAG_OVERRIDE:
            zerofill_cols.append(tag)
            continue
        rt = info["reconstruction_type"]
        if rt in ("direct_numeric", "derived_output_rate"):
            numeric_ffill_cols.append(tag)
        elif rt == "categorical":
            categorical_ffill_cols.append(tag)
        elif rt in ("treatment_indicator", "treatment_rate"):
            zerofill_cols.append(tag)

    ffill_cols = numeric_ffill_cols + categorical_ffill_cols
    if ffill_cols:
        grid = grid.with_columns(
            [
                pl.col(c).fill_null(strategy="forward").over("admissionid")
                for c in ffill_cols
            ]
        )
        log.info(f"forward-filled {len(ffill_cols)} observation/categorical columns")

    if zerofill_cols:
        grid = grid.with_columns([pl.col(c).fill_null(0) for c in zerofill_cols])
        log.info(
            f"zero-filled {len(zerofill_cols)} treatment_indicator/treatment_rate columns"
        )

    scaled_numeric_cols = [
        c for c in numeric_ffill_cols if c in set(scaled_numeric_tags)
    ]
    if scaled_numeric_cols:
        grid = grid.with_columns([pl.col(c).fill_null(0) for c in scaled_numeric_cols])
        log.info(
            f"0-filled {len(scaled_numeric_cols)} scaled numeric observation columns' remaining "
            f"pre-first-observation nulls (A.4.3, valid since these are already scaled)"
        )

    n_still_null = sum(grid[c].null_count() for c in categorical_ffill_cols)
    log.info("Categorical nulls before one-hot encoding: %d", n_still_null)
    return grid
