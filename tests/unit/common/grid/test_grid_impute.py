"""Check that observation masks record measured values before imputation."""

from __future__ import annotations

import unittest

import polars as pl


from metaicu.common.grid.impute import capture_presence_mask, impute_grid


MATCHES = {
    "hr": {"reconstruction_type": "direct_numeric"},
    "urine_rate": {"reconstruction_type": "derived_output_rate"},
    "mgcs": {"reconstruction_type": "categorical"},
    "norepi_ind": {"reconstruction_type": "treatment_indicator"},
}


class PresenceMaskTests(unittest.TestCase):
    def setUp(self) -> None:
        # Equal heart rates at hours 0 and 2 are separate observations.
        # Hours 1 and 3 are imputed. Neither mgcs nor norepi_ind receives a mask.
        self.grid = pl.DataFrame(
            {
                "admissionid": [1, 1, 1, 1],
                "hour": [0, 1, 2, 3],
                "hr": [80.0, None, 80.0, None],
                "urine_rate": [None, None, None, 50.0],
                "mgcs": ["M6_Obeys_commands", None, None, None],
                "norepi_ind": [None, None, 1, None],
            }
        )

    def test_mask_captured_before_impute_still_shows_0_where_value_gets_filled(
        self,
    ) -> None:
        grid, mask_cols = capture_presence_mask(self.grid, MATCHES)
        self.assertEqual(set(mask_cols), {"hr__observed", "urine_rate__observed"})
        self.assertNotIn("mgcs__observed", grid.columns)
        self.assertNotIn("norepi_ind__observed", grid.columns)
        grid = impute_grid(grid, MATCHES, scaled_numeric_tags={"hr", "urine_rate"})
        grid = grid.sort("hour")
        # Forward-filled hours retain a zero observation mask.
        self.assertEqual(grid["hr"].to_list(), [80.0, 80.0, 80.0, 80.0])
        self.assertEqual(grid["hr__observed"].to_list(), [1, 0, 1, 0])
        # The first urine measurement occurs at hour 3.
        self.assertEqual(grid["urine_rate"].to_list(), [0.0, 0.0, 0.0, 50.0])
        self.assertEqual(grid["urine_rate__observed"].to_list(), [0, 0, 0, 1])

    def test_unscaled_sparse_numeric_keeps_pre_first_nulls(self) -> None:
        grid = impute_grid(self.grid, MATCHES, scaled_numeric_tags={"hr"}).sort("hour")
        self.assertEqual(grid["urine_rate"].to_list(), [None, None, None, 50.0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
