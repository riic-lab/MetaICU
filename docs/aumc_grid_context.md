# Sepsis onset in the hourly grid
[MetaICU's sepsis endpoint](../src/metaicu/common/grid/eep_labels.py) uses the first culture order accompanied by a rise in SOFA of at least two points. The same rule applies to AmsterdamUMCdb and MIMIC-IV.
## Hourly state
1. The [SOFA implementation](../src/metaicu/common/grid/_eep_sofa.py) sums six hourly scores for respiratory, cardiovascular, coagulation, liver, renal and neurological function. Missing components contribute zero.
2. At each hour $t$ with `samp = 1`, take the minimum SOFA over $[t-48,t]$ and the maximum over $[t,t+24]$. Include both endpoints and restrict both windows to the admission.
3. Mark the first hour where the maximum exceeds the minimum by at least two points. Earlier hours are negative and subsequent hours are unknown. If no hour qualifies, all hours are negative.
In AmsterdamUMCdb, `samp` indicates an order from one of 14 [procedure codes](../src/metaicu/aumcdb/grid/data/aumc_grid_feature_manifest_review.md#samp-culture-samplingorder-indicator-treatment-infection). The order serves as a proxy for suspected infection. The rule requires neither antibiotic administration nor a positive culture. TTE-JEPA uses an eight-hour prediction horizon for this endpoint.
## AmsterdamUMCdb sensitivity analysis
The following counts describe candidate infection proxies in 23,103 admissions with valid lengths of stay. They precede the SOFA calculation and cannot be interpreted as sepsis prevalence.
The paired definitions allow a culture order up to 24 hours after antibiotics or antibiotics up to 72 hours after a culture order.

| Policy | Candidate definition                                   | Admissions | Share |
| ------ | ------------------------------------------------------ | ---------- | ----- |
| P1     | Culture order, 20 ricu codes                           | 7,691      | 33.3% |
| P4     | Culture order, 14 MetaICU codes                        | 6,232      | 27.0% |
| P5     | Any antibiotic administration                          | 17,140     | 74.2% |
| P3     | Antibiotics or culture order at any time               | 17,488     | 75.7% |
| P2     | Paired antibiotics and culture order, 20 ricu codes    | 7,296      | 31.6% |
| P2b    | Paired antibiotics and culture order, 14 MetaICU codes | 5,841      | 25.3% |
| P6     | P2 plus any vasopressor exposure during the admission  | 5,987      | 25.9% |
The iCareFM reference count was 5,357 of 22,893 admissions (23.4%). The cohort and event definitions differ.
