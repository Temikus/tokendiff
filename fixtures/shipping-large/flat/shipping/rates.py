"""Rate tables. Money is in cents, weights in grams, lengths in centimetres."""

ZONES = (
    "domestic",
    "uk",
    "eu_west",
    "eu_east",
    "nordics",
    "us",
    "canada",
    "apac",
    "latam",
    "world",
)
EU_ZONES = {"domestic", "eu_west", "eu_east", "nordics"}  # VAT, no customs
TIERS = (None, "silver", "gold")

BASE = {
    ("domestic", "standard"): 495,
    ("domestic", "express"): 1195,
    ("domestic", "overnight"): 1995,
    ("uk", "standard"): 1250,
    ("uk", "express"): 2450,
    ("uk", "overnight"): 3900,
    ("eu_west", "standard"): 1350,
    ("eu_west", "express"): 2750,
    ("eu_east", "standard"): 1450,
    ("eu_east", "express"): 2950,
    ("nordics", "standard"): 1550,
    ("nordics", "express"): 3150,
    ("us", "standard"): 2400,
    ("us", "express"): 4800,
    ("canada", "standard"): 2550,
    ("canada", "express"): 5100,
    ("apac", "standard"): 2950,
    ("apac", "express"): 5900,
    ("latam", "standard"): 3100,
    ("latam", "express"): 6200,
    ("world", "standard"): 3400,
    ("world", "express"): 6900,
}

# Weight: INCLUDED_G is in the base price; each started STEP_G after it costs STEP[zone],
# times STEP_FACTOR[service].
INCLUDED_G = 1000
STEP_G = 500
STEP = {
    "domestic": 100,
    "uk": 200,
    "eu_west": 225,
    "eu_east": 250,
    "nordics": 275,
    "us": 375,
    "canada": 400,
    "apac": 450,
    "latam": 475,
    "world": 500,
}
STEP_FACTOR = {"standard": 1, "express": 2, "overnight": 3}

MAX_WEIGHT_G = {
    "domestic": 30_000,
    "uk": 30_000,
    "eu_west": 25_000,
    "eu_east": 25_000,
    "nordics": 25_000,
    "us": 20_000,
    "canada": 20_000,
    "apac": 20_000,
    "latam": 15_000,
    "world": 15_000,
}
MAX_SIDE_CM = {
    "domestic": 200,
    "uk": 150,
    "eu_west": 150,
    "eu_east": 150,
    "nordics": 150,
    "us": 150,
    "canada": 150,
    "apac": 150,
    "latam": 120,
    "world": 120,
}

# Volumetric weight in grams is l*w*h / VOLUMETRIC_DIVISOR, rounded up. It is charged when it
# exceeds the real weight, except on the pairs listed here.
VOLUMETRIC_DIVISOR = 5
NO_VOLUMETRIC = {("domestic", "standard")}

# Oversize: a side over OVERSIZE_SIDE_CM or l+w+h over OVERSIZE_GIRTH_CM.
OVERSIZE_SIDE_CM = 100
OVERSIZE_GIRTH_CM = 200
OVERSIZE = {
    "domestic": 1500,
    "uk": 2000,
    "eu_west": 2500,
    "eu_east": 2500,
    "nordics": 2750,
    "us": 3500,
    "canada": 3500,
    "apac": 4500,
    "latam": 4500,
    "world": 5000,
}
NO_OVERSIZE = {
    ("domestic", "overnight"),
    ("uk", "overnight"),
    ("apac", "express"),
    ("latam", "express"),
    ("world", "express"),
}

# Remote areas, by postcode prefix (upper case, spaces ignored).
REMOTE_PREFIXES = {
    "domestic": ("97", "98", "99"),
    "uk": ("HS", "ZE", "KW", "IV"),
    "nordics": ("9",),
    "canada": ("X", "Y"),
}
REMOTE = {"domestic": 350, "uk": 650, "nordics": 750, "canada": 900}
NO_REMOTE = {"overnight"}

# Dangerous goods are refused by air, and to some zones altogether.
DANGEROUS = {
    "domestic": 1200,
    "uk": 1800,
    "eu_west": 2000,
    "eu_east": 2000,
    "nordics": 2200,
    "us": 2600,
    "canada": 2600,
    "latam": 3000,
}
NO_DANGEROUS_ZONES = {"apac", "world"}
AIR_SERVICES = {"express", "overnight"}
AIR_EXCEPT_ZONES = {"domestic"}  # domestic express and overnight go by road

SATURDAY = {
    ("domestic", "express"): 800,
    ("domestic", "overnight"): 1200,
    ("uk", "express"): 800,
    ("uk", "overnight"): 1200,
}

FUEL_PERCENT = {"standard": 0, "express": 5, "overnight": 8}
ZONE_FUEL_PERCENT = {"us": 2, "canada": 2, "apac": 4, "latam": 4, "world": 4}

# Members ship free on an order subtotal at or above these.
FREE_FROM = {
    ("domestic", "standard"): {"silver": 5000, "gold": 2500},
    ("domestic", "express"): {"gold": 10000},
    ("uk", "standard"): {"gold": 5000},
    ("eu_west", "standard"): {"gold": 7500},
}
MEMBER_PERCENT_OFF = {"silver": 10, "gold": 20}

# Insurance: 1% of the value above the included cover, rounded up, at least INSURANCE_MIN.
INCLUDED_COVER = {"standard": 0, "express": 10_000, "overnight": 10_000}
INSURANCE_PERCENT = 1
INSURANCE_MIN = 100
MAX_INSURED = {
    "domestic": 500_000,
    "uk": 250_000,
    "eu_west": 250_000,
    "eu_east": 250_000,
    "nordics": 250_000,
    "us": 200_000,
    "canada": 200_000,
    "apac": 100_000,
    "latam": 100_000,
    "world": 100_000,
}

# Customs handling, outside the EU, on contents worth CUSTOMS_FROM or more.
CUSTOMS_FROM = 15_000
CUSTOMS = {"uk": 350, "us": 450, "canada": 450, "apac": 450, "latam": 450, "world": 450}

VAT_PERCENT = 21
ROUND_TO = 5
