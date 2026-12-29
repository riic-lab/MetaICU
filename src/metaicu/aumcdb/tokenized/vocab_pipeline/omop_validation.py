"""Look up OMOP concepts in the local Athena export.

Filter CONCEPT.csv before collecting rows to limit memory use. Read columns
as strings and disable quoting because concept names can contain unescaped
double quotes. Callers cast the filtered columns as needed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import polars as pl


def scan_concept(omop_vocab_dir: Path) -> pl.LazyFrame:
    return pl.scan_csv(
        omop_vocab_dir / "CONCEPT.csv",
        separator="\t",
        infer_schema_length=0,
        quote_char=None,
    )


def lookup_concept_vocabulary(
    concept_ids: Sequence[int], omop_vocab_dir: Path
) -> dict[int, str]:
    """Map concept IDs to vocabulary IDs, omitting IDs absent from the Athena export."""

    if not concept_ids:
        return {}
    concepts = (
        scan_concept(omop_vocab_dir)
        .filter(
            pl.col("concept_id").cast(pl.Int64, strict=False).is_in(list(concept_ids))
        )
        .select("concept_id", "vocabulary_id")
        .collect()
        .with_columns(pl.col("concept_id").cast(pl.Int64))
    )
    return dict(
        zip(concepts["concept_id"].to_list(), concepts["vocabulary_id"].to_list())
    )
