"""Join extracted AmsterdamUMCdb source tokens to reviewed OMOP mappings.

The build uses the candidate rankings packaged in
data/policy_manifests/tier0_baseline_resolution.csv. It recomputes token
identities and counts from raw data, then applies the policy layers to
the mapped tokens. It does not rerank OMOP candidates.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from metaicu.aumcdb.tokenized.vocab_pipeline.schema import (
    IDENTITY_COLUMNS,
    POLICY_FIELDS,
)

DEFAULT_BASELINE_RESOLUTION = (
    Path(__file__).resolve().parent
    / "data"
    / "policy_manifests"
    / "tier0_baseline_resolution.csv"
)


def load_baseline_resolution(path: Path = DEFAULT_BASELINE_RESOLUTION) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)[
        ["source_token"] + POLICY_FIELDS
    ]


def resolve_baseline_targets(
    source_vocab: pd.DataFrame,
    baseline_resolution: pd.DataFrame,
    allow_unresolved_source_tokens: bool = False,
) -> pd.DataFrame:
    """Join baseline policy fields by source_token.

    Missing mappings raise ValueError by default. With allow_unresolved_source_tokens,
    unmatched rows remain in the vocabulary as metadata only.
    """

    missing = set(source_vocab["source_token"]) - set(
        baseline_resolution["source_token"]
    )
    if missing and not allow_unresolved_source_tokens:
        sample = sorted(missing)[:20]
        raise ValueError(
            f"{len(missing)} source tokens have no baseline resolution or policy coverage "
            f"(sample: {sample}). Set run.allow_unresolved_source_tokens=true for an "
            "audit-only/incomplete build, or add coverage before releasing."
        )

    merged = source_vocab.merge(baseline_resolution, on="source_token", how="left")
    for field in POLICY_FIELDS:
        merged[field] = merged[field].fillna("")
    unresolved = merged["harmonized_token"].eq("") & merged["target_concept_id"].eq("")
    merged.loc[unresolved, "token_role"] = merged.loc[unresolved, "token_role"].replace(
        "", "metadata_only"
    )
    merged.loc[unresolved, "emit_as_model_token"] = merged.loc[
        unresolved, "emit_as_model_token"
    ].replace("", "False")
    merged.loc[unresolved, "mapping_confidence"] = merged.loc[
        unresolved, "mapping_confidence"
    ].replace("", "unmapped")
    return merged[IDENTITY_COLUMNS + POLICY_FIELDS]
