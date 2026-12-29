"""Check weighted pooling of training statistics across cohorts."""

from __future__ import annotations

import math
import unittest

import numpy as np
from sklearn.preprocessing import QuantileTransformer

from metaicu.common.grid.pool_scale import (
    MIN_TRAIN_VALUES,
    _replication_counts,
    compute_cohort_weights,
    pooled_fit_treatment,
    pooled_mean_std,
)


class ComputeCohortWeightsTests(unittest.TestCase):
    def test_weights_are_sqrt_normalized_to_one_larger_cohort_dominates(self) -> None:
        weights = compute_cohort_weights({"a": 100, "b": 400})
        self.assertAlmostEqual(weights["a"], 1 / 3)
        self.assertAlmostEqual(weights["b"], 2 / 3)
        self.assertAlmostEqual(sum(weights.values()), 1.0)

    def test_equal_n_gives_equal_weights(self) -> None:
        weights = compute_cohort_weights({"a": 50, "b": 50})
        self.assertAlmostEqual(weights["a"], 0.5)
        self.assertAlmostEqual(weights["b"], 0.5)


class PooledMeanStdTests(unittest.TestCase):
    def test_matches_hand_computed_two_term_formula(self) -> None:
        # The cohort means (10 and 20) contribute between-cohort variance.
        # With equal weights and SDs of 2 and 4, the pooled SD is sqrt(35).
        per_cohort = {
            "a": {"mean": 10.0, "std": 2.0, "n": 100},
            "b": {"mean": 20.0, "std": 4.0, "n": 100},
        }
        mean, std = pooled_mean_std(per_cohort, {"a": 0.5, "b": 0.5})
        self.assertAlmostEqual(mean, 15.0)
        self.assertAlmostEqual(std, math.sqrt(35.0))

    def test_single_contributor_reproduces_its_own_fit_exactly(self) -> None:
        per_cohort = {"b": {"mean": 20.0, "std": 4.0, "n": 50}}
        # Only b has data for this feature, so it receives the full weight.
        mean, std = pooled_mean_std(per_cohort, {"a": 0.7, "b": 0.3})
        self.assertAlmostEqual(mean, 20.0)
        self.assertAlmostEqual(std, 4.0)


class ReplicationCountsTests(unittest.TestCase):
    def test_equal_sizes_equal_weights_gives_count_one_each(self) -> None:
        counts = _replication_counts({"a": 50, "b": 50}, {"a": 0.5, "b": 0.5})
        self.assertEqual(counts, {"a": 1, "b": 1})

    def test_single_cohort_gives_count_one(self) -> None:
        counts = _replication_counts({"a": 37}, {"a": 1.0})
        self.assertEqual(counts, {"a": 1})

    def test_skewed_weight_biases_replication_toward_higher_weight_cohort(self) -> None:
        counts = _replication_counts({"a": 100, "b": 100}, {"a": 0.8, "b": 0.2})
        self.assertEqual(counts, {"a": 4, "b": 1})


class PooledFitTreatmentTests(unittest.TestCase):
    def test_returns_none_below_min_train_values_pooled_total(self) -> None:
        train_values_by_cohort = {
            "a": np.array([1.0, 2.0, 3.0]),
            "b": np.array([1.0, 2.0]),
        }
        self.assertLess(
            sum(len(v) for v in train_values_by_cohort.values()), MIN_TRAIN_VALUES
        )
        qt = pooled_fit_treatment(
            train_values_by_cohort, {"a": 0.5, "b": 0.5}, "test_tag"
        )
        self.assertIsNone(qt)

    def test_single_contributing_cohort_reproduces_solo_fit_exactly(self) -> None:
        # Only MIMIC-IV contributes observations for this feature.
        own_values = np.array(
            [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0]
        )
        train_values_by_cohort = {"aumcdb": np.array([]), "mimic_iv": own_values}
        qt_pooled = pooled_fit_treatment(
            train_values_by_cohort, {"aumcdb": 0.7, "mimic_iv": 0.3}, "pt"
        )
        qt_reference = QuantileTransformer(
            output_distribution="uniform",
            n_quantiles=min(1000, len(own_values)),
            random_state=42,
        ).fit(own_values.reshape(-1, 1))
        np.testing.assert_array_equal(qt_pooled.quantiles_, qt_reference.quantiles_)
        np.testing.assert_array_equal(qt_pooled.references_, qt_reference.references_)

    def test_structural_zero_cohort_is_excluded_like_a_missing_key(self) -> None:
        # Only positive treatment rates enter the fit. Nonpositive rates map to zero.
        own_values = np.array(
            [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0]
        )
        train_values_by_cohort = {"aumcdb": np.zeros(20), "mimic_iv": own_values}
        qt_pooled = pooled_fit_treatment(
            train_values_by_cohort, {"aumcdb": 0.7, "mimic_iv": 0.3}, "pt"
        )
        qt_reference = QuantileTransformer(
            output_distribution="uniform",
            n_quantiles=min(1000, len(own_values)),
            random_state=42,
        ).fit(own_values.reshape(-1, 1))
        np.testing.assert_array_equal(qt_pooled.quantiles_, qt_reference.quantiles_)


if __name__ == "__main__":
    unittest.main(verbosity=2)
