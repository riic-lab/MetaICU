"""Hourly clinical states for early event prediction on the scaled ICU grid."""

import pickle
from pathlib import Path

import numpy as np
import polars as pl
from numpy.lib.stride_tricks import sliding_window_view

from ._eep_sofa import sofa_total
from ._eep_values import (
    backward_fill,
    fill_both,
    interpolate_short_gaps,
    pf_ratio,
    recover_raw,
)

EEP_TASKS = (
    "circulatory_failure",
    "respiratory_failure",
    "kidney_failure",
    "liver_failure",
    "hyperglycemia",
    "sepsis3",
    "decompensation",
    "live_discharge_24h",
)


def load_scalers(data_dir: str | Path) -> dict:
    """Read the fitted transforms from a trusted MetaICU grid directory."""
    with (Path(data_dir) / "scalers.pkl").open("rb") as file:
        return pickle.load(file)


def _impute_lactate(lact_raw: np.ndarray) -> np.ndarray:
    """Interpolate readings less than 6 h apart, then fill residual gaps.

    Values ≤2 mmol/L propagate across the admission and take priority over
    higher values, which propagate up to 6 h in each direction.
    """
    out = interpolate_short_gaps(lact_raw, max_separation=6)
    stable = np.where(lact_raw <= 2, lact_raw, np.nan)
    critical = np.where(lact_raw > 2, lact_raw, np.nan)
    for values, limit in ((stable, len(lact_raw)), (critical, 6)):
        out = np.where(np.isnan(out), fill_both(values, max_gap=limit), out)
    return out


def circulatory_failure_current_state(df: pl.DataFrame, scalers: dict) -> np.ndarray:
    map_raw = recover_raw(df, "map", scalers)
    lact_imputed = _impute_lactate(recover_raw(df, "lact", scalers))
    e = np.full(len(df), np.nan)
    e[(map_raw < 65) & (lact_imputed > 2)] = 1.0
    e[(map_raw > 65) & (lact_imputed < 2)] = 0.0
    return e


def respiratory_failure_current_state(df: pl.DataFrame, scalers: dict) -> np.ndarray:
    pf = pf_ratio(df, scalers)
    e = np.full(len(df), np.nan)
    e[pf < 100] = 1.0
    e[pf > 100] = 0.0
    return e


KDIGO_STAGE3_CREA_ABS_MG_DL = 4.0
KDIGO_STAGE3_CREA_ACUTE_RISE_MG_DL = 0.5
KDIGO_STAGE3_CREA_BASELINE_MULT = 3.0
KDIGO_STAGE3_URINE_MLKGH = 0.3
KDIGO_STAGE3_URINE_HOURS = 24
KDIGO_ANURIA_HOURS = 12


def _fill_creatinine(x: np.ndarray) -> np.ndarray:
    """Interpolate gaps under 48 h and extend the first and last values by up to 48 h."""
    out = interpolate_short_gaps(x, max_separation=48)
    observed = np.flatnonzero(~np.isnan(x))
    if observed.size:
        first, last = observed[0], observed[-1]
        out[max(0, first - 48) : first] = x[first]
        out[last + 1 : last + 49] = x[last]
    return out


def _trailing_window_all_below(
    x: np.ndarray, threshold: float, hours: int
) -> np.ndarray:
    """Require every hour in the trailing window to fall below the threshold."""
    T = len(x)
    out = np.zeros(T, dtype=bool)
    if hours <= 0 or T < hours:
        return out
    ok = ~np.isnan(x) & (x < threshold)
    counts = np.concatenate(([0], np.cumsum(ok)))
    out[hours - 1 :] = (counts[hours:] - counts[:-hours]) == hours
    return out


