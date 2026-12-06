"""Shipping quotes. Money is in cents, weights in grams, lengths in centimetres."""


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
    if tier is not None and tier != "silver" and tier != "gold":
        raise ValueError(f"unknown member tier {tier!r}")
    args = (
        service,
        weight_g,
        dims_cm,
        postcode,
        dangerous,
        saturday,
        value_cents,
        insure,
        tier,
        subtotal_cents,
    )
    if zone == "domestic":
        return quote_domestic(*args)
    elif zone == "uk":
        return quote_uk(*args)
    elif zone == "eu_west":
        return quote_eu_west(*args)
    elif zone == "eu_east":
        return quote_eu_east(*args)
    elif zone == "nordics":
        return quote_nordics(*args)
    elif zone == "us":
        return quote_us(*args)
    elif zone == "canada":
        return quote_canada(*args)
    elif zone == "apac":
        return quote_apac(*args)
    elif zone == "latam":
        return quote_latam(*args)
    elif zone == "world":
        return quote_world(*args)
    else:
        raise ValueError(f"no {service} service to {zone}")


def quote_domestic(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 30000:
            raise ValueError(f"cannot ship {weight_g} g to domestic")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 200 or dims_cm[1] > 200 or dims_cm[2] > 200:
                raise ValueError("a side over 200 cm can't go to domestic")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 500000:
                raise ValueError(f"cannot insure {value_cents} to domestic")
        remote = False
        code = postcode.replace(" ", "").upper()
        if code.startswith("97") or code.startswith("98") or code.startswith("99"):
            remote = True
        if saturday:
            raise ValueError("no Saturday standard to domestic")
        if (tier == "silver" and subtotal_cents >= 5000) or (
            tier == "gold" and subtotal_cents >= 2500
        ):
            total = 0
        else:
            total = 495
            weight = weight_g
            if weight > 1000:
                steps = (weight - 1000) // 500
                if (weight - 1000) % 500 != 0:
                    steps = steps + 1
                total = total + steps * 100
            if remote:
                total = total + 350
            if oversize:
                total = total + 1500
            if dangerous:
                total = total + 1200
            if tier == "silver":
                total = total - total * 10 // 100
            elif tier == "gold":
                total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        total = total + (total * 21 + 50) // 100
        if total % 5 != 0:
            total = total + 5 - total % 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 30000:
            raise ValueError(f"cannot ship {weight_g} g to domestic")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 200 or dims_cm[1] > 200 or dims_cm[2] > 200:
                raise ValueError("a side over 200 cm can't go to domestic")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 500000:
                raise ValueError(f"cannot insure {value_cents} to domestic")
        remote = False
        code = postcode.replace(" ", "").upper()
        if code.startswith("97") or code.startswith("98") or code.startswith("99"):
            remote = True
        if tier == "gold" and subtotal_cents >= 10000:
            total = 0
        else:
            total = 1195
            weight = weight_g
            if dims_cm is not None:
                volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
                if volumetric > weight:
                    weight = volumetric
            if weight > 1000:
                steps = (weight - 1000) // 500
                if (weight - 1000) % 500 != 0:
                    steps = steps + 1
                total = total + steps * 200
            if remote:
                total = total + 350
            if oversize:
                total = total + 1500
            if dangerous:
                total = total + 1200
            if saturday:
                total = total + 800
            total = total + total * 5 // 100
            if tier == "silver":
                total = total - total * 10 // 100
            elif tier == "gold":
                total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        total = total + (total * 21 + 50) // 100
        if total % 5 != 0:
            total = total + 5 - total % 5
    elif service == "overnight":
        if weight_g <= 0 or weight_g > 30000:
            raise ValueError(f"cannot ship {weight_g} g to domestic")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 200 or dims_cm[1] > 200 or dims_cm[2] > 200:
                raise ValueError("a side over 200 cm can't go to domestic")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                raise ValueError("no oversize overnight to domestic")
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 500000:
                raise ValueError(f"cannot insure {value_cents} to domestic")
        remote = False
        code = postcode.replace(" ", "").upper()
        if code.startswith("97") or code.startswith("98") or code.startswith("99"):
            raise ValueError(f"no overnight to remote postcode {postcode}")
        total = 1995
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000) // 500
            if (weight - 1000) % 500 != 0:
                steps = steps + 1
            total = total + steps * 300
        if dangerous:
            total = total + 1200
        if saturday:
            total = total + 1200
        total = total + total * 8 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        total = total + (total * 21 + 50) // 100
        if total % 5 != 0:
            total = total + 5 - total % 5
    else:
        raise ValueError(f"no {service} service to domestic")
    return total


