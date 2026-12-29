"""Convert AmsterdamUMCdb listitems to categorical MEDS events.

The vocabulary's token_role identifies diagnosis and admission context.
Repeated facts within an admission are deduplicated. The earliest facts
anchor the admission and later facts update context at measurement time.

Dynamic events use the harmonized code and measurement time. These include
GCS eye, motor and verbal components. The vocabulary excludes BPS components
before event assembly, so this step cannot compute a BPS total.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import polars as pl

from metaicu.aumcdb.tokenized.meds.common import (
    coerce_debug_frame,
    empty_debug_frame,
    record_join_exclusions,
    runtime_phase_expr,
)
from metaicu.aumcdb.tokenized.meds.vocab import table_vocab
from metaicu.aumcdb.common.parquet import (
    parquet_exists,
    resolve_table_parquet,
    scan_parquet,
)


def static_context_events(raw: pl.DataFrame) -> tuple[pl.DataFrame, dict]:
    """Keep the first occurrence of each (admissionid, itemid, valueid).

    Assign facts at the earliest admission_relative_ms to admittedattime.
    Emit later facts at measuredattime as dynamic_event/clinical_context_update.
    """
    static = raw.filter(
        pl.col("token_role").cast(pl.String).str.starts_with("static_context")
    )
    if static.is_empty():
        return empty_debug_frame(), {}

    before = static.height
    deduped = static.sort(
        ["admissionid", "itemid", "valueid", "admission_relative_ms"]
    ).unique(
        subset=["admissionid", "itemid", "valueid"],
        keep="first",
        maintain_order=True,
    )

    # Earliest admission_relative_ms per admission → those rows anchor at admittedattime
    first_per_adm = deduped.group_by("admissionid").agg(
        pl.col("admission_relative_ms").min().alias("_first_rel_ms")
    )
    out = (
        deduped.join(first_per_adm, on="admissionid", how="left")
        .with_columns(
            [
                pl.when(pl.col("admission_relative_ms") == pl.col("_first_rel_ms"))
                .then(pl.col("admittedattime"))
                .otherwise(pl.col("measuredattime"))
                .alias("time"),
                # Later unique facts are treated as context updates, not static context
                pl.when(pl.col("admission_relative_ms") == pl.col("_first_rel_ms"))
                .then(pl.col("token_role"))
                .otherwise(pl.lit("dynamic_event/clinical_context_update"))
                .alias("token_role"),
            ]
        )
        .drop("_first_rel_ms")
    )

    audit = {
        "source_rows": int(before),
        "deduplicated_rows": int(deduped.height),
        "suppressed_duplicate_facts": int(before - deduped.height),
    }
    return coerce_debug_frame(
        out.with_columns(
            [
                pl.col("harmonized_token").alias("code"),
                pl.lit(None).cast(pl.Float64).alias("numeric_value"),
                pl.col("value").cast(pl.String).alias("text_value"),
                pl.lit("listitems").alias("source_table"),
                pl.col("item").cast(pl.String).alias("source_label"),
                pl.col("value").cast(pl.String).alias("source_value"),
            ]
        )
    ), audit


def list_events(
    admission_ids: Sequence[int],
    pre_meds_dir: Path,
    vocab: pl.DataFrame,
    include_phases: Sequence[str],
    max_rows: int | None = None,
) -> tuple[pl.DataFrame, list[dict], dict]:
    """Match listitems to the vocabulary by (itemid, valueid).

    Keep emitted events in the selected phases and deduplicate static facts.
    Return the events, exclusion records and static context audit.
    """
    list_path = resolve_table_parquet(pre_meds_dir, "listitems")
    if not parquet_exists(list_path):
        return empty_debug_frame(), [], {}

    tv = table_vocab(
        vocab, "listitems", {"_itemid_i64": "itemid", "_valueid_i64": "valueid"}
    )

    scan = scan_parquet(list_path).filter(
        pl.col("admissionid").is_in(list(admission_ids))
    )
    if max_rows is not None:
        scan = scan.limit(max_rows)
    raw = (
        scan.join(tv.lazy(), on=["itemid", "valueid"], how="left")
        .with_columns(
            runtime_phase_expr("admission_relative_ms").alias("temporal_phase")
        )
        .collect(engine="streaming")
    )

    exclusions = record_join_exclusions("listitems", raw, list(include_phases))
    filtered = raw.filter(
        pl.col("_emit") & pl.col("temporal_phase").is_in(list(include_phases))
    )
    if filtered.is_empty():
        return empty_debug_frame(), exclusions, {}

    static_df, static_audit = static_context_events(filtered)

    dynamic = filtered.filter(
        ~pl.col("token_role").cast(pl.String).str.starts_with("static_context")
    )
    if dynamic.is_empty():
        ordinary_df = empty_debug_frame()
    else:
        ordinary_df = coerce_debug_frame(
            dynamic.with_columns(
                [
                    pl.col("measuredattime").alias("time"),
                    pl.col("harmonized_token").alias("code"),
                    pl.lit(None).cast(pl.Float64).alias("numeric_value"),
                    pl.col("value").cast(pl.String).alias("text_value"),
                    pl.lit("listitems").alias("source_table"),
                    pl.col("item").cast(pl.String).alias("source_label"),
                    pl.col("value").cast(pl.String).alias("source_value"),
                ]
            )
        )

    non_empty = [f for f in [static_df, ordinary_df] if not f.is_empty()]
    if not non_empty:
        return empty_debug_frame(), exclusions, static_audit
    return pl.concat(non_empty, how="vertical_relaxed"), exclusions, static_audit
