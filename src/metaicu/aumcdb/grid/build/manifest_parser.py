"""Read accepted source matches and units from the reviewed AmsterdamUMCdb manifest.

Only matches marked keep enter extraction. Culture orders (samp) use
the same rules as other point-event treatment indicators.
"""

import logging
import re
from importlib.resources import files
from pathlib import Path

EXPECTED_TABLE = {
    "direct_numeric": "numericitems",
    "derived_output_rate": "numericitems",
    "categorical": "listitems",
    "treatment_indicator": "drugitems",
    "treatment_rate": "drugitems",
}
ALL_RECONSTRUCTION_TYPES = frozenset(EXPECTED_TABLE)
STRUCTURAL_ZERO_TAGS = {"tri", "pt", "milrin", "adh", "milrin_ind", "adh_ind"}

# Report source tables unsupported by the extractor for each reconstruction type.
SUPPORTED_TABLES = {
    # listitems only when a CATEGORICAL_CONSTANT override exists (unit_conversion_overrides.py) --
    # see extract_numeric._build_numeric_from_listitems_const
    "direct_numeric": {"numericitems", "listitems"},
    "derived_output_rate": {"numericitems", "listitems"},
    "categorical": {"listitems"},
    # Drug and process records span intervals. The other tables record point events.
    "treatment_indicator": {
        "drugitems",
        "processitems",
        "numericitems",
        "listitems",
        "procedureorderitems",
    },
    # Ultrafiltration rates come from fluid output measurements in numericitems.
    "treatment_rate": {"drugitems", "numericitems"},
}

log = logging.getLogger(__name__)

DEFAULT_REVIEWED_MANIFEST = Path(
    str(
        files("metaicu.aumcdb.grid").joinpath(
            "data/aumc_grid_feature_manifest_review.md"
        )
    )
)


def _parse_match_block(m_text):
    def field(name):
        mm = re.search(rf"- {name}: `([^`]*)`", m_text)
        return mm.group(1) if mm else None

    return {
        "decision": field("decision"),
        "table": field("table"),
        "itemid": field("itemid"),
        "ordercategoryid": field("ordercategoryid"),
        "valueid": field("valueid"),
        "raw_label": field("raw label") or field("raw value"),
        "standardized_label": field("standardized label"),
    }


def _parse_feature_block(block_text):
    rt = re.search(r"Reconstruction type: `([^`]*)`", block_text)
    tu = re.search(r"Target unit: `([^`]*)`", block_text)
    dec = re.search(r"^- Decision: `([^`]*)`", block_text, re.MULTILINE)
    match_blocks = re.split(r"\nmatch \d+:\n", block_text)[1:]
    matches = [_parse_match_block(mb) for mb in match_blocks]
    keep_matches = [m for m in matches if m["decision"] == "keep"]
    return {
        "reconstruction_type": rt.group(1) if rt else None,
        "target_unit": tu.group(1) if tu else None,
        "feature_decision": dec.group(1) if dec else None,
        "n_matches_total": len(matches),
        "n_keep": len(keep_matches),
        "keep_matches": keep_matches,
    }


def parse_manifest(manifest_path: Path | None = None, reconstruction_types=None):
    """Return accepted features and a report of skipped features and source-table anomalies."""
    reconstruction_types = set(reconstruction_types or ALL_RECONSTRUCTION_TYPES)
    path = manifest_path or DEFAULT_REVIEWED_MANIFEST
    text = Path(path).read_text()
    blocks = re.split(r"\n(?=### )", text)

    features = {}
    for b in blocks:
        m = re.match(r"### (\S+?),", b)
        if not m or m.group(1) == "tag":
            continue
        features[m.group(1)] = _parse_feature_block(b)

    in_scope, skipped_wrong_type, skipped_zero_keep, structural_zero, anomalies = (
        {},
        [],
        [],
        [],
        [],
    )
    for tag, info in features.items():
        rt = info["reconstruction_type"]
        if rt not in reconstruction_types:
            skipped_wrong_type.append((tag, rt))
            continue
        if info["n_keep"] == 0 and tag in STRUCTURAL_ZERO_TAGS:
            info["structural_zero"] = True
            structural_zero.append(tag)
            in_scope[tag] = info
            continue
        if info["n_keep"] == 0:
            skipped_zero_keep.append(tag)
            continue
        supported = SUPPORTED_TABLES[rt]
        for km in info["keep_matches"]:
            if km["table"] not in supported:
                anomalies.append((tag, rt, km["table"], km["itemid"], km["raw_label"]))
        in_scope[tag] = info

    report = {
        "n_total_blocks": len(features),
        "skipped_wrong_type": skipped_wrong_type,
        "skipped_zero_keep": skipped_zero_keep,
        "structural_zero": structural_zero,
        "anomalies": anomalies,
    }
    return in_scope, report


def log_report(report):
    log.info(f"Parsed {report['n_total_blocks']} feature blocks.")
    log.info(
        f"Skipped (reconstruction_type outside scope, {len(report['skipped_wrong_type'])}): "
        f"{sorted(set(rt for _, rt in report['skipped_wrong_type']), key=lambda x: (x is None, x))}"
    )
    log.info(
        f"Skipped (in-scope type but 0 keep matches -- {len(report['skipped_zero_keep'])}): "
        f"{report['skipped_zero_keep']}"
    )
    log.info(
        f"Retained as structural-zero shared-schema features "
        f"({len(report['structural_zero'])}): {report['structural_zero']}"
    )
    log.info(
        f"Cross-table anomalies flagged ({len(report['anomalies'])}) -- table not in "
        f"SUPPORTED_TABLES for this reconstruction_type, i.e. genuinely unhandled by "
        f"grid/extract_*.py, NOT auto-fixed:"
    )
    for tag, rt, table, itemid, label in report["anomalies"]:
        log.info(
            f"  {tag} ({rt}): kept match table={table} itemid={itemid} label={label!r} "
            f"-- primary table for this type={EXPECTED_TABLE[rt]}"
        )
