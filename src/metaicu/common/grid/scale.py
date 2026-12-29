"""Scale hourly features using training observations before imputation.

Standardize numeric observations after any configured log transform.
Fit treatment quantiles on positive rates and map nonpositive rates to
zero. Preserve nulls for imputation and apply the same fit to every split.
"""

import logging
import pickle

import numpy as np
import polars as pl
from sklearn.preprocessing import QuantileTransformer

log = logging.getLogger(__name__)

MIN_TRAIN_VALUES = 10  # Leave tags with fewer training values unscaled.

# Use signed_log1p for features that can be negative. Unlisted tags skip the log transform.
LOG_TRANSFORM_TAGS = {
    "po2": "log1p",
    "pco2": "log1p",
    "lact": "log1p",
    "crea": "log1p",
    "bun": "log1p",
    "glu": "log1p",
    "mg": "log1p",
    "phos": "log1p",
    "urine_rate": "log1p",
    "plt": "log1p",
    "wbc": "log1p",
    "ptt": "log1p",
    "inr_pt": "log1p",
    # Only MIMIC-IV contributes prothrombin time to the pooled fit.
    "pt": "log1p",
    "alp": "log1p",
    "alt": "log1p",
    "ast": "log1p",
    "bili": "log1p",
    "bili_dir": "log1p",
    "ck": "log1p",
    "ckmb": "log1p",
    "tnt": "log1p",
    "tri": "log1p",
    "amyl": "log1p",
    "lip": "log1p",
    "ygt": "log1p",
    "amm": "log1p",
    "crp": "log1p",
    "hbco": "log1p",
    "methb": "log1p",
    "bnd": "log1p",
    "lymph": "log1p",
    "eos": "log1p",
    "icp": "signed_log1p",
    "cout": "log1p",
    "peep": "log1p",
    # Derived TTE ratios.
    "pf_ratio": "log1p",
    "urine_rate_per_weight": "log1p",
}


def _apply_log(values, kind):
    if kind == "log1p":
        return np.log1p(values)
    if kind == "signed_log1p":
        return np.sign(values) * np.log1p(np.abs(values))
    return values


def _fit_observation_scaler(train_values, tag):
    """Return the log transform, mean and standard deviation. Use unit scale for constants."""
    log_kind = LOG_TRANSFORM_TAGS.get(tag)
    transformed = _apply_log(train_values, log_kind)
    mean = float(np.mean(transformed))
    std = float(np.std(transformed))
    if std == 0.0:
        log.warning(
            f"{tag}: zero training-split variance (post-log) -- std floored at 1.0"
        )
        std = 1.0
    return log_kind, mean, std


def _apply_observation_scaler(col, log_kind, mean, std):
    """Standardize observations and convert NumPy NaNs back to Polars nulls."""
    values = col.to_numpy()
    mask = ~np.isnan(values)
    out = values.astype(np.float64, copy=True)
    out[mask] = (_apply_log(values[mask], log_kind) - mean) / std
    return pl.Series(col.name, out).fill_nan(None)


def _fit_treatment_scaler(train_values, tag, random_seed=42):
    """Fit positive treatment rates or return None for insufficient observations."""
    positive = train_values[train_values > 0]
    if len(positive) < MIN_TRAIN_VALUES:
        log.warning(
            f"{tag}: fewer than {MIN_TRAIN_VALUES} positive training values "
            f"({len(positive)}) -- quantile transform not fit, values left as raw"
        )
        return None
    # Seed internal subsampling for reproducible treatment quantiles.
    qt = QuantileTransformer(
        output_distribution="uniform",
        n_quantiles=min(1000, len(positive)),
        random_state=random_seed,
    )
    qt.fit(positive.reshape(-1, 1))
    return qt


def _apply_treatment_scaler(col, qt):
    """Transform positive rates, map nonpositive rates to zero and preserve nulls."""
    values = col.to_numpy()
    mask = ~np.isnan(values)
    out = values.astype(np.float64, copy=True)
    if qt is not None:
        pos_mask = mask & (values > 0)
        if pos_mask.any():
            out[pos_mask] = qt.transform(values[pos_mask].reshape(-1, 1)).flatten()
    out[mask & (values <= 0)] = (
        0.0  # explicit 0 = no medication, exact per iCareFM A.4.2
    )
    return pl.Series(col.name, out).fill_nan(None)


