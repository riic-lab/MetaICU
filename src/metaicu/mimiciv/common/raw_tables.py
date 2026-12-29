"""Read MIMIC-IV tables directly or from Parquet shards.

Apply item and admission filters during extraction so changes to the
feature manifest do not invalidate the raw cache.
"""

from __future__ import annotations

import logging
from pathlib import Path

import polars as pl

from metaicu.mimiciv.common.raw_shards import raw_shards_exist

HOUR_MS = 3_600_000
log = logging.getLogger(__name__)

# Source tables eligible for the raw shard cache.
TABLE_FILES = {
    "chartevents": "icu/chartevents.csv.gz",
    "labevents": "hosp/labevents.csv.gz",
    "inputevents": "icu/inputevents.csv.gz",
    "outputevents": "icu/outputevents.csv.gz",
    "procedureevents": "icu/procedureevents.csv.gz",
}

# Event timestamp columns for point and interval records.
TIME_COL = {
    "chartevents": "charttime",
    "labevents": "charttime",
    "outputevents": "charttime",
}
INTERVAL_COLS = {
    "inputevents": ("starttime", "endtime"),
    "procedureevents": ("starttime", "endtime"),
}


def admission_filter(admission_ids) -> pl.Expr:
    """Restrict rows to the requested stay IDs or retain all rows when no IDs are supplied."""
    return (
        pl.col("admissionid").is_in(list(admission_ids))
        if admission_ids is not None
        else pl.lit(True)
    )


def load_admissions(raw_data_dir: Path) -> pl.DataFrame:
    """Join ICU stays to hospital admissions and demographics.

    Each row represents one ICU stay. Use stay_id as admissionid and
    hospital_expire_flag as the discharge outcome.
    """

    icustays = (
        pl.read_csv(raw_data_dir / "icu/icustays.csv.gz")
        .with_columns(
            pl.col("intime").str.to_datetime(),
            pl.col("outtime").str.to_datetime(),
            (pl.col("los") * 24.0).alias("true_los_hours"),
        )
        .rename({"stay_id": "admissionid"})
    )

    admissions = (
        pl.read_csv(raw_data_dir / "hosp/admissions.csv.gz")
        .with_columns(
            pl.col("admittime").str.to_datetime(),
        )
        .select(
            "subject_id",
            "hadm_id",
            "admittime",
            "admission_type",
            "admission_location",
            "race",
            "hospital_expire_flag",
        )
    )

    patients = pl.read_parquet(raw_data_dir / "hosp/patients.parquet").select(
        "subject_id", "gender", "year_of_birth"
    )

    df = icustays.join(admissions, on=["subject_id", "hadm_id"], how="left").join(
        patients, on="subject_id", how="left"
    )
    log.info(
        f"icustays: {df.height} rows, {df['admissionid'].n_unique()} distinct stays, "
        f"{df['subject_id'].n_unique()} distinct subjects"
    )
    return df


def raw_table_input_mode(table: str, raw_shards_dir: Path | None) -> str:
    if raw_shards_dir is not None and raw_shards_exist(raw_shards_dir, table):
        return "raw_parquet_shards"
    return "raw_csv_scan"


def _parsed_datetime(lf: pl.LazyFrame, column: str) -> pl.Expr:
    """Parse CSV timestamps and retain the datetime type of cached columns."""
    dtype = lf.collect_schema()[column]
    return (
        pl.col(column)
        if dtype == pl.Datetime
        else pl.col(column).str.to_datetime(strict=False)
    )


def scan_raw_table(
    raw_data_dir: Path,
    table: str,
    admissions: pl.DataFrame,
    raw_shards_dir: Path | None = None,
) -> pl.LazyFrame:
    """Return events with timestamps in milliseconds relative to ICU admission.

    Point events have one offset and intervals have start and stop offsets.
    Use Parquet shards for chartevents and labevents to limit memory use.
    """

    if raw_table_input_mode(table, raw_shards_dir) == "raw_parquet_shards":
        lf = pl.scan_parquet(Path(raw_shards_dir) / table)
    else:
        lf = pl.scan_csv(raw_data_dir / TABLE_FILES[table], infer_schema_length=None)

    anchors = admissions.lazy().select("admissionid", "subject_id", "hadm_id", "intime")
    # Hospital-level lab events lack stay_id. Join them on patient and hospital admission.
    if "stay_id" in lf.collect_schema().names():
        lf = lf.rename({"stay_id": "admissionid"}).join(
            anchors, on=["admissionid", "subject_id", "hadm_id"], how="inner"
        )
    else:
        lf = lf.join(anchors, on=["subject_id", "hadm_id"], how="inner")

    if table in TIME_COL:
        lf = lf.with_columns(_parsed_datetime(lf, TIME_COL[table]).alias("_t"))
        lf = lf.with_columns(
            (pl.col("_t") - pl.col("intime"))
            .dt.total_milliseconds()
            .alias("admission_relative_ms")
        )
    elif table in INTERVAL_COLS:
        start_col, stop_col = INTERVAL_COLS[table]
        lf = lf.with_columns(
            _parsed_datetime(lf, start_col).alias("_start"),
            _parsed_datetime(lf, stop_col).alias("_stop"),
        )
        lf = lf.with_columns(
            (pl.col("_start") - pl.col("intime"))
            .dt.total_milliseconds()
            .alias("start_admission_relative_ms"),
            (pl.col("_stop") - pl.col("intime"))
            .dt.total_milliseconds()
            .alias("stop_admission_relative_ms"),
        )
    return lf
