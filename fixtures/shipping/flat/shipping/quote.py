"""Shipping quotes. All money is in cents, all weights in grams."""

BASE = {
    ("domestic", "standard"): 500,
    ("domestic", "express"): 1200,
    ("eu", "standard"): 1500,
    ("eu", "express"): 3000,
    ("world", "standard"): 2500,
    ("world", "express"): 5500,
}

INCLUDED_G = 1000
STEP_G = 500
STEP = {"domestic": 100, "eu": 250, "world": 400}  # per started STEP_G over INCLUDED_G
STEP_FACTOR = {"standard": 1, "express": 2}

MAX_WEIGHT_G = {"domestic": 30_000, "eu": 20_000, "world": 20_000}

OVERSIZE = {"domestic": 1500, "eu": 3000, "world": 3000}
NO_OVERSIZE = {("world", "express")}

FUEL_PERCENT = {"standard": 0, "express": 5}

FREE_FOR_MEMBERS_FROM = {("domestic", "standard"): 5000}  # order subtotal
MEMBER_PERCENT_OFF = 10


def quote(dest, service, weight_g, *, member=False, subtotal_cents=0, oversize=False):
    """Price of shipping one parcel, in cents. Raises ValueError for anything we can't ship."""
    if (dest, service) not in BASE:
        raise ValueError(f"no {service} service to {dest}")
    if not 0 < weight_g <= MAX_WEIGHT_G[dest]:
        raise ValueError(f"cannot ship {weight_g} g to {dest}")
    if oversize and (dest, service) in NO_OVERSIZE:
        raise ValueError(f"no oversize {service} service to {dest}")

    free_from = FREE_FOR_MEMBERS_FROM.get((dest, service))
    if member and free_from is not None and subtotal_cents >= free_from:
        return 0

    total = BASE[dest, service] + weight_charge(dest, service, weight_g)
    if oversize:
        total += OVERSIZE[dest]
    total += total * FUEL_PERCENT[service] // 100
    if member:
        total -= total * MEMBER_PERCENT_OFF // 100
    return total


def weight_charge(dest, service, weight_g):
    extra_g = max(0, weight_g - INCLUDED_G)
    steps = -(-extra_g // STEP_G)  # ceiling division
    return steps * STEP[dest] * STEP_FACTOR[service]
