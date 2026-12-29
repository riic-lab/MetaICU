"""Hourly SOFA components for the sepsis endpoint."""

import numpy as np
import polars as pl
from numpy.lib.stride_tricks import sliding_window_view

from ._eep_values import (
    backward_fill,
    fill_both,
    pf_ratio,
    raw_treatment_rate,
    recover_raw,
)

_MGCS_ORD = {
    "mgcs__M1_None": 1,
    "mgcs__M2_Extension": 2,
    "mgcs__M3_Abnormal_flexion": 3,
    "mgcs__M4_Withdraws_from_pain": 4,
    "mgcs__M5_Localizes_pain": 5,
    "mgcs__M6_Obeys_commands": 6,
}
_VGCS_ORD = {
    "vgcs__Intubated": 1,  # Verbal response is untestable during intubation.
    "vgcs__V1_None": 1,
    "vgcs__V2_Incomprehensible_sounds": 2,
    "vgcs__V3_Inappropriate_words": 3,
    "vgcs__V4_Confused": 4,
    "vgcs__V5_Oriented": 5,
}
_EGCS_ORD = {
    "egcs__E1_None": 1,
    "egcs__E2_To_pain": 2,
    "egcs__E3_To_speech": 3,
    "egcs__E4_Spontaneous": 4,
}


def _decode_ordinal(df: pl.DataFrame, onehot_ord: dict, missing_col: str) -> np.ndarray:
    cols = list(onehot_ord.keys())
    vals = np.array(list(onehot_ord.values()), dtype=np.float64)
    onehot = df.select(cols).to_numpy().astype(np.float64)
    ordinal = onehot @ vals
    is_missing = df[missing_col].to_numpy().astype(bool)
    return np.where(is_missing, np.nan, ordinal)


def gcs_total(df: pl.DataFrame) -> np.ndarray:
    motor = _decode_ordinal(df, _MGCS_ORD, "mgcs__missing")
    verbal = _decode_ordinal(df, _VGCS_ORD, "vgcs__missing")
    eye = _decode_ordinal(df, _EGCS_ORD, "egcs__missing")
    return motor + verbal + eye


def sofa_respiratory(df: pl.DataFrame, scalers: dict) -> np.ndarray:
    pf = pf_ratio(df, scalers)
    on_support = (
        (df["airway__Endotracheal_tube"].to_numpy() == 1)
        | (df["airway__Tracheostomy"].to_numpy() == 1)
        | (df["airway__CPAP_NIV"].to_numpy() == 1)
    )
    score = np.full(len(df), np.nan)
    known = ~np.isnan(pf)
    score[known] = 0.0
    score[known & (pf < 400)] = 1.0
    score[known & (pf < 300)] = 2.0
    score[known & (pf < 200) & on_support] = 3.0
    score[known & (pf < 100) & on_support] = 4.0
    return score


def sofa_cardiovascular(
    df: pl.DataFrame, weight_raw: float, scalers: dict
) -> np.ndarray:
    map_ = recover_raw(df, "map", scalers)
    if np.isnan(weight_raw) or weight_raw <= 0:
        dopa_kg = dobu_kg = epi_kg = norepi_kg = np.full(len(df), np.nan)
    else:
        dopa_kg = raw_treatment_rate(df, "dopa", scalers) / weight_raw
        dobu_kg = raw_treatment_rate(df, "dobu", scalers) / weight_raw
        epi_kg = raw_treatment_rate(df, "epi", scalers) / weight_raw
        norepi_kg = raw_treatment_rate(df, "norepi", scalers) / weight_raw

    score = np.full(len(df), np.nan)
    known = ~np.isnan(map_)
    score[known] = 0.0
    score[known & (map_ < 70)] = 1.0
    drugs_known = ~(
        np.isnan(dopa_kg) | np.isnan(dobu_kg) | np.isnan(epi_kg) | np.isnan(norepi_kg)
    )
    score[known & drugs_known & ((dopa_kg > 0) | (dobu_kg > 0))] = 2.0
    score[known & drugs_known & ((dopa_kg > 5) | (epi_kg > 0) | (norepi_kg > 0))] = 3.0
    score[
        known & drugs_known & ((dopa_kg > 15) | (epi_kg > 0.1) | (norepi_kg > 0.1))
    ] = 4.0
    return score