def kidney_failure_current_state(
    df: pl.DataFrame, weight_raw: float, scalers: dict
) -> np.ndarray:
    """Apply the stage 3 kidney injury criteria using the running minimum as baseline."""
    T = len(df)
    crea = _fill_creatinine(recover_raw(df, "crea", scalers))
    urine_rate = backward_fill(recover_raw(df, "urine_rate", scalers), max_gap=48)
    on_rrt = df["ufilt_ind"].to_numpy() == 1

    if np.isnan(weight_raw) or weight_raw <= 0:
        urine_per_kg = np.full(T, np.nan)
    else:
        urine_per_kg = urine_rate / weight_raw

    baseline = np.fmin.accumulate(crea)
    acute_rise = crea - np.concatenate(([np.nan], crea[:-1]))
    crea_stage3 = (crea >= KDIGO_STAGE3_CREA_BASELINE_MULT * baseline) | (
        (crea >= KDIGO_STAGE3_CREA_ABS_MG_DL)
        & (acute_rise >= KDIGO_STAGE3_CREA_ACUTE_RISE_MG_DL)
    )
    low_urine = _trailing_window_all_below(
        urine_per_kg, KDIGO_STAGE3_URINE_MLKGH, KDIGO_STAGE3_URINE_HOURS
    )
    anuria = _trailing_window_all_below(urine_rate, 1e-6, KDIGO_ANURIA_HOURS)
    urine_stage3 = low_urine | anuria

    positive = on_rrt | crea_stage3 | urine_stage3
    determinable = ~np.isnan(crea) & ~np.isnan(urine_per_kg)

    e = np.full(T, np.nan)
    e[positive] = 1.0
    e[determinable & ~positive] = 0.0
    return e


MELD_INTERCEPT = 6.43
MELD_BILI_COEF = 3.78
MELD_INR_COEF = 11.2
MELD_CREA_COEF = 9.57
MELD_LOG_FLOOR = 1.0
MELD_CREA_CEILING = 4.0
MELD_RECENT_DIALYSIS_HOURS_ACTIVE = 24
MELD_RECENT_DIALYSIS_WINDOW_HOURS = 168  # 7 days


def _meld_creatinine_adjusted(
    crea_filled: np.ndarray, ufilt_ind: np.ndarray
) -> np.ndarray:
    """Count at least 24 active ultrafiltration hours in the last seven days as dialysis."""
    padding = MELD_RECENT_DIALYSIS_WINDOW_HOURS - 1
    padded = np.pad(ufilt_ind.astype(np.float64), (padding, 0))
    windows = sliding_window_view(padded, MELD_RECENT_DIALYSIS_WINDOW_HOURS)
    recent_dialysis = windows.sum(axis=1) >= MELD_RECENT_DIALYSIS_HOURS_ACTIVE
    capped = np.clip(crea_filled, MELD_LOG_FLOOR, MELD_CREA_CEILING)
    return np.where(recent_dialysis, MELD_CREA_CEILING, capped)


def meld_score(df: pl.DataFrame, scalers: dict) -> np.ndarray:
    """Compute unrounded MELD from creatinine, bilirubin and INR. Require all three."""
    crea = fill_both(recover_raw(df, "crea", scalers), max_gap=1)
    bili = fill_both(recover_raw(df, "bili", scalers), max_gap=1)
    inr = fill_both(recover_raw(df, "inr_pt", scalers), max_gap=1)
    ufilt_ind = df["ufilt_ind"].to_numpy()

    crea_adj = _meld_creatinine_adjusted(crea, ufilt_ind)
    bili_adj = np.clip(bili, MELD_LOG_FLOOR, None)
    inr_adj = np.clip(inr, MELD_LOG_FLOOR, None)
    meld = (
        MELD_INTERCEPT
        + MELD_BILI_COEF * np.log(bili_adj)
        + MELD_INR_COEF * np.log(inr_adj)
        + MELD_CREA_COEF * np.log(crea_adj)
    )
    meld[np.isnan(crea) | np.isnan(bili) | np.isnan(inr)] = np.nan
    return meld


def liver_failure_current_state(df: pl.DataFrame, scalers: dict) -> np.ndarray:
    meld = meld_score(df, scalers)
    e = np.full(len(df), np.nan)
    e[meld > 30] = 1.0
    e[meld < 30] = 0.0
    return e


def hyperglycemia_current_state(df: pl.DataFrame, scalers: dict) -> np.ndarray:
    glu = recover_raw(df, "glu", scalers)
    e = np.full(len(df), np.nan)
    e[glu > 180] = 1.0
    e[glu < 180] = 0.0
    return e


