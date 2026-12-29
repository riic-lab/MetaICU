"""Apply reviewed clinical mappings from versioned manifests.

Each row replaces all POLICY_FIELDS for one source_token. Source identity
and row counts come from the extracted vocabulary.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from metaicu.aumcdb.tokenized.vocab_pipeline.schema import POLICY_FIELDS


def load_manifest(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def apply_manifest(state: pd.DataFrame, manifest: pd.DataFrame) -> pd.DataFrame:
    """Apply entries for source tokens present in both tables, skipping absent tokens."""

    indexed_manifest = manifest.set_index("source_token")[POLICY_FIELDS]
    result = state.set_index("source_token")
    applicable = indexed_manifest.index.intersection(result.index)
    result.loc[applicable, POLICY_FIELDS] = indexed_manifest.loc[applicable]
    return result.reset_index()


def apply_manifest_layers(
    state: pd.DataFrame, manifest_dir: Path, layer_names: list[str]
) -> pd.DataFrame:
    for layer_name in layer_names:
        manifest = load_manifest(manifest_dir / f"{layer_name}.csv")
        state = apply_manifest(state, manifest)
    return state
