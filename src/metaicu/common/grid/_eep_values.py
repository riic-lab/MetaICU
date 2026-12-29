"""Recover measured values and fill short gaps for clinical endpoint calculation."""

import numpy as np
import polars as pl


def _unscale_observation(z: np.ndarray, scaler: dict) -> np.ndarray:
    destandardized = z * scaler["std"] + scaler["mean"]
    log_kind = scaler["log"]
    if log_kind == "log1p":
        return np.expm1(destandardized)
    if log_kind == "signed_log1p":
        return np.sign(destandardized) * np.expm1(np.abs(destandardized))
    return destandardized


def _unscale_treatment(z: np.ndarray, scaler: dict) -> np.ndarray:
    """Treat zero as no dose. A nonzero dose without a fitted transform is unknown."""
    qt = scaler["transformer"]
    out = np.zeros_like(z)
    if qt is None:
        return np.where(z == 0, 0.0, np.nan)
    nonzero = z != 0
    if nonzero.any():
        out[nonzero] = qt.inverse_transform(z[nonzero].reshape(-1, 1)).flatten()
    return out


def recover_raw(df: pl.DataFrame, tag: str, scalers: dict) -> np.ndarray:
    """Undo scaling and mask imputed hours before applying task-specific rules."""
    observed = df[f"{tag}__observed"].to_numpy().astype(bool)
    z = df[tag].to_numpy().astype(np.float64)
    physical = _unscale_observation(z, scalers[tag])
    return np.where(observed, physical, np.nan)


def raw_treatment_rate(df: pl.DataFrame, tag: str, scalers: dict) -> np.ndarray:
    z = df[tag].to_numpy().astype(np.float64)
    return _unscale_treatment(z, scalers[tag])


def forward_fill(x: np.ndarray, max_gap: int) -> np.ndarray:
    T = len(x)
    if T == 0:
        return x.copy()
    positions = np.arange(T)
    real = ~np.isnan(x)
    last_idx = np.maximum.accumulate(np.where(real, positions, -1))
    fill = ~real & (last_idx >= 0) & ((positions - last_idx) <= max_gap)
    out = x.copy()
    out[fill] = x[last_idx[fill]]
    return out


def backward_fill(x: np.ndarray, max_gap: int) -> np.ndarray:
    return forward_fill(x[::-1], max_gap)[::-1]


def fill_both(x: np.ndarray, max_gap: int) -> np.ndarray:
    """Prefer the preceding measurement when both directions can fill an hour."""
    ff = forward_fill(x, max_gap)
    bf = backward_fill(x, max_gap)
    return np.where(~np.isnan(ff), ff, bf)


def pf_ratio(df: pl.DataFrame, scalers: dict) -> np.ndarray:
    """Convert FiO2 from percent to a fraction after filling each input separately."""
    po2 = fill_both(recover_raw(df, "po2", scalers), max_gap=1)
    fio2 = fill_both(recover_raw(df, "fio2", scalers), max_gap=1) / 100.0
    with np.errstate(divide="ignore", invalid="ignore"):
        return po2 / fio2


def interpolate_short_gaps(x: np.ndarray, max_separation: int) -> np.ndarray:
    """Interpolate only between measurements strictly less than max_separation hours apart."""
    out = x.copy()
    observed = np.flatnonzero(~np.isnan(x))
    for start, end in zip(observed[:-1], observed[1:]):
        if 1 < end - start < max_separation:
            out[start + 1 : end] = np.interp(
                np.arange(start + 1, end), [start, end], [x[start], x[end]]
            )
    return out
