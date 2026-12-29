"""Align hourly grid schemas across cohorts after source-specific extraction.

Source item IDs are local to each dataset. Extract with the native
manifest, then pad missing features with structural zeros before scaling.
"""


def compute_union_matches(matches_by_cohort):
    """Return the reconstruction type and unit for each tag across cohorts.

    Raise an error if cohorts disagree on either field.
    """
    registry = {}
    for cohort, matches in matches_by_cohort.items():
        for tag, info in matches.items():
            entry = {
                "reconstruction_type": info["reconstruction_type"],
                "target_unit": info["target_unit"],
            }
            if tag in registry and registry[tag] != entry:
                raise ValueError(
                    f"tag {tag!r} disagrees across cohorts: {registry[tag]} (seen before {cohort!r}) "
                    f"vs {entry} ({cohort!r}) -- schema must be data-content invariant"
                )
            registry[tag] = entry
    return registry


def pad_matches_for_cohort(own_matches, union_registry):
    """Copy the cohort manifest and add absent tags with empty matches and structural_zero set."""
    padded = dict(own_matches)
    for tag, info in union_registry.items():
        if tag not in padded:
            padded[tag] = {
                **info,
                "keep_matches": [],
                "n_keep": 0,
                "structural_zero": True,
            }
    return padded


def compute_union_categorical_vocab(vocab_by_cohort):
    """Return the sorted union of standardized category labels for each tag."""
    union = {}
    for vocab in vocab_by_cohort.values():
        for tag, categories in vocab.items():
            union.setdefault(tag, set()).update(categories)
    return {tag: sorted(categories) for tag, categories in union.items()}