def decompensation_current_state(T: int, died: bool | None) -> np.ndarray:
    """Mark only the final hour of an admission ending in death as positive."""
    if died is None:
        return np.full(T, np.nan)
    e = np.zeros(T, dtype=np.float64)
    if T > 0 and died:
        e[-1] = 1.0
    return e


def live_discharge_24h(
    T: int, died: bool | None, los_hours: float | None
) -> np.ndarray:
    """Label each anchor using the unrounded time to live ICU discharge."""
    labels = np.full(T, np.nan)
    if (
        died is None
        or los_hours is None
        or not np.isfinite(los_hours)
        or los_hours < T - 1
    ):
        return labels
    # Four hours of history and at least one subsequent grid row.
    anchors = np.arange(3, T - 1)
    remaining = los_hours - anchors
    labels[anchors] = (not died) & (remaining > 0) & (remaining <= 24)
    return labels


SEPSIS3_SOFA_RISE = 2
SEPSIS3_BASELINE_WINDOW_HOURS = 48
SEPSIS3_FORWARD_WINDOW_HOURS = 24


def _sepsis3_baseline_and_rise(sofa: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compare the minimum over [t−48, t] with the maximum over [t, t+24]."""
    back = np.concatenate((np.full(SEPSIS3_BASELINE_WINDOW_HOURS, np.nan), sofa))
    back_windows = sliding_window_view(back, SEPSIS3_BASELINE_WINDOW_HOURS + 1)
    back_real = ~np.isnan(back_windows)
    baseline = np.where(
        back_real.any(axis=1),
        np.where(back_real, back_windows, np.inf).min(axis=1),
        np.nan,
    )

    forward = np.concatenate((sofa, np.full(SEPSIS3_FORWARD_WINDOW_HOURS, np.nan)))
    forward_windows = sliding_window_view(forward, SEPSIS3_FORWARD_WINDOW_HOURS + 1)
    forward_real = ~np.isnan(forward_windows)
    forward_max = np.where(forward_real, forward_windows, -np.inf).max(axis=1)
    sofa_rose = (
        ~np.isnan(baseline)
        & forward_real.any(axis=1)
        & ((forward_max - baseline) >= SEPSIS3_SOFA_RISE)
    )
    return baseline, sofa_rose


def sepsis3_current_state(
    df: pl.DataFrame, weight_raw: float, scalers: dict
) -> np.ndarray:
    """Mark the first culture order with a SOFA increase of at least two points.

    Both datasets use the culture order as a proxy for suspected infection.
    Subsequent hours are unknown.
    """
    T = len(df)
    sofa = sofa_total(df, weight_raw, scalers)
    _, sofa_rose = _sepsis3_baseline_and_rise(sofa)

    suspected_infection = df["samp"].to_numpy() == 1
    onset_candidates = np.nonzero(suspected_infection & sofa_rose)[0]

    e = np.zeros(T)
    if onset_candidates.size:
        onset = int(onset_candidates[0])
        e[onset] = 1.0
        e[onset + 1 :] = np.nan
    return e


def build_eep_current_states(
    df: pl.DataFrame,
    weight_raw: float,
    died: bool | None,
    scalers: dict,
    *,
    los_hours: float | None = None,
) -> np.ndarray:
    """Return one row per hour for a single admission in chronological order.

    Pass weight in kg, admission outcome (None if unknown) and fractional
    length of stay from metadata.csv. The first seven columns are current
    states. The last is the LD@24h label at that hour. NaN marks missing data
    or an ineligible discharge anchor.
    """
    e_by_task = {
        "circulatory_failure": circulatory_failure_current_state(df, scalers),
        "respiratory_failure": respiratory_failure_current_state(df, scalers),
        "kidney_failure": kidney_failure_current_state(df, weight_raw, scalers),
        "liver_failure": liver_failure_current_state(df, scalers),
        "hyperglycemia": hyperglycemia_current_state(df, scalers),
        "sepsis3": sepsis3_current_state(df, weight_raw, scalers),
        "decompensation": decompensation_current_state(len(df), died),
        "live_discharge_24h": live_discharge_24h(len(df), died, los_hours),
    }
    return np.stack([e_by_task[task] for task in EEP_TASKS], axis=1).astype(np.float32)
