"""Pool training statistics with a completed grid dataset.

Each cohort's weight is proportional to the square root of its training
admission count. Approximate external positive treatment rates by sampling
the fitted inverse CDF at evenly spaced quantiles. Features absent from
the external build use the local training split alone.
"""

from __future__ import annotations

import json
import pickle
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import polars as pl

from metaicu.common.grid.encode import MISSING_CATEGORY_LABEL
from metaicu.common.grid.pool_scale import pooled_fit_treatment, pooled_mean_std
from metaicu.common.grid.schema_union import compute_union_categorical_vocab

SYNTHETIC_TREATMENT_SAMPLES = (
    2000  # Sample at a finer resolution than the 1,000 fitted quantiles.
)


@dataclass
class ExternalArtifacts:
    scalers: dict
    schema_registry: dict
    categorical_vocab: dict
    n_train_admissions: int


def load_external_artifacts(artifacts_dir: Path) -> ExternalArtifacts:
    """Load the saved scalers, feature schema, vocabulary and training admission count."""
    artifacts_dir = Path(artifacts_dir)
    with open(artifacts_dir / "scalers.pkl", "rb") as f:
        scalers = pickle.load(f)

    feature_schema = json.loads((artifacts_dir / "feature_schema.json").read_text())
    schema_registry = {
        tag: {
            "reconstruction_type": info["reconstruction_type"],
            "target_unit": info["target_unit"],
        }
        for tag, info in feature_schema.items()
    }

    encoding = pl.read_csv(artifacts_dir / "categorical_encoding.csv")
    categorical_vocab = {
        feature: group.sort("position_in_feature")["category"].to_list()
        for (feature,), group in encoding.filter(
            pl.col("category") != MISSING_CATEGORY_LABEL
        ).group_by(["feature"], maintain_order=True)
    }

    metadata = pl.read_csv(artifacts_dir / "metadata.csv")
    n_train_admissions = metadata.filter(pl.col("split") == "train").height

    return ExternalArtifacts(
        scalers=scalers,
        schema_registry=schema_registry,
        categorical_vocab=categorical_vocab,
        n_train_admissions=n_train_admissions,
    )


def synthetic_treatment_values(
    quantile_transformer, n_synthetic: int = SYNTHETIC_TREATMENT_SAMPLES
) -> np.ndarray:
    """Approximate the external training distribution on a uniform quantile grid."""
    quantiles = np.linspace(1e-4, 1 - 1e-4, n_synthetic).reshape(-1, 1)
    return quantile_transformer.inverse_transform(quantiles).ravel()


def train_values(df: pl.DataFrame, train_admission_ids, tag: str) -> np.ndarray:
    """Return non-null training values, or an empty array if the tag is absent."""
    if tag not in df.columns:
        return np.array([])
    mask = pl.col("admissionid").is_in(list(train_admission_ids))
    return df.filter(mask)[tag].drop_nulls().to_numpy()


def _apply_log(values: np.ndarray, kind: str | None) -> np.ndarray:
    """Apply the log transformation specified by the external scaler."""
    if kind == "log1p":
        return np.log1p(values)
    if kind == "signed_log1p":
        return np.sign(values) * np.log1p(np.abs(values))
    return values


def build_pooled_external_scalers(
    pre_scale_grid,
    external: ExternalArtifacts,
    weights: dict,
    random_seed: int = 42,
) -> dict:
    """Fit pooled scalers for shared features on the schema-aligned grid.

    Use the cohort weights from compute_cohort_weights and pass random_seed
    to the treatment quantile transformer. Omit local-only features so the
    grid scaler fits them on this cohort's training split.
    """
    external_scalers = {}
    for tag, ext_entry in external.scalers.items():
        # Structural zeros have no local observations to pool.
        if pre_scale_grid.matches_with_derived.get(tag, {}).get("structural_zero"):
            continue
        if ext_entry["type"] == "treatment":
            if ext_entry["transformer"] is None:
                continue
            values_by_side = {
                "external": synthetic_treatment_values(ext_entry["transformer"])
            }
            own_values = train_values(
                pre_scale_grid.grid, pre_scale_grid.train_admission_ids, tag
            )
            own_values = own_values[own_values > 0]
            if len(own_values) > 0:
                values_by_side["own"] = own_values
            qt = pooled_fit_treatment(
                values_by_side, weights, tag, random_seed=random_seed
            )
            if qt is not None:
                external_scalers[tag] = {"type": "treatment", "transformer": qt}
        else:
            source = (
                pre_scale_grid.admissions
                if ext_entry["type"] == "static"
                else pre_scale_grid.grid
            )
            own_raw = train_values(source, pre_scale_grid.train_admission_ids, tag)
            per_side = {
                "external": {"mean": ext_entry["mean"], "std": ext_entry["std"]}
            }
            if len(own_raw) > 0:
                # Apply the external log transformation before pooling both sets of statistics.
                own_transformed = _apply_log(own_raw, ext_entry["log"])
                per_side["own"] = {
                    "mean": float(np.mean(own_transformed)),
                    "std": float(np.std(own_transformed)),
                }
            mean, std = pooled_mean_std(per_side, weights)
            external_scalers[tag] = {
                **ext_entry,
                "mean": mean,
                "std": std if std != 0.0 else 1.0,
            }
    return external_scalers


def build_external_vocab(external: ExternalArtifacts, own_vocab: dict) -> dict:
    """Combine local and external categorical vocabularies."""
    return compute_union_categorical_vocab(
        {"external": external.categorical_vocab, "own": own_vocab}
    )
