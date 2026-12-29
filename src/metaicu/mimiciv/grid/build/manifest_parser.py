"""Read accepted source matches and units from the reviewed MIMIC-IV manifest.

Static features are extracted separately. Keep prescription matches
with explicit NDC codes and report excluded bulk-table matches.
"""

import logging
import re
from importlib.resources import files
from pathlib import Path

log = logging.getLogger(__name__)

ALL_RECONSTRUCTION_TYPES = frozenset(
    {
        "direct_numeric",
        "derived_output_rate",
        "categorical",
        "treatment_indicator",
        "treatment_rate",
    }
)
DROPPED_TABLES = {"prescriptions", "diagnoses", "procedures_icd"}
STRUCTURAL_ZERO_TAGS = {"tri"}

DEFAULT_REVIEWED_MANIFEST = Path(
    str(
        files("metaicu.mimiciv.grid").joinpath(
            "data/mimic_grid_feature_manifest_review.md"
        )
    )
)


def _field(text, name):
    m = re.search(rf"- {name}: `([^`]*)`", text)
    return m.group(1) if m else None


def _parse_match_block(m_text):
    ndc_codes = _field(m_text, "NDC codes")
    return {
        "decision": _field(m_text, "decision"),
        "table": _field(m_text, "table"),
        "itemid": _field(m_text, "itemid"),
        "raw_label": _field(m_text, "raw label"),
        "raw_value": _field(m_text, "raw value"),
        "standardized_label": _field(m_text, "standardized label"),
        "ndc_codes": ndc_codes.split("|") if ndc_codes else [],
    }


def _parse_feature_block(block_text):
    rt = re.search(r"- Reconstruction type: `([^`]*)`", block_text)
    rt_value = rt.group(1) if rt else None
    tu = re.search(r"- Target unit: `([^`]*)`", block_text)
    mapping_status = re.search(r"- Mapping status: `([^`]*)`", block_text)
    match_blocks = re.split(r"\nmatch \d+[^\n:]*:\n", block_text)[1:]
    matches = [_parse_match_block(mb) for mb in match_blocks]
    keep_matches = [
        m
        for m in matches
        if m["decision"] == "keep"
        and (m["table"] not in DROPPED_TABLES or m["ndc_codes"])
    ]
    dropped_bulk = [
        m
        for m in matches
        if m["decision"] == "keep"
        and m["table"] in DROPPED_TABLES
        and not m["ndc_codes"]
    ]
    return {
        "reconstruction_type": rt_value,
        "target_unit": tu.group(1) if tu else None,
        "mapping_status": mapping_status.group(1) if mapping_status else None,
        "n_matches_total": len(matches),
        "n_keep": len(keep_matches),
        "keep_matches": keep_matches,
        "n_dropped_bulk": len(dropped_bulk),
    }


def parse_manifest(review_md_path=None, reconstruction_types=None):
    """Return accepted features and a report of skipped features and excluded matches."""
    reconstruction_types = set(reconstruction_types or ALL_RECONSTRUCTION_TYPES)
    text = Path(review_md_path or DEFAULT_REVIEWED_MANIFEST).read_text()
    blocks = re.split(r"\n(?=### )", text)

    features = {}
    for b in blocks:
        m = re.match(r"### (\S+?),", b)
        if not m or m.group(1) == "tag":
            continue
        features[m.group(1)] = _parse_feature_block(b)

    (
        in_scope,
        skipped_wrong_type,
        skipped_zero_keep,
        structural_zero,
        dropped_bulk_tables,
    ) = {}, [], [], [], []
    for tag, info in features.items():
        rt = info["reconstruction_type"]
        if rt not in reconstruction_types:
            skipped_wrong_type.append((tag, rt))
            continue
        if info["n_dropped_bulk"]:
            dropped_bulk_tables.append((tag, info["n_dropped_bulk"]))
        if info["n_keep"] == 0 and tag in STRUCTURAL_ZERO_TAGS:
            info["structural_zero"] = True
            structural_zero.append(tag)
            in_scope[tag] = info
            continue
        if info["n_keep"] == 0:
            skipped_zero_keep.append(tag)
            continue
        in_scope[tag] = info

    report = {
        "n_total_blocks": len(features),
        "skipped_wrong_type": skipped_wrong_type,
        "skipped_zero_keep": skipped_zero_keep,
        "structural_zero": structural_zero,
        "dropped_bulk_tables": dropped_bulk_tables,
    }
    return in_scope, report


def log_report(report):
    log.info(f"Parsed {report['n_total_blocks']} feature blocks.")
    log.info(
        f"In scope: {report['n_total_blocks'] - len(report['skipped_wrong_type']) - len(report['skipped_zero_keep'])}"
    )
    log.info(
        f"Skipped (reconstruction_type outside scope -- admission_context/unavailable/"
        f"derived_score, {len(report['skipped_wrong_type'])}): "
        f"{sorted(set(rt for _, rt in report['skipped_wrong_type']), key=lambda x: (x is None, x))}"
    )
    log.info(
        f"Skipped (0 keep matches after dropping prescriptions/diagnoses/procedures_icd, "
        f"{len(report['skipped_zero_keep'])}): {report['skipped_zero_keep']}"
    )
    log.info(
        f"Retained as structural-zero shared-schema features "
        f"({len(report['structural_zero'])}): {report['structural_zero']}"
    )
    if report["dropped_bulk_tables"]:
        log.warning(
            f"Tags with dropped bulk (prescriptions/diagnoses/procedures_icd) matches "
            f"(itemid-based candidates for these tags, if any, are still extracted -- "
            f"only the bulk-table rows are dropped): {report['dropped_bulk_tables']}"
        )