def scale_grid(
    grid, matches, train_admission_ids, external_scalers=None, random_seed=42
):
    """Scale numeric observations and treatment rates, preserving nulls.

    Use an external scaler for each supplied tag. Fit the remaining tags
    on non-null training values only. Return the grid and the scaler mapping,
    including fitted quantile transformers for treatment rates.
    """
    train_ids = set(train_admission_ids)
    train_mask = pl.col("admissionid").is_in(list(train_ids))
    external_scalers = external_scalers or {}
    scalers = {}

    for tag, info in matches.items():
        if tag not in grid.columns:
            continue
        if info.get("structural_zero"):
            continue
        rt = info["reconstruction_type"]
        if rt not in ("direct_numeric", "derived_output_rate", "treatment_rate"):
            continue

        col = grid[tag]
        external = external_scalers.get(tag)

        if rt in ("direct_numeric", "derived_output_rate"):
            if external is not None:
                log_kind, mean, std = external["log"], external["mean"], external["std"]
            else:
                train_values = grid.filter(train_mask)[tag].drop_nulls().to_numpy()
                if len(train_values) < MIN_TRAIN_VALUES:
                    log.warning(
                        f"{tag}: fewer than {MIN_TRAIN_VALUES} non-null training values "
                        f"({len(train_values)}) -- not scaled"
                    )
                    continue
                log_kind, mean, std = _fit_observation_scaler(train_values, tag)
            grid = grid.with_columns(
                _apply_observation_scaler(col, log_kind, mean, std)
            )
            scalers[tag] = {
                "type": "observation",
                "log": log_kind,
                "mean": mean,
                "std": std,
            }
            log.info(
                f"{tag}: observation scaler (log={log_kind}, mean={mean:.4g}, std={std:.4g}"
                f"{', external' if external is not None else ''})"
            )

        elif rt == "treatment_rate":
            if external is not None:
                qt = external["transformer"]
            else:
                train_values = grid.filter(train_mask)[tag].drop_nulls().to_numpy()
                qt = _fit_treatment_scaler(train_values, tag, random_seed=random_seed)
            grid = grid.with_columns(_apply_treatment_scaler(col, qt))
            scalers[tag] = {"type": "treatment", "transformer": qt}
            log.info(
                f"{tag}: treatment quantile-transform ("
                f"{'external' if external is not None else 'fit' if qt is not None else 'NOT fit -- too few positive values'})"
            )

    return grid, scalers


STATIC_NUMERIC_TAGS = ["age", "weight", "height"]


def scale_static_features(admissions, train_admission_ids, external_scalers=None):
    """Add standardized age, weight and height columns while retaining raw values.

    Use supplied statistics where available and fit the rest on training
    admissions. Return the admissions and scaler mapping. Missing values
    remain null and static features receive no log transform.
    """
    train_ids = set(train_admission_ids)
    train_mask = pl.col("admissionid").is_in(list(train_ids))
    external_scalers = external_scalers or {}
    scalers = {}

    for tag in STATIC_NUMERIC_TAGS:
        if tag not in admissions.columns:
            continue
        external = external_scalers.get(tag)
        if external is not None:
            mean, std = external["mean"], external["std"]
        else:
            train_values = admissions.filter(train_mask)[tag].drop_nulls().to_numpy()
            if len(train_values) < MIN_TRAIN_VALUES:
                log.warning(
                    f"{tag} (static): fewer than {MIN_TRAIN_VALUES} non-null training "
                    f"values ({len(train_values)}) -- not scaled"
                )
                continue
            mean = float(np.mean(train_values))
            std = float(np.std(train_values))
            if std == 0.0:
                log.warning(
                    f"{tag} (static): zero training-split variance -- std floored at 1.0"
                )
                std = 1.0
        scaled_col = _apply_observation_scaler(admissions[tag], None, mean, std).rename(
            f"{tag}_scaled"
        )
        admissions = admissions.with_columns(scaled_col)
        scalers[tag] = {"type": "static", "log": None, "mean": mean, "std": std}
        log.info(
            f"{tag} (static): mean={mean:.4g}, std={std:.4g}{' (external)' if external is not None else ''}"
        )

    return admissions, scalers


def save_scalers(scalers, output_path):
    """Save fitted scalers as a pickle and write a JSON summary without transformer objects."""
    with open(output_path, "wb") as f:
        pickle.dump(scalers, f)

    import json

    summary = {}
    for tag, s in scalers.items():
        if s["type"] in ("observation", "static"):
            summary[tag] = {
                "type": s["type"],
                "log": s["log"],
                "mean": s["mean"],
                "std": s["std"],
            }
        else:
            summary[tag] = {"type": "treatment", "fitted": s["transformer"] is not None}
    json_path = output_path.with_suffix(".summary.json")
    json_path.write_text(json.dumps(summary, indent=2) + "\n")
    log.info(f"Wrote {output_path} and {json_path}")
