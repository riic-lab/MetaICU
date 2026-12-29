"""Convert AmsterdamUMCdb observations to the units in the feature manifest.

Keys are (tag, itemid) strings. Unlisted pairs retain their recorded values.
Some source units are ambiguous. For example, item 12311 records oxygen
saturation as a fraction despite the source unit "Geen".
"""

# value_target = value_raw * FACTOR
UNIT_FACTOR = {
    ("po2", "21214"): 7.50062,  # kPa -> mmHg
    ("pco2", "21213"): 7.50062,  # kPa -> mmHg
    ("bili", "9945"): 1 / 17.1,  # umol/L -> mg/dL
    ("bili", "6813"): 1 / 17.1,  # umol -> mg/dL
    ("phos", "9935"): 3.097,  # mmol/L -> mg/dL (phosphorus)
    ("phos", "6828"): 3.097,
    ("peep", "8862"): 1.0197,  # mbar -> cmH2O
    ("peep", "8879"): 1.0197,
    ("peep", "9666"): 1.0197,
    ("peak", "8877"): 1.0197,
    ("ps", "8865"): 1.0197,
    ("tv", "8851"): 1000.0,  # mislabeled 'ml' but actually L-scale
    ("ca", "9933"): 40.078 / 10,  # mmol/L -> mg/dL (calcium, atomic weight 40.078)
    ("ca", "6817"): 40.078 / 10,
    ("crea", "9941"): 113.12 / 10000,  # umol/L -> mg/dL (creatinine, MW 113.12)
    ("crea", "6836"): 113.12 / 10000,
    ("glu", "9947"): 180.156 / 10,  # mmol/L -> mg/dL (glucose, MW 180.156)
    ("glu", "9557"): 180.156 / 10,
    ("glu", "6833"): 180.156 / 10,
    ("mg", "9952"): 24.305 / 10,  # mmol/L -> mg/dL (magnesium, atomic weight 24.305)
    ("mg", "6839"): 24.305 / 10,
    ("mg", "9953"): 24.305 / 10,
    ("hgb", "10286"): 1.6114,  # mmol/L -> g/dL (hemoglobin, standard clinical factor)
    ("hgb", "9960"): 1.6114,
    ("hgb", "9553"): 1.6114,
    ("hgb", "6778"): 1.6114,
    ("hgb", "19703"): 1.6114,
    ("fgn", "10175"): 100.0,  # g/L -> mg/dL (dimensional, exact)
    ("fgn", "9989"): 100.0,
    ("fgn", "6776"): 100.0,
    ("alb", "9937"): 0.1,  # g/L -> g/dL (dimensional, exact)
    ("alb", "6801"): 0.1,
    ("alb", "14349"): 0.1,
    ("bun", "9943"): 2.8,  # mmol/L urea -> mg/dL BUN
    ("bun", "6850"): 2.8,
    ("sao2", "12311"): 100.0,  # fraction -> percent
    ("plateau", "8878"): 1.0197,  # mbar -> cmH2O
}

# value_target = value_raw * AFFINE[tag,itemid][0] + AFFINE[tag,itemid][1]
UNIT_AFFINE = {
    ("hba1c", "16166"): (0.09148, 2.152),  # mmol/mol (IFCC) -> % (NGSP)
}

# Hematocrit items mix fractions and percentages. Multiply readings at or
# below the threshold by 100 and retain larger percentages.
CONDITIONAL_PERCENT_ITEMIDS = {("hct", "11545"), ("hct", "11423"), ("hct", "6777")}
CONDITIONAL_PERCENT_THRESHOLD = 1.5

# listitems rows where the categorical valueid stands in for a fixed numeric constant
# (keys are (tag, itemid, valueid))
CATEGORICAL_CONSTANT = {
    ("peep", "15142", "1"): 7.5,
    ("peep", "15142", "2"): 10.0,
}

# Exclude matches whose units are incompatible with the target.
EXCLUDE_FROM_POOLING = {
    ("neut", "14254"),  # 10^9/l absolute count, target unit is % (relative fraction)
}

# Treat -1 as a suspected device code for pulmonary artery pressures
# and remove it before unit conversion or forward filling. Retain -1 for
# intracranial pressure, where nearby negative values also occur.
SENTINEL_VALUES = {
    ("mpap", "6645"): {-1.0},
    ("spap", "6644"): {-1.0},
    ("dpap", "6646"): {-1.0},
}