def sofa_coagulation(df: pl.DataFrame, scalers: dict) -> np.ndarray:
    plt = recover_raw(df, "plt", scalers)
    score = np.full(len(df), np.nan)
    known = ~np.isnan(plt)
    score[known] = 0.0
    score[known & (plt < 150)] = 1.0
    score[known & (plt < 100)] = 2.0
    score[known & (plt < 50)] = 3.0
    score[known & (plt < 20)] = 4.0
    return score


def sofa_liver(bili_filled: np.ndarray) -> np.ndarray:
    score = np.full(len(bili_filled), np.nan)
    known = ~np.isnan(bili_filled)
    score[known] = 0.0
    score[known & (bili_filled >= 1.2)] = 1.0
    score[known & (bili_filled >= 2.0)] = 2.0
    score[known & (bili_filled >= 6.0)] = 3.0
    score[known & (bili_filled >= 12.0)] = 4.0
    return score


def rolling_sum(x: np.ndarray, hours: int) -> np.ndarray:
    """Require a full window of hourly urine volumes for the daily total."""
    T = len(x)
    out = np.full(T, np.nan)
    if hours <= 0 or T < hours:
        return out
    windows = sliding_window_view(x, hours)
    out[hours - 1 :] = windows.sum(axis=1)
    return out


def sofa_renal(
    crea_filled: np.ndarray, urine_rate_filled: np.ndarray, weight_raw: float
) -> np.ndarray:
    """A complete urine total can raise the score when creatinine and weight are known."""
    T = len(crea_filled)
    crea_score = np.full(T, np.nan)
    known = ~np.isnan(crea_filled)
    crea_score[known] = 0.0
    crea_score[known & (crea_filled >= 1.2)] = 1.0
    crea_score[known & (crea_filled >= 2.0)] = 2.0
    crea_score[known & (crea_filled >= 3.5)] = 3.0
    crea_score[known & (crea_filled >= 5.0)] = 4.0

    if np.isnan(weight_raw) or weight_raw <= 0:
        return crea_score

    urine_daily_ml = rolling_sum(urine_rate_filled, hours=24)
    urine_score = np.zeros(T)
    urine_score[urine_daily_ml < 500] = 3.0
    urine_score[urine_daily_ml < 200] = 4.0
    return np.maximum(crea_score, urine_score)


def sofa_neuro(df: pl.DataFrame) -> np.ndarray:
    gcs = gcs_total(df)
    score = np.full(len(df), np.nan)
    known = ~np.isnan(gcs)
    score[known] = 0.0
    score[known & (gcs < 15)] = 1.0
    score[known & (gcs < 13)] = 2.0
    score[known & (gcs < 10)] = 3.0
    score[known & (gcs < 6)] = 4.0
    return score


def sofa_total(df: pl.DataFrame, weight_raw: float, scalers: dict) -> np.ndarray:
    crea_filled = fill_both(recover_raw(df, "crea", scalers), max_gap=1)
    bili_filled = fill_both(recover_raw(df, "bili", scalers), max_gap=1)
    urine_rate_filled = backward_fill(
        recover_raw(df, "urine_rate", scalers), max_gap=48
    )
    subscores = [
        sofa_respiratory(df, scalers),
        sofa_cardiovascular(df, weight_raw, scalers),
        sofa_coagulation(df, scalers),
        sofa_liver(bili_filled),
        sofa_renal(crea_filled, urine_rate_filled, weight_raw),
        sofa_neuro(df),
    ]
    # Missing components contribute zero, including hours with no measurements.
    return np.nansum(np.stack(subscores, axis=1), axis=1)