def quote_uk(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 30000:
            raise ValueError(f"cannot ship {weight_g} g to uk")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 150:
                raise ValueError("a side over 150 cm can't go to uk")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 250000:
                raise ValueError(f"cannot insure {value_cents} to uk")
        remote = False
        code = postcode.replace(" ", "").upper()
        if (
            code.startswith("HS")
            or code.startswith("ZE")
            or code.startswith("KW")
            or code.startswith("IV")
        ):
            remote = True
        if saturday:
            raise ValueError("no Saturday standard to uk")
        if tier == "gold" and subtotal_cents >= 5000:
            total = 0
        else:
            total = 1250
            weight = weight_g
            if dims_cm is not None:
                volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
                if volumetric > weight:
                    weight = volumetric
            if weight > 1000:
                steps = (weight - 1000 + 499) // 500
                total = total + steps * 200
            if remote:
                total = total + 650
            if oversize:
                total = total + 2000
            if dangerous:
                total = total + 1800
            if tier == "silver":
                total = total - total * 10 // 100
            elif tier == "gold":
                total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        if value_cents >= 15000:
            total = total + 350
        total = (total + 4) // 5 * 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 30000:
            raise ValueError(f"cannot ship {weight_g} g to uk")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 150:
                raise ValueError("a side over 150 cm can't go to uk")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 250000:
                raise ValueError(f"cannot insure {value_cents} to uk")
        remote = False
        code = postcode.replace(" ", "").upper()
        if (
            code.startswith("HS")
            or code.startswith("ZE")
            or code.startswith("KW")
            or code.startswith("IV")
        ):
            remote = True
        if dangerous:
            raise ValueError("no dangerous goods by express to uk")
        total = 2450
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 400
        if remote:
            total = total + 650
        if oversize:
            total = total + 2000
        if saturday:
            total = total + 800
        total = total + total * 5 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        if value_cents >= 15000:
            total = total + 350
        total = (total + 4) // 5 * 5
    elif service == "overnight":
        if weight_g <= 0 or weight_g > 30000:
            raise ValueError(f"cannot ship {weight_g} g to uk")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 150:
                raise ValueError("a side over 150 cm can't go to uk")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                raise ValueError("no oversize overnight to uk")
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 250000:
                raise ValueError(f"cannot insure {value_cents} to uk")
        remote = False
        code = postcode.replace(" ", "").upper()
        if (
            code.startswith("HS")
            or code.startswith("ZE")
            or code.startswith("KW")
            or code.startswith("IV")
        ):
            raise ValueError(f"no overnight to remote postcode {postcode}")
        if dangerous:
            raise ValueError("no dangerous goods by overnight to uk")
        total = 3900
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 600
        if saturday:
            total = total + 1200
        total = total + total * 8 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        if value_cents >= 15000:
            total = total + 350
        total = (total + 4) // 5 * 5
    else:
        raise ValueError(f"no {service} service to uk")
    return total


def quote_eu_west(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 25000:
            raise ValueError(f"cannot ship {weight_g} g to eu_west")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 150 or dims_cm[1] > 150 or dims_cm[2] > 150:
                raise ValueError("a side over 150 cm can't go to eu_west")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 250000:
                raise ValueError(f"cannot insure {value_cents} to eu_west")
        if saturday:
            raise ValueError("no Saturday standard to eu_west")
        if tier == "gold" and subtotal_cents >= 7500:
            total = 0
        else:
            total = 1350
            weight = weight_g
            if dims_cm is not None:
                volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
                if volumetric > weight:
                    weight = volumetric
            if weight > 1000:
                steps = (weight - 1000) // 500
                if (weight - 1000) % 500 != 0:
                    steps = steps + 1
                total = total + steps * 225
            if oversize:
                total = total + 2500
            if dangerous:
                total = total + 2000
            if tier == "silver":
                total = total - total * 10 // 100
            elif tier == "gold":
                total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        total = total + (total * 21 + 50) // 100
        if total % 5 != 0:
            total = total + 5 - total % 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 25000:
            raise ValueError(f"cannot ship {weight_g} g to eu_west")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 150 or dims_cm[1] > 150 or dims_cm[2] > 150:
                raise ValueError("a side over 150 cm can't go to eu_west")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 250000:
                raise ValueError(f"cannot insure {value_cents} to eu_west")
        if dangerous:
            raise ValueError("no dangerous goods by express to eu_west")
        if saturday:
            raise ValueError("no Saturday express to eu_west")
        total = 2750
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000) // 500
            if (weight - 1000) % 500 != 0:
                steps = steps + 1
            total = total + steps * 450
        if oversize:
            total = total + 2500
        total = total + total * 5 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        total = total + (total * 21 + 50) // 100
        if total % 5 != 0:
            total = total + 5 - total % 5
    else:
        raise ValueError(f"no {service} service to eu_west")
    return total


def quote_eu_east(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 25000:
            raise ValueError(f"cannot ship {weight_g} g to eu_east")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 150:
                raise ValueError("a side over 150 cm can't go to eu_east")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 250000:
                raise ValueError(f"cannot insure {value_cents} to eu_east")
        if saturday:
            raise ValueError("no Saturday standard to eu_east")
        total = 1450
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 250
        if oversize:
            total = total + 2500
        if dangerous:
            total = total + 2000
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        total = total + (total * 21 + 50) // 100
        total = (total + 4) // 5 * 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 25000:
            raise ValueError(f"cannot ship {weight_g} g to eu_east")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 150:
                raise ValueError("a side over 150 cm can't go to eu_east")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 250000:
                raise ValueError(f"cannot insure {value_cents} to eu_east")
        if dangerous:
            raise ValueError("no dangerous goods by express to eu_east")
        if saturday:
            raise ValueError("no Saturday express to eu_east")
        total = 2950
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 500
        if oversize:
            total = total + 2500
        total = total + total * 5 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        total = total + (total * 21 + 50) // 100
        total = (total + 4) // 5 * 5
    else:
        raise ValueError(f"no {service} service to eu_east")
    return total


def quote_nordics(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 25000:
            raise ValueError(f"cannot ship {weight_g} g to nordics")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 150 or dims_cm[1] > 150 or dims_cm[2] > 150:
                raise ValueError("a side over 150 cm can't go to nordics")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 250000:
                raise ValueError(f"cannot insure {value_cents} to nordics")
        remote = False
        code = postcode.replace(" ", "").upper()
        if code.startswith("9"):
            remote = True
        if saturday:
            raise ValueError("no Saturday standard to nordics")
        total = 1550
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000) // 500
            if (weight - 1000) % 500 != 0:
                steps = steps + 1
            total = total + steps * 275
        if remote:
            total = total + 750
        if oversize:
            total = total + 2750
        if dangerous:
            total = total + 2200
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        total = total + (total * 21 + 50) // 100
        if total % 5 != 0:
            total = total + 5 - total % 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 25000:
            raise ValueError(f"cannot ship {weight_g} g to nordics")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 150 or dims_cm[1] > 150 or dims_cm[2] > 150:
                raise ValueError("a side over 150 cm can't go to nordics")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 250000:
                raise ValueError(f"cannot insure {value_cents} to nordics")
        remote = False
        code = postcode.replace(" ", "").upper()
        if code.startswith("9"):
            remote = True
        if dangerous:
            raise ValueError("no dangerous goods by express to nordics")
        if saturday:
            raise ValueError("no Saturday express to nordics")
        total = 3150
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000) // 500
            if (weight - 1000) % 500 != 0:
                steps = steps + 1
            total = total + steps * 550
        if remote:
            total = total + 750
        if oversize:
            total = total + 2750
        total = total + total * 5 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        total = total + (total * 21 + 50) // 100
        if total % 5 != 0:
            total = total + 5 - total % 5
    else:
        raise ValueError(f"no {service} service to nordics")
    return total


def quote_us(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 20000:
            raise ValueError(f"cannot ship {weight_g} g to us")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 150:
                raise ValueError("a side over 150 cm can't go to us")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 200000:
                raise ValueError(f"cannot insure {value_cents} to us")
        if saturday:
            raise ValueError("no Saturday standard to us")
        total = 2400
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 375
        if oversize:
            total = total + 3500
        if dangerous:
            total = total + 2600
        total = total + total * 2 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        if value_cents >= 15000:
            total = total + 450
        total = (total + 4) // 5 * 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 20000:
            raise ValueError(f"cannot ship {weight_g} g to us")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 150:
                raise ValueError("a side over 150 cm can't go to us")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 200000:
                raise ValueError(f"cannot insure {value_cents} to us")
        if dangerous:
            raise ValueError("no dangerous goods by express to us")
        if saturday:
            raise ValueError("no Saturday express to us")
        total = 4800
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 750
        if oversize:
            total = total + 3500
        total = total + total * 7 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        if value_cents >= 15000:
            total = total + 450
        total = (total + 4) // 5 * 5
    else:
        raise ValueError(f"no {service} service to us")
    return total


def quote_canada(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 20000:
            raise ValueError(f"cannot ship {weight_g} g to canada")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 150 or dims_cm[1] > 150 or dims_cm[2] > 150:
                raise ValueError("a side over 150 cm can't go to canada")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 200000:
                raise ValueError(f"cannot insure {value_cents} to canada")
        remote = False
        code = postcode.replace(" ", "").upper()
        if code.startswith("X") or code.startswith("Y"):
            remote = True
        if saturday:
            raise ValueError("no Saturday standard to canada")
        total = 2550
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000) // 500
            if (weight - 1000) % 500 != 0:
                steps = steps + 1
            total = total + steps * 400
        if remote:
            total = total + 900
        if oversize:
            total = total + 3500
        if dangerous:
            total = total + 2600
        total = total + total * 2 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        if value_cents >= 15000:
            total = total + 450
        if total % 5 != 0:
            total = total + 5 - total % 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 20000:
            raise ValueError(f"cannot ship {weight_g} g to canada")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 150 or dims_cm[1] > 150 or dims_cm[2] > 150:
                raise ValueError("a side over 150 cm can't go to canada")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 200000:
                raise ValueError(f"cannot insure {value_cents} to canada")
        remote = False
        code = postcode.replace(" ", "").upper()
        if code.startswith("X") or code.startswith("Y"):
            remote = True
        if dangerous:
            raise ValueError("no dangerous goods by express to canada")
        if saturday:
            raise ValueError("no Saturday express to canada")
        total = 5100
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000) // 500
            if (weight - 1000) % 500 != 0:
                steps = steps + 1
            total = total + steps * 800
        if remote:
            total = total + 900
        if oversize:
            total = total + 3500
        total = total + total * 7 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        if value_cents >= 15000:
            total = total + 450
        if total % 5 != 0:
            total = total + 5 - total % 5
    else:
        raise ValueError(f"no {service} service to canada")
    return total


def quote_apac(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 20000:
            raise ValueError(f"cannot ship {weight_g} g to apac")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 150:
                raise ValueError("a side over 150 cm can't go to apac")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 100000:
                raise ValueError(f"cannot insure {value_cents} to apac")
        if dangerous:
            raise ValueError("no dangerous goods by standard to apac")
        if saturday:
            raise ValueError("no Saturday standard to apac")
        total = 2950
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 450
        if oversize:
            total = total + 4500
        total = total + total * 4 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        if value_cents >= 15000:
            total = total + 450
        total = (total + 4) // 5 * 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 20000:
            raise ValueError(f"cannot ship {weight_g} g to apac")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 150:
                raise ValueError("a side over 150 cm can't go to apac")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                raise ValueError("no oversize express to apac")
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 100000:
                raise ValueError(f"cannot insure {value_cents} to apac")
        if dangerous:
            raise ValueError("no dangerous goods by express to apac")
        if saturday:
            raise ValueError("no Saturday express to apac")
        total = 5900
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 900
        total = total + total * 9 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        if value_cents >= 15000:
            total = total + 450
        total = (total + 4) // 5 * 5
    else:
        raise ValueError(f"no {service} service to apac")
    return total


def quote_latam(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 15000:
            raise ValueError(f"cannot ship {weight_g} g to latam")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 120 or dims_cm[1] > 120 or dims_cm[2] > 120:
                raise ValueError("a side over 120 cm can't go to latam")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 100000:
                raise ValueError(f"cannot insure {value_cents} to latam")
        if saturday:
            raise ValueError("no Saturday standard to latam")
        total = 3100
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000) // 500
            if (weight - 1000) % 500 != 0:
                steps = steps + 1
            total = total + steps * 475
        if oversize:
            total = total + 4500
        if dangerous:
            total = total + 3000
        total = total + total * 4 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        if value_cents >= 15000:
            total = total + 450
        if total % 5 != 0:
            total = total + 5 - total % 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 15000:
            raise ValueError(f"cannot ship {weight_g} g to latam")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if dims_cm[0] > 120 or dims_cm[1] > 120 or dims_cm[2] > 120:
                raise ValueError("a side over 120 cm can't go to latam")
            if (
                dims_cm[0] > 100
                or dims_cm[1] > 100
                or dims_cm[2] > 100
                or dims_cm[0] + dims_cm[1] + dims_cm[2] > 200
            ):
                raise ValueError("no oversize express to latam")
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 100000:
                raise ValueError(f"cannot insure {value_cents} to latam")
        if dangerous:
            raise ValueError("no dangerous goods by express to latam")
        if saturday:
            raise ValueError("no Saturday express to latam")
        total = 6200
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000) // 500
            if (weight - 1000) % 500 != 0:
                steps = steps + 1
            total = total + steps * 950
        total = total + total * 9 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        if value_cents >= 15000:
            total = total + 450
        if total % 5 != 0:
            total = total + 5 - total % 5
    else:
        raise ValueError(f"no {service} service to latam")
    return total


def quote_world(
    service,
    weight_g,
    dims_cm,
    postcode,
    dangerous,
    saturday,
    value_cents,
    insure,
    tier,
    subtotal_cents,
):
    if service == "standard":
        if weight_g <= 0 or weight_g > 15000:
            raise ValueError(f"cannot ship {weight_g} g to world")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 120:
                raise ValueError("a side over 120 cm can't go to world")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                oversize = True
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 100000:
                raise ValueError(f"cannot insure {value_cents} to world")
        if dangerous:
            raise ValueError("no dangerous goods by standard to world")
        if saturday:
            raise ValueError("no Saturday standard to world")
        total = 3400
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 500
        if oversize:
            total = total + 5000
        total = total + total * 4 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            fee = (value_cents + 99) // 100
            if fee < 100:
                fee = 100
            total = total + fee
        if value_cents >= 15000:
            total = total + 450
        total = (total + 4) // 5 * 5
    elif service == "express":
        if weight_g <= 0 or weight_g > 15000:
            raise ValueError(f"cannot ship {weight_g} g to world")
        oversize = False
        if dims_cm is not None:
            if len(dims_cm) != 3 or dims_cm[0] <= 0 or dims_cm[1] <= 0 or dims_cm[2] <= 0:
                raise ValueError(f"bad dimensions {dims_cm!r}")
            if max(dims_cm) > 120:
                raise ValueError("a side over 120 cm can't go to world")
            if max(dims_cm) > 100 or sum(dims_cm) > 200:
                raise ValueError("no oversize express to world")
        if value_cents < 0:
            raise ValueError(f"bad value {value_cents}")
        if insure:
            if value_cents == 0:
                raise ValueError(f"bad value {value_cents}")
            if value_cents > 100000:
                raise ValueError(f"cannot insure {value_cents} to world")
        if dangerous:
            raise ValueError("no dangerous goods by express to world")
        if saturday:
            raise ValueError("no Saturday express to world")
        total = 6900
        weight = weight_g
        if dims_cm is not None:
            volumetric = (dims_cm[0] * dims_cm[1] * dims_cm[2] + 4) // 5
            if volumetric > weight:
                weight = volumetric
        if weight > 1000:
            steps = (weight - 1000 + 499) // 500
            total = total + steps * 1000
        total = total + total * 9 // 100
        if tier == "silver":
            total = total - total * 10 // 100
        elif tier == "gold":
            total = total - total * 20 // 100
        if insure:
            if value_cents > 10000:
                fee = (value_cents - 10000 + 99) // 100
                if fee < 100:
                    fee = 100
                total = total + fee
        if value_cents >= 15000:
            total = total + 450
        total = (total + 4) // 5 * 5
    else:
        raise ValueError(f"no {service} service to world")
    return total
