#!/usr/bin/env python3
"""Plot one hourly feature heatmap per ICU admission.

Rows group features by reconstruction type. Numeric values are clipped at
the 1st and 99th percentiles and scaled to [0, 1]. Categorical values use
scaled category indices. Gray cells indicate missing values. Red lines mark
the first and last hours. Outcome labels come from the admission metadata.
"""

import argparse
from pathlib import Path

import json
import matplotlib
import numpy as np
import polars as pl

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import Normalize
from matplotlib.patches import Patch

BLOCK_ORDER = [
    "direct_numeric",
    "derived_output_rate",
    "categorical",
    "treatment_indicator",
    "treatment_rate",
]


def parse_args():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        required=True,
        help="grid output dir: {train,val,test}/*.parquet + metadata.csv",
    )
    parser.add_argument(
        "--admission-ids",
        type=int,
        nargs="+",
        default=None,
        help="explicit list of admissionids to plot; default = auto-pick 5",
    )
    parser.add_argument("--n-patients", type=int, default=5)
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="default: {dataset-dir}/plots/patient_grid_heatmaps.png",
    )
    return parser.parse_args()


def pick_admission_ids(metadata, n):
    """Sample evenly spaced length-of-stay ranks among stays of at least 24 hours."""
    sub = metadata.filter(pl.col("los_hours") >= 24).sort("los_hours")
    if sub.height <= n:
        return sub["admissionid"].to_list()
    positions = np.linspace(0, sub.height - 1, n).round().astype(int)
    return [sub["admissionid"][int(i)] for i in positions]


def load_admission_frame(dataset_dir, metadata, admid, feature_order):
    """Read one admission from the shard named in its metadata."""
    shard_file = metadata.filter(pl.col("admissionid") == admid)["shard_file"][0]
    shard = pl.read_parquet(dataset_dir / shard_file)
    return shard.filter(pl.col("admissionid") == admid).select(["hour"] + feature_order)


def normalize_columns(combined, feature_order):
    """Returns {feature: (kind, transform)} where kind is 'numeric' or 'categorical' and
    transform is either (lo, hi) clip bounds or a {label: code} mapping."""
    norm = {}
    for feat in feature_order:
        col = combined[feat]
        if col.dtype == pl.Utf8:
            cats = sorted(col.drop_nulls().unique().to_list())
            norm[feat] = ("categorical", {c: i for i, c in enumerate(cats)})
        else:
            vals = col.drop_nulls()
            if vals.len() == 0:
                norm[feat] = ("numeric", (0.0, 1.0))
                continue
            lo, hi = vals.quantile(0.01), vals.quantile(0.99)
            if lo == hi:
                hi = lo + 1.0
            norm[feat] = ("numeric", (lo, hi))
    return norm


def build_matrix(df, feature_order, norm):
    n_hours = int(df["hour"].max()) + 1
    mat = np.full((len(feature_order), n_hours), np.nan)
    hours = df["hour"].to_numpy().astype(int)
    for i, feat in enumerate(feature_order):
        kind, transform = norm[feat]
        col = df[feat]
        if kind == "categorical":
            codes = (
                col.replace_strict(transform, default=None, return_dtype=pl.Int64)
                .to_numpy()
                .astype(float)
            )
            n_cats = max(len(transform) - 1, 1)
            scaled = codes / n_cats
        else:
            lo, hi = transform
            vals = col.to_numpy().astype(float)
            scaled = np.clip((vals - lo) / (hi - lo), 0, 1)
        mat[i, hours] = scaled
    return mat


def main():
    args = parse_args()
    out_path = args.out or (args.dataset_dir / "plots" / "patient_grid_heatmaps.png")
    schema = json.load(open(args.dataset_dir / "feature_schema.json"))
    metadata = pl.read_csv(args.dataset_dir / "metadata.csv")

    admission_ids = args.admission_ids or pick_admission_ids(metadata, args.n_patients)
    print(f"Plotting admissions: {admission_ids}")

    # A bounded sample can omit rare features listed in the schema.
    any_shard = pl.read_parquet(args.dataset_dir / metadata["shard_file"][0])
    grid_columns = set(any_shard.columns) - {"hour"}
    feature_order = [
        tag
        for rt in BLOCK_ORDER
        for tag, info in schema.items()
        if info["reconstruction_type"] == rt and tag in grid_columns
    ]
    dropped = (
        set(schema)
        & {t for t in schema if schema[t]["reconstruction_type"] in BLOCK_ORDER}
    ) - set(feature_order)
    if dropped:
        print(
            f"Note: {len(dropped)} resolved features absent from this dataset's grid entirely "
            f"(0 rows in all {metadata.height} admissions): {sorted(dropped)}"
        )
    block_sizes = [
        sum(1 for tag in feature_order if schema[tag]["reconstruction_type"] == rt)
        for rt in BLOCK_ORDER
    ]

    frames = {
        a: load_admission_frame(args.dataset_dir, metadata, a, feature_order)
        for a in admission_ids
    }

    combined = pl.concat(
        [f.select(feature_order) for f in frames.values()], how="vertical_relaxed"
    )
    norm = normalize_columns(combined, feature_order)

    fig, axes = plt.subplots(
        len(admission_ids), 1, figsize=(22, 5 * len(admission_ids)), squeeze=False
    )
    for row, admid in enumerate(admission_ids):
        ax = axes[row, 0]
        df = frames[admid]
        mat = build_matrix(df, feature_order, norm)

        masked = np.ma.masked_invalid(mat)
        cmap = matplotlib.colormaps["viridis"].copy()
        cmap.set_bad("lightgray")
        im = ax.imshow(
            masked,
            aspect="auto",
            cmap=cmap,
            norm=Normalize(0, 1),
            interpolation="nearest",
            extent=(0, mat.shape[1], len(feature_order), 0),
        )

        cum = 0
        for size, rt in zip(block_sizes, BLOCK_ORDER):
            if size == 0:
                continue
            ax.axhline(cum, color="white", lw=1.5)
            ax.text(
                -mat.shape[1] * 0.012,
                cum + size / 2,
                rt,
                ha="right",
                va="center",
                fontsize=8,
            )
            cum += size

        died = metadata.filter(pl.col("admissionid") == admid)["outcome"][0] == "died"
        outcome = "Death recorded" if died else "Discharged alive"
        ax.axvline(0, color="red", lw=2)
        ax.axvline(mat.shape[1] - 1, color="red", lw=2)
        ax.text(0, -1.5, "t=0", color="red", fontsize=9, ha="center")
        ax.text(mat.shape[1] - 1, -1.5, outcome, color="red", fontsize=9, ha="center")

        ax.set_title(
            f"admission {admid} -- LOS {mat.shape[1]}h -- {outcome}", fontsize=11
        )
        ax.set_xlabel("hour since admission")
        ax.set_yticks([])
        ax.set_xlim(0, mat.shape[1])

    legend_patches = [Patch(facecolor="lightgray", label="missing / no data")]
    fig.legend(handles=legend_patches, loc="upper right", fontsize=9)
    fig.colorbar(
        im,
        ax=axes.ravel().tolist(),
        label="per-feature normalized value (1st-99th pct clip, min-max)",
        fraction=0.01,
        pad=0.01,
    )
    fig.suptitle(
        "v1 grid output -- per-patient feature heatmaps (rows grouped by reconstruction type)",
        fontsize=14,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=100, bbox_inches="tight")
    print(f"Saved {out_path}")


if __name__ == "__main__":
    main()
