"""Shipping quotes. Money is in cents, weights in grams, lengths in centimetres.

The order matters: refusals, then member free shipping, then the shipping charge (base,
weight, surcharges, fuel, member discount), then insurance and customs, then VAT and rounding.
"""

from shipping import rates as r


def quote(
    zone,
    service,
    weight_g,
    *,
    dims_cm=None,
    postcode="",
    dangerous=False,
    saturday=False,
    value_cents=0,
    insure=False,
    tier=None,
    subtotal_cents=0,
):
    """Price of shipping one parcel. Raises ValueError for anything we can't ship."""
    check(
        zone, service, weight_g, dims_cm, postcode, dangerous, saturday, value_cents, insure, tier
    )

    if ships_free(zone, service, tier, subtotal_cents):
        charge = 0
    else:
        charge = shipping_charge(zone, service, weight_g, dims_cm, postcode, dangerous, saturday)
        charge -= charge * r.MEMBER_PERCENT_OFF.get(tier, 0) // 100

    total = charge + insurance(zone, service, value_cents, insure) + customs(zone, value_cents)
    if zone in r.EU_ZONES:
        total += (total * r.VAT_PERCENT + 50) // 100
    return -(-total // r.ROUND_TO) * r.ROUND_TO


def check(
    zone, service, weight_g, dims_cm, postcode, dangerous, saturday, value_cents, insure, tier
):
    if tier not in r.TIERS:
        raise ValueError(f"unknown member tier {tier!r}")
    if (zone, service) not in r.BASE:
        raise ValueError(f"no {service} service to {zone}")
    if not 0 < weight_g <= r.MAX_WEIGHT_G[zone]:
        raise ValueError(f"cannot ship {weight_g} g to {zone}")
    if dims_cm is not None:
        if len(dims_cm) != 3 or min(dims_cm) <= 0:
            raise ValueError(f"bad dimensions {dims_cm!r}")
        if max(dims_cm) > r.MAX_SIDE_CM[zone]:
            raise ValueError(f"a side over {r.MAX_SIDE_CM[zone]} cm can't go to {zone}")
    if value_cents < 0 or (insure and value_cents == 0):
        raise ValueError(f"bad value {value_cents}")
    if insure and value_cents > r.MAX_INSURED[zone]:
        raise ValueError(f"cannot insure {value_cents} to {zone}")
    if is_oversize(dims_cm) and (zone, service) in r.NO_OVERSIZE:
        raise ValueError(f"no oversize {service} to {zone}")
    if is_remote(zone, postcode) and service in r.NO_REMOTE:
        raise ValueError(f"no {service} to remote postcode {postcode}")
    if dangerous and not dangerous_allowed(zone, service):
        raise ValueError(f"no dangerous goods by {service} to {zone}")
    if saturday and (zone, service) not in r.SATURDAY:
        raise ValueError(f"no Saturday {service} to {zone}")


def ships_free(zone, service, tier, subtotal_cents):
    threshold = r.FREE_FROM.get((zone, service), {}).get(tier)
    return threshold is not None and subtotal_cents >= threshold


def shipping_charge(zone, service, weight_g, dims_cm, postcode, dangerous, saturday):
    charge = r.BASE[zone, service] + weight_charge(zone, service, weight_g, dims_cm)
    if is_remote(zone, postcode):
        charge += r.REMOTE[zone]
    if is_oversize(dims_cm):
        charge += r.OVERSIZE[zone]
    if dangerous:
        charge += r.DANGEROUS[zone]
    if saturday:
        charge += r.SATURDAY[zone, service]
    fuel = r.FUEL_PERCENT[service] + r.ZONE_FUEL_PERCENT.get(zone, 0)
    return charge + charge * fuel // 100


def weight_charge(zone, service, weight_g, dims_cm):
    chargeable = weight_g
    if dims_cm is not None and (zone, service) not in r.NO_VOLUMETRIC:
        chargeable = max(weight_g, volumetric_g(dims_cm))
    extra_g = max(0, chargeable - r.INCLUDED_G)
    steps = -(-extra_g // r.STEP_G)
    return steps * r.STEP[zone] * r.STEP_FACTOR[service]


def volumetric_g(dims_cm):
    length, width, height = dims_cm
    return -(-(length * width * height) // r.VOLUMETRIC_DIVISOR)


def is_oversize(dims_cm):
    return dims_cm is not None and (
        max(dims_cm) > r.OVERSIZE_SIDE_CM or sum(dims_cm) > r.OVERSIZE_GIRTH_CM
    )


def is_remote(zone, postcode):
    code = postcode.replace(" ", "").upper()
    return bool(code) and code.startswith(r.REMOTE_PREFIXES.get(zone, ()))


def dangerous_allowed(zone, service):
    if zone in r.NO_DANGEROUS_ZONES:
        return False
    return service not in r.AIR_SERVICES or zone in r.AIR_EXCEPT_ZONES


def insurance(zone, service, value_cents, insure):
    if not insure:
        return 0
    extra = max(0, value_cents - r.INCLUDED_COVER[service])
    if extra == 0:
        return 0
    return max(r.INSURANCE_MIN, -(-extra * r.INSURANCE_PERCENT // 100))


def customs(zone, value_cents):
    if zone in r.EU_ZONES or value_cents < r.CUSTOMS_FROM:
        return 0
    return r.CUSTOMS[zone]
