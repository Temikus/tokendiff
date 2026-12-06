"""Shipping quotes. All money is in cents, all weights in grams."""


def quote(dest, service, weight_g, *, member=False, subtotal_cents=0, oversize=False):
    """Price of shipping one parcel, in cents. Raises ValueError for anything we can't ship."""
    total = 0
    if dest == "domestic":
        if weight_g <= 0 or weight_g > 30000:
            raise ValueError(f"cannot ship {weight_g} g to {dest}")
        if service == "standard":
            if member and subtotal_cents >= 5000:
                return 0
            total = 500
            if weight_g > 1000:
                steps = (weight_g - 1000) // 500
                if (weight_g - 1000) % 500 != 0:
                    steps = steps + 1
                total = total + steps * 100
            if oversize:
                total = total + 1500
            if member:
                total = total - total * 10 // 100
        elif service == "express":
            total = 1200
            if weight_g > 1000:
                steps = (weight_g - 1000) // 500
                if (weight_g - 1000) % 500 != 0:
                    steps = steps + 1
                total = total + steps * 200
            if oversize:
                total = total + 1500
            total = total + total * 5 // 100
            if member:
                total = total - total * 10 // 100
        else:
            raise ValueError(f"no {service} service to {dest}")
    elif dest == "eu" or dest == "world":
        if service == "standard" or service == "express":
            if weight_g <= 0 or weight_g > 20000:
                raise ValueError(f"cannot ship {weight_g} g to {dest}")
            if dest == "eu":
                if service == "standard":
                    total = 1500
                else:
                    total = 3000
            else:
                if service == "standard":
                    total = 2500
                else:
                    if oversize:
                        raise ValueError(f"no oversize {service} service to {dest}")
                    total = 5500
            if weight_g > 1000:
                steps = (weight_g - 1000) // 500
                if (weight_g - 1000) % 500 != 0:
                    steps = steps + 1
                if dest == "eu":
                    step = 250
                else:
                    step = 400
                if service == "express":
                    step = step * 2
                total = total + steps * step
            if oversize:
                total = total + 3000
            if service == "express":
                total = total + total * 5 // 100
            if member:
                total = total - total * 10 // 100
        else:
            raise ValueError(f"no {service} service to {dest}")
    else:
        raise ValueError(f"no {service} service to {dest}")
    return total
