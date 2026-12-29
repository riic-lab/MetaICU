"""Assign dynamic_event/lab to emitted LAB// source tokens.

A LOINC mapping alone does not establish a lab measurement. Fluid output
measurements, for example, can also map to LOINC.
"""

from __future__ import annotations

import pandas as pd

LAB_PREFIX = "LAB//"
LAB_ROLE = "dynamic_event/lab"


def apply_lab_role_assignment(vocab: pd.DataFrame) -> pd.DataFrame:
    fixed = vocab.copy()
    emit = (
        fixed["emit_as_model_token"].astype(str).str.lower().isin(["true", "1", "yes"])
    )
    is_lab = fixed["source_token"].str.startswith(LAB_PREFIX, na=False)
    needs_fix = emit & is_lab & (fixed["token_role"] != LAB_ROLE)
    fixed.loc[needs_fix, "token_role"] = LAB_ROLE
    return fixed
