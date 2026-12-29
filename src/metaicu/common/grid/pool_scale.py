"""Pool training statistics across cohorts for the joint hourly grid.

A cohort with n training admissions receives total weight proportional
to sqrt(n), equivalent to a weight of 1/sqrt(n) per admission.
Pooled variance includes both within-cohort and between-cohort variation.
Treatment quantiles use deterministic replication to approximate cohort
weights because QuantileTransformer does not accept sample weights.
"""

from __future__ import annotations

import logging
import math

import numpy as np
from sklearn.preprocessing import QuantileTransformer

log = logging.getLogger(__name__)

MIN_TRAIN_VALUES = (
    10  # Minimum number of training values across all contributing cohorts.
)


def compute_cohort_weights(n_train_admissions_by_cohort):
    """Normalize the square roots of training admission counts to sum to one."""
    sqrt_n = {
        cohort: math.sqrt(n) for cohort, n in n_train_admissions_by_cohort.items()
    }
    total = sum(sqrt_n.values())
    return {cohort: s / total for cohort, s in sqrt_n.items()}


def pooled_mean_std(per_cohort, weights):
    """Return the pooled mean and standard deviation for one feature.

    Renormalize weights over cohorts that contribute measurements.
    """
    cohorts = list(per_cohort)
    total_weight = sum(weights[c] for c in cohorts)
    w = {c: weights[c] / total_weight for c in cohorts}
    pooled_mean = sum(w[c] * per_cohort[c]["mean"] for c in cohorts)
    within_var = sum(w[c] * per_cohort[c]["std"] ** 2 for c in cohorts)
    between_var = sum(
        w[c] * (per_cohort[c]["mean"] - pooled_mean) ** 2 for c in cohorts
    )
    return pooled_mean, math.sqrt(within_var + between_var)


def _replication_counts(sizes, weights):
    """Approximate cohort weights with integer replication counts.

    Scale the weights per observation so the smallest becomes one, then round.
    """
    per_unit = {c: weights[c] / sizes[c] for c in sizes}
    scale = 1.0 / min(per_unit.values())
    return {c: max(1, round(scale * per_unit[c])) for c in sizes}


def pooled_fit_treatment(train_values_by_cohort, weights, tag, random_seed=42):
    """Fit a quantile transformer to pooled positive treatment rates.

    Renormalize weights over cohorts with positive observations and replicate
    their values accordingly. Return None if the pooled count is too small.
    """
    positive_by_cohort = {c: v[v > 0] for c, v in train_values_by_cohort.items()}
    positive_by_cohort = {c: v for c, v in positive_by_cohort.items() if len(v) > 0}
    total_positive = sum(len(v) for v in positive_by_cohort.values())
    if total_positive < MIN_TRAIN_VALUES:
        log.warning(
            f"{tag}: fewer than {MIN_TRAIN_VALUES} pooled positive training values "
            f"({total_positive}) -- pooled quantile transform not fit"
        )
        return None

    cohorts = list(positive_by_cohort)
    total_weight = sum(weights[c] for c in cohorts)
    w = {c: weights[c] / total_weight for c in cohorts}
    sizes = {c: len(positive_by_cohort[c]) for c in cohorts}
    counts = _replication_counts(sizes, w)

    pooled_values = np.concatenate(
        [np.tile(positive_by_cohort[c], counts[c]) for c in cohorts]
    )
    # Seed the transformer because it can subsample large training sets.
    qt = QuantileTransformer(
        output_distribution="uniform",
        n_quantiles=min(1000, len(pooled_values)),
        random_state=random_seed,
    )
    qt.fit(pooled_values.reshape(-1, 1))
    return qt
