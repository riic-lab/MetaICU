# AmsterdamUMCdb airway categories
The [airway manifest](../src/metaicu/aumcdb/grid/data/aumc_grid_feature_manifest_review.md#airway-type-of-airway-ventilation-observation-respiratory) maps each retained `listitems` pair to a category. The [extractor](../src/metaicu/aumcdb/grid/build/extract_numeric.py) takes the most frequent label per hour and breaks ties alphabetically.

| Category                           | Item ID and value IDs                                                              |
| ---------------------------------- | ---------------------------------------------------------------------------------- |
| Endotracheal tube                  | 6735 (8), 19640 (15), 19637 (9), 12751 (1, 2), 12625 (1), 12623 (2–7), 12624 (3–6) |
| Tracheostomy                       | 8189 (11, 18, 19)                                                                  |
| No artificial airway (low-flow O2) | 8189 (1–4, 7–14, 17)                                                               |
| CPAP/NIV                           | 8189 (16)                                                                          |
Tube depth, size, route and reference point can identify an endotracheal tube when the explicit intubation flag is absent. Item 13397, value 1 records the reason for restraint and is excluded. Hours without a new observation carry the preceding category forward. Before the first observation the grid uses the missing category.
## Ambiguous source code
The manifest retains item 8189, value 11 (`Trach.stoma`) twice. Match 17 assigns tracheostomy and match 29 assigns low-flow oxygen. Both entries contribute to the hourly mode. When this is the only observation in an hour, the alphabetical tie-break selects low-flow oxygen.
