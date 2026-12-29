# iCareFM preprocessing reference
Section numbers refer to the iCareFM supplementary material. The AmsterdamUMCdb implementation details below describe how MetaICU applies the published criteria.
## Admission inclusion criteria (A.2.2)
The supplement requires valid admission and discharge times, at least four hours of stay, at least four measurements and a maximum gap of 48 hours between measurements. It does not specify which observations count toward the last two criteria.
The AmsterdamUMCdb comparison used the 22,883 admissions in Table S1 as a reference. All three definitions required at least four hours of stay.

| Definition | Measurement types                                                                                   | Admissions | Difference from 22,883 |
| ---------- | --------------------------------------------------------------------------------------------------- | ---------- | ---------------------- |
| H1         | all 5 types (direct_numeric, derived_output_rate, categorical, treatment_indicator, treatment_rate) | 15,948     | -6,935                 |
| H2         | observations only (direct_numeric, derived_output_rate, categorical)                                | 15,917     | -6,966                 |
| **H3**     | **numeric vitals/labs only (direct_numeric, derived_output_rate)**                                  | **22,774** | **-109**               |
[MetaICU uses H3](../build/sampling.py). The pipeline counts distinct hours containing a numeric vital sign, laboratory measurement or derived output rate. It applies the criteria after hourly aggregation and before splitting. The resulting cohort is 109 admissions smaller than the published cohort. The counts alone cannot establish the exact measurement definition used in iCareFM.
## Treatment indicators (A.2.4, A.4.1–A.4.3)
An infusion contributes to each hour it overlaps. A bolus contributes to the hour of administration. The indicator is one if any qualifying administration covers that hour and zero otherwise. The grid models recorded administration times without extending them by drug half-life.
## Hourly grid construction pipeline (A.4.1)
The pipeline harmonizes units and removes implausible values before aggregating each hour.
- numeric observations -> **median** aggregation per bin
- categorical -> **mode** per bin
- binary (indicators) -> **any** per bin
- continuous treatment (infusion rates) -> **mean** aggregation per bin,
  with rate extracted "as accurately as possible given the available data
  w.r.t. time and amount"
- "No imputation is performed at this stage, time bins without any data
  remain empty."
## Scaling (A.4.2)
- Continuous observations: standardized (center + unit variance); log
  transform first "if deemed suitable".
- Categorical: one-hot encoded, with a dedicated class per variable for
  missing information.
- Continuous treatments: quantile-transformed to [0, 1], 0 = no medication.
- Treatment indicators: binary {0, 1}, 0 = no medication.
## Imputation (A.4.3)
- Observation variables: forward-filled indefinitely; anything still
  missing after that is imputed with 0 (= population mean, given standard
  scaling was already applied). Categorical missing -> the dedicated
  "missing" one-hot class.
- Treatment variables: **excluded** from forward-filling; missing is always
  filled with 0 (= no treatment), regardless of how long ago the last dose
  was given.
- `supp_o2_vent` is stored as a numeric channel with an observation mask, but uses
  zero-fill rather than numeric forward-fill. `samp` is a binary culture-order
  indicator, without a growth or positivity requirement, and is not forward-filled.
## Derived targets and observation masks
[MetaICU](../../../common/grid/derive_targets.py) computes two ratios before scaling. Both require observed inputs and a positive denominator.
- `pf_ratio = po2 / (fio2 / 100)` converts the recorded oxygen percentage to a fraction.
- `urine_rate_per_weight = urine_rate / weight` uses admission weight in kg.
Both cohorts use the 35 targets in `tte_targets.json`. AmsterdamUMCdb derives `bili_dir` from the conjugated fraction and total bilirubin measured at the same timestamp.
The grid records each numeric channel's `{tag}__observed` indicator before imputation. Categorical variables use a dedicated `{tag}__missing` class. Treatments have no observation mask.
Each row also contains the static fields age, weight, height, sex, admission urgency, admission origin and ethnicity. Missing scaled numeric values receive zero. AmsterdamUMCdb has no source for ethnicity.
## Downstream feature extraction (A.4.4)
The supplement describes rolling statistics over 8, 24 and 72 hours. These downstream features summarize continuous measurements, categorical missingness and treatment exposure. The base grid contains hourly observations.
## Task-specific imputation (A.5.1)
[Endpoint derivation](../../../common/grid/eep_labels.py) recovers measured values before applying task-specific rules. For circulatory failure, the algorithm first interpolates between lactate measurements less than six hours apart. Values at or below 2 mmol/L can fill remaining gaps across the admission. Higher values propagate at most six hours in either direction.
## Treatment concept curation (A.2.5)
The iCareFM authors selected predictive variables from the literature and refined the list with ICU clinicians. They report using a language model to assign preliminary labels to more than 16,000 free-text treatment entries from about half the datasets. Data scientists reviewed the labels, followed by two independent physician reviews.
## AmsterdamUMCdb benzodiazepine feature
The [rate calculation](../build/treatment_rate_formulas.py) sums weighted infusion rates for three drugs in order category 65. The binary indicator `benzdia_ind` also covers oxazepam and other routes of administration.

| Drug      | Item ID | Rate factor |
| --------- | ------- | ----------- |
| Midazolam | 7194    | 1           |
| Lorazepam | 7165    | 2           |
| Diazepam  | 7170    | 0.4         |
The relative weights for diazepam and lorazepam follow the VA/DoD oral reference values. The Ashton table gives different values for lorazepam and oxazepam. Neither table covers midazolam. The additional factor linking lorazepam to midazolam lacks a verified primary source. These weights are an approximation for feature aggregation and have no validated use for clinical dose conversion.
### Sources
- Department of Veterans Affairs, Department of Defense. *VA/DoD Clinical
  Practice Guideline for the Management of Substance Use Disorders.* 2021.
- Ashton CH. *The diagnosis and management of benzodiazepine dependence.*
  Curr Opin Psychiatry. 2005;18(3):249-255.
  doi:10.1097/01.yco.0000165594.60434.84 (table also in: Ashton,
  *Benzodiazepines: How They Work and How to Withdraw*, Institute of
  Neuroscience, Newcastle University, 2002; https://www.benzo.org.uk/bzequiv.htm)
- Both tabulated side by side in: ASAM/AAAP *Joint Clinical Practice
  Guideline on Benzodiazepine Tapering* (2025), "Benzodiazepine Dose
  Equivalents" table.
