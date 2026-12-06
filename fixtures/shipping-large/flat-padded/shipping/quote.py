"""Shipping quotes. Money is in cents, weights in grams, lengths in centimetres.

The order matters: refusals, then member free shipping, then the shipping charge (base,
weight, surcharges, fuel, member discount), then insurance and customs, then VAT and rounding.
"""

import collections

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
    record_quote(zone, service, weight_g, postcode)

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


def format_price_domestic(cents):
    """A price as shown to customers shipping to Domestic."""
    return f"€{cents // 100}.{cents % 100:02d}"


def label_lines_domestic(name, street, city, postcode):
    """Address block for a Domestic label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "NETHERLANDS",
    ]


def tracking_url_domestic(tracking_number):
    """Where a Domestic parcel can be tracked."""
    return f"https://track.post.example/parcel/{tracking_number.strip().upper()}"


def customs_line_domestic(contents, value_cents):
    """One line of the customs declaration for Domestic."""
    return f"{contents.strip()[:40]:<40} €{value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_domestic():
    """Courier pickup windows at the warehouse for Domestic parcels."""
    return [
        "08:00-10:00",
        "10:00-12:00",
        "12:00-14:00",
        "14:00-16:00",
        "16:00-18:00",
    ]


def holidays_domestic():
    """Days nothing is delivered in Domestic, as YYYY-MM-DD."""
    return (
        "2027-01-01",
        "2027-06-08",
        "2027-11-15",
        "2027-04-22",
        "2027-09-01",
        "2027-02-08",
    )


def restricted_items_domestic():
    """Contents that need a manual check before they go to Domestic."""
    return (
        "lithium batteries",
        "perfume",
        "aerosols",
        "nail polish",
        "alcohol",
        "tobacco",
        "seeds",
        "fresh food",
        "medicines",
        "knives",
        "magnets",
        "paint",
    )


def return_label_lines_domestic(name, street, city, postcode):
    """Address block for a return label from Domestic, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "NETHERLANDS",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_domestic():
    """The sorting depot that Domestic parcels leave from."""
    return {
        "name": "Domestic hub",
        "code": "DOM-01",
        "dock": 1,
        "manager": "A. de Vries",
        "phone": "+31 20 555 1000",
    }


def carrier_domestic_standard():
    """Who carries standard parcels to Domestic."""
    return "PostNL Parcel"


def delivery_days_domestic_standard():
    """Working days from dispatch to delivery for standard to Domestic: (soonest, latest)."""
    return (1, 2)


def cutoff_domestic_standard():
    """Latest order time, local, for standard to Domestic to leave the same day."""
    return "16:00"


def service_summary_domestic_standard():
    """What the checkout page says about standard to Domestic."""
    return {
        "title": "Standard to Domestic",
        "carrier": "PostNL Parcel",
        "days": "1-2 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_domestic_express():
    """Who carries express parcels to Domestic."""
    return "PostNL Express"


def delivery_days_domestic_express():
    """Working days from dispatch to delivery for express to Domestic: (soonest, latest)."""
    return (1, 1)


def cutoff_domestic_express():
    """Latest order time, local, for express to Domestic to leave the same day."""
    return "17:30"


def service_summary_domestic_express():
    """What the checkout page says about express to Domestic."""
    return {
        "title": "Express to Domestic",
        "carrier": "PostNL Express",
        "days": "1-1 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


def carrier_domestic_overnight():
    """Who carries overnight parcels to Domestic."""
    return "PostNL Night"


def delivery_days_domestic_overnight():
    """Working days from dispatch to delivery for overnight to Domestic: (soonest, latest)."""
    return (0, 1)


def cutoff_domestic_overnight():
    """Latest order time, local, for overnight to Domestic to leave the same day."""
    return "19:00"


def service_summary_domestic_overnight():
    """What the checkout page says about overnight to Domestic."""
    return {
        "title": "Overnight to Domestic",
        "carrier": "PostNL Night",
        "days": "0-1 working days",
        "cutoff": "Order by 19:00",
        "tracked": True,
        "signature": True,
    }


def format_price_uk(cents):
    """A price as shown to customers shipping to United Kingdom."""
    return f"£{cents // 100}.{cents % 100:02d}"


def label_lines_uk(name, street, city, postcode):
    """Address block for a United Kingdom label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "UNITED KINGDOM",
    ]


def tracking_url_uk(tracking_number):
    """Where a United Kingdom parcel can be tracked."""
    return f"https://track.royalmail.example/parcel/{tracking_number.strip().upper()}"


def customs_line_uk(contents, value_cents):
    """One line of the customs declaration for United Kingdom."""
    return f"{contents.strip()[:40]:<40} £{value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_uk():
    """Courier pickup windows at the warehouse for United Kingdom parcels."""
    return [
        "09:00-11:00",
        "11:00-13:00",
        "13:00-15:00",
        "15:00-17:00",
        "17:00-19:00",
    ]


def holidays_uk():
    """Days nothing is delivered in United Kingdom, as YYYY-MM-DD."""
    return (
        "2027-02-04",
        "2027-07-11",
        "2027-12-18",
        "2027-05-25",
        "2027-10-04",
        "2027-03-11",
    )


def restricted_items_uk():
    """Contents that need a manual check before they go to United Kingdom."""
    return (
        "aerosols",
        "nail polish",
        "alcohol",
        "tobacco",
        "seeds",
        "fresh food",
        "medicines",
        "knives",
        "magnets",
        "paint",
        "cash",
        "jewellery",
    )


def return_label_lines_uk(name, street, city, postcode):
    """Address block for a return label from United Kingdom, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "UNITED KINGDOM",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_uk():
    """The sorting depot that United Kingdom parcels leave from."""
    return {
        "name": "United Kingdom hub",
        "code": "UK-02",
        "dock": 2,
        "manager": "J. Smith",
        "phone": "+31 20 555 1037",
    }


def carrier_uk_standard():
    """Who carries standard parcels to United Kingdom."""
    return "Royal Mail Tracked 48"


def delivery_days_uk_standard():
    """Working days from dispatch to delivery for standard to United Kingdom: (soonest, latest)."""
    return (2, 4)


def cutoff_uk_standard():
    """Latest order time, local, for standard to United Kingdom to leave the same day."""
    return "16:00"


def service_summary_uk_standard():
    """What the checkout page says about standard to United Kingdom."""
    return {
        "title": "Standard to United Kingdom",
        "carrier": "Royal Mail Tracked 48",
        "days": "2-4 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_uk_express():
    """Who carries express parcels to United Kingdom."""
    return "Royal Mail Tracked 24"


def delivery_days_uk_express():
    """Working days from dispatch to delivery for express to United Kingdom: (soonest, latest)."""
    return (1, 2)


def cutoff_uk_express():
    """Latest order time, local, for express to United Kingdom to leave the same day."""
    return "17:30"


def service_summary_uk_express():
    """What the checkout page says about express to United Kingdom."""
    return {
        "title": "Express to United Kingdom",
        "carrier": "Royal Mail Tracked 24",
        "days": "1-2 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


def carrier_uk_overnight():
    """Who carries overnight parcels to United Kingdom."""
    return "Royal Mail Special"


def delivery_days_uk_overnight():
    """Working days from dispatch to delivery for overnight to United Kingdom: (soonest, latest)."""
    return (1, 1)


def cutoff_uk_overnight():
    """Latest order time, local, for overnight to United Kingdom to leave the same day."""
    return "19:00"


def service_summary_uk_overnight():
    """What the checkout page says about overnight to United Kingdom."""
    return {
        "title": "Overnight to United Kingdom",
        "carrier": "Royal Mail Special",
        "days": "1-1 working days",
        "cutoff": "Order by 19:00",
        "tracked": True,
        "signature": True,
    }


def format_price_eu_west(cents):
    """A price as shown to customers shipping to EU West."""
    return f"€{cents // 100}.{cents % 100:02d}"


def label_lines_eu_west(name, street, city, postcode):
    """Address block for a EU West label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "EUROPEAN UNION",
    ]


def tracking_url_eu_west(tracking_number):
    """Where a EU West parcel can be tracked."""
    return f"https://track.dhl.example/parcel/{tracking_number.strip().upper()}"


def customs_line_eu_west(contents, value_cents):
    """One line of the customs declaration for EU West."""
    return f"{contents.strip()[:40]:<40} €{value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_eu_west():
    """Courier pickup windows at the warehouse for EU West parcels."""
    return [
        "10:00-12:00",
        "12:00-14:00",
        "14:00-16:00",
        "16:00-18:00",
    ]


def holidays_eu_west():
    """Days nothing is delivered in EU West, as YYYY-MM-DD."""
    return (
        "2027-03-07",
        "2027-08-14",
        "2027-01-21",
        "2027-06-28",
        "2027-11-07",
        "2027-04-14",
    )


def restricted_items_eu_west():
    """Contents that need a manual check before they go to EU West."""
    return (
        "alcohol",
        "tobacco",
        "seeds",
        "fresh food",
        "medicines",
        "knives",
        "magnets",
        "paint",
        "cash",
        "jewellery",
        "artwork",
        "live plants",
    )


def return_label_lines_eu_west(name, street, city, postcode):
    """Address block for a return label from EU West, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "EUROPEAN UNION",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_eu_west():
    """The sorting depot that EU West parcels leave from."""
    return {
        "name": "EU West hub",
        "code": "EU_-03",
        "dock": 3,
        "manager": "M. Dubois",
        "phone": "+31 20 555 1074",
    }


def carrier_eu_west_standard():
    """Who carries standard parcels to EU West."""
    return "DHL Parcel Connect"


def delivery_days_eu_west_standard():
    """Working days from dispatch to delivery for standard to EU West: (soonest, latest)."""
    return (2, 4)


def cutoff_eu_west_standard():
    """Latest order time, local, for standard to EU West to leave the same day."""
    return "16:00"


def service_summary_eu_west_standard():
    """What the checkout page says about standard to EU West."""
    return {
        "title": "Standard to EU West",
        "carrier": "DHL Parcel Connect",
        "days": "2-4 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_eu_west_express():
    """Who carries express parcels to EU West."""
    return "DHL Express Worldwide"


def delivery_days_eu_west_express():
    """Working days from dispatch to delivery for express to EU West: (soonest, latest)."""
    return (1, 2)


def cutoff_eu_west_express():
    """Latest order time, local, for express to EU West to leave the same day."""
    return "17:30"


def service_summary_eu_west_express():
    """What the checkout page says about express to EU West."""
    return {
        "title": "Express to EU West",
        "carrier": "DHL Express Worldwide",
        "days": "1-2 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


def format_price_eu_east(cents):
    """A price as shown to customers shipping to EU East."""
    return f"€{cents // 100}.{cents % 100:02d}"


def label_lines_eu_east(name, street, city, postcode):
    """Address block for a EU East label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "EUROPEAN UNION",
    ]


def tracking_url_eu_east(tracking_number):
    """Where a EU East parcel can be tracked."""
    return f"https://track.dpd.example/parcel/{tracking_number.strip().upper()}"


def customs_line_eu_east(contents, value_cents):
    """One line of the customs declaration for EU East."""
    return f"{contents.strip()[:40]:<40} €{value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_eu_east():
    """Courier pickup windows at the warehouse for EU East parcels."""
    return [
        "08:00-10:00",
        "10:00-12:00",
        "12:00-14:00",
        "14:00-16:00",
        "16:00-18:00",
    ]


def holidays_eu_east():
    """Days nothing is delivered in EU East, as YYYY-MM-DD."""
    return (
        "2027-04-10",
        "2027-09-17",
        "2027-02-24",
        "2027-07-03",
        "2027-12-10",
        "2027-05-17",
    )


def restricted_items_eu_east():
    """Contents that need a manual check before they go to EU East."""
    return (
        "seeds",
        "fresh food",
        "medicines",
        "knives",
        "magnets",
        "paint",
        "cash",
        "jewellery",
        "artwork",
        "live plants",
        "ammunition",
        "fireworks",
    )


def return_label_lines_eu_east(name, street, city, postcode):
    """Address block for a return label from EU East, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "EUROPEAN UNION",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_eu_east():
    """The sorting depot that EU East parcels leave from."""
    return {
        "name": "EU East hub",
        "code": "EU_-04",
        "dock": 4,
        "manager": "K. Nowak",
        "phone": "+31 20 555 1111",
    }


def carrier_eu_east_standard():
    """Who carries standard parcels to EU East."""
    return "DPD Classic"


def delivery_days_eu_east_standard():
    """Working days from dispatch to delivery for standard to EU East: (soonest, latest)."""
    return (3, 5)


def cutoff_eu_east_standard():
    """Latest order time, local, for standard to EU East to leave the same day."""
    return "16:00"


def service_summary_eu_east_standard():
    """What the checkout page says about standard to EU East."""
    return {
        "title": "Standard to EU East",
        "carrier": "DPD Classic",
        "days": "3-5 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_eu_east_express():
    """Who carries express parcels to EU East."""
    return "DPD Express"


def delivery_days_eu_east_express():
    """Working days from dispatch to delivery for express to EU East: (soonest, latest)."""
    return (1, 3)


def cutoff_eu_east_express():
    """Latest order time, local, for express to EU East to leave the same day."""
    return "17:30"


def service_summary_eu_east_express():
    """What the checkout page says about express to EU East."""
    return {
        "title": "Express to EU East",
        "carrier": "DPD Express",
        "days": "1-3 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


def format_price_nordics(cents):
    """A price as shown to customers shipping to Nordics."""
    return f"€{cents // 100}.{cents % 100:02d}"


def label_lines_nordics(name, street, city, postcode):
    """Address block for a Nordics label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "NORDICS",
    ]


def tracking_url_nordics(tracking_number):
    """Where a Nordics parcel can be tracked."""
    return f"https://track.postnord.example/parcel/{tracking_number.strip().upper()}"


def customs_line_nordics(contents, value_cents):
    """One line of the customs declaration for Nordics."""
    return f"{contents.strip()[:40]:<40} €{value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_nordics():
    """Courier pickup windows at the warehouse for Nordics parcels."""
    return [
        "09:00-11:00",
        "11:00-13:00",
        "13:00-15:00",
        "15:00-17:00",
        "17:00-19:00",
    ]


def holidays_nordics():
    """Days nothing is delivered in Nordics, as YYYY-MM-DD."""
    return (
        "2027-05-13",
        "2027-10-20",
        "2027-03-27",
        "2027-08-06",
        "2027-01-13",
        "2027-06-20",
    )


def restricted_items_nordics():
    """Contents that need a manual check before they go to Nordics."""
    return (
        "medicines",
        "knives",
        "magnets",
        "paint",
        "cash",
        "jewellery",
        "artwork",
        "live plants",
        "ammunition",
        "fireworks",
        "gas canisters",
        "matches",
    )


def return_label_lines_nordics(name, street, city, postcode):
    """Address block for a return label from Nordics, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "NORDICS",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_nordics():
    """The sorting depot that Nordics parcels leave from."""
    return {
        "name": "Nordics hub",
        "code": "NOR-05",
        "dock": 1,
        "manager": "L. Lindqvist",
        "phone": "+31 20 555 1148",
    }


def carrier_nordics_standard():
    """Who carries standard parcels to Nordics."""
    return "PostNord Parcel"


def delivery_days_nordics_standard():
    """Working days from dispatch to delivery for standard to Nordics: (soonest, latest)."""
    return (3, 6)


def cutoff_nordics_standard():
    """Latest order time, local, for standard to Nordics to leave the same day."""
    return "16:00"


def service_summary_nordics_standard():
    """What the checkout page says about standard to Nordics."""
    return {
        "title": "Standard to Nordics",
        "carrier": "PostNord Parcel",
        "days": "3-6 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_nordics_express():
    """Who carries express parcels to Nordics."""
    return "PostNord Express"


def delivery_days_nordics_express():
    """Working days from dispatch to delivery for express to Nordics: (soonest, latest)."""
    return (2, 3)


def cutoff_nordics_express():
    """Latest order time, local, for express to Nordics to leave the same day."""
    return "17:30"


def service_summary_nordics_express():
    """What the checkout page says about express to Nordics."""
    return {
        "title": "Express to Nordics",
        "carrier": "PostNord Express",
        "days": "2-3 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


def format_price_us(cents):
    """A price as shown to customers shipping to United States."""
    return f"${cents // 100}.{cents % 100:02d}"


def label_lines_us(name, street, city, postcode):
    """Address block for a United States label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "UNITED STATES OF AMERICA",
    ]


def tracking_url_us(tracking_number):
    """Where a United States parcel can be tracked."""
    return f"https://track.usps.example/parcel/{tracking_number.strip().upper()}"


def customs_line_us(contents, value_cents):
    """One line of the customs declaration for United States."""
    return f"{contents.strip()[:40]:<40} ${value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_us():
    """Courier pickup windows at the warehouse for United States parcels."""
    return [
        "10:00-12:00",
        "12:00-14:00",
        "14:00-16:00",
        "16:00-18:00",
    ]


def holidays_us():
    """Days nothing is delivered in United States, as YYYY-MM-DD."""
    return (
        "2027-06-16",
        "2027-11-23",
        "2027-04-02",
        "2027-09-09",
        "2027-02-16",
        "2027-07-23",
    )


def restricted_items_us():
    """Contents that need a manual check before they go to United States."""
    return (
        "magnets",
        "paint",
        "cash",
        "jewellery",
        "artwork",
        "live plants",
        "ammunition",
        "fireworks",
        "gas canisters",
        "matches",
        "lithium batteries",
        "perfume",
    )


def return_label_lines_us(name, street, city, postcode):
    """Address block for a return label from United States, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "UNITED STATES OF AMERICA",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_us():
    """The sorting depot that United States parcels leave from."""
    return {
        "name": "United States hub",
        "code": "US-06",
        "dock": 2,
        "manager": "R. Johnson",
        "phone": "+31 20 555 1185",
    }


def carrier_us_standard():
    """Who carries standard parcels to United States."""
    return "USPS Priority Mail International"


def delivery_days_us_standard():
    """Working days from dispatch to delivery for standard to United States: (soonest, latest)."""
    return (6, 10)


def cutoff_us_standard():
    """Latest order time, local, for standard to United States to leave the same day."""
    return "16:00"


def service_summary_us_standard():
    """What the checkout page says about standard to United States."""
    return {
        "title": "Standard to United States",
        "carrier": "USPS Priority Mail International",
        "days": "6-10 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_us_express():
    """Who carries express parcels to United States."""
    return "FedEx International Priority"


def delivery_days_us_express():
    """Working days from dispatch to delivery for express to United States: (soonest, latest)."""
    return (2, 4)


def cutoff_us_express():
    """Latest order time, local, for express to United States to leave the same day."""
    return "17:30"


def service_summary_us_express():
    """What the checkout page says about express to United States."""
    return {
        "title": "Express to United States",
        "carrier": "FedEx International Priority",
        "days": "2-4 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


def format_price_canada(cents):
    """A price as shown to customers shipping to Canada."""
    return f"${cents // 100}.{cents % 100:02d}"


def label_lines_canada(name, street, city, postcode):
    """Address block for a Canada label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "CANADA",
    ]


def tracking_url_canada(tracking_number):
    """Where a Canada parcel can be tracked."""
    return f"https://track.canadapost.example/parcel/{tracking_number.strip().upper()}"


def customs_line_canada(contents, value_cents):
    """One line of the customs declaration for Canada."""
    return f"{contents.strip()[:40]:<40} ${value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_canada():
    """Courier pickup windows at the warehouse for Canada parcels."""
    return [
        "08:00-10:00",
        "10:00-12:00",
        "12:00-14:00",
        "14:00-16:00",
        "16:00-18:00",
    ]


def holidays_canada():
    """Days nothing is delivered in Canada, as YYYY-MM-DD."""
    return (
        "2027-07-19",
        "2027-12-26",
        "2027-05-05",
        "2027-10-12",
        "2027-03-19",
        "2027-08-26",
    )


def restricted_items_canada():
    """Contents that need a manual check before they go to Canada."""
    return (
        "cash",
        "jewellery",
        "artwork",
        "live plants",
        "ammunition",
        "fireworks",
        "gas canisters",
        "matches",
        "lithium batteries",
        "perfume",
        "aerosols",
        "nail polish",
    )


def return_label_lines_canada(name, street, city, postcode):
    """Address block for a return label from Canada, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "CANADA",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_canada():
    """The sorting depot that Canada parcels leave from."""
    return {
        "name": "Canada hub",
        "code": "CAN-07",
        "dock": 3,
        "manager": "C. Tremblay",
        "phone": "+31 20 555 1222",
    }


def carrier_canada_standard():
    """Who carries standard parcels to Canada."""
    return "Canada Post Tracked Packet"


def delivery_days_canada_standard():
    """Working days from dispatch to delivery for standard to Canada: (soonest, latest)."""
    return (6, 12)


def cutoff_canada_standard():
    """Latest order time, local, for standard to Canada to leave the same day."""
    return "16:00"


def service_summary_canada_standard():
    """What the checkout page says about standard to Canada."""
    return {
        "title": "Standard to Canada",
        "carrier": "Canada Post Tracked Packet",
        "days": "6-12 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_canada_express():
    """Who carries express parcels to Canada."""
    return "Purolator International"


def delivery_days_canada_express():
    """Working days from dispatch to delivery for express to Canada: (soonest, latest)."""
    return (3, 5)


def cutoff_canada_express():
    """Latest order time, local, for express to Canada to leave the same day."""
    return "17:30"


def service_summary_canada_express():
    """What the checkout page says about express to Canada."""
    return {
        "title": "Express to Canada",
        "carrier": "Purolator International",
        "days": "3-5 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


def format_price_apac(cents):
    """A price as shown to customers shipping to Asia Pacific."""
    return f"${cents // 100}.{cents % 100:02d}"


def label_lines_apac(name, street, city, postcode):
    """Address block for a Asia Pacific label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "ASIA PACIFIC",
    ]


def tracking_url_apac(tracking_number):
    """Where a Asia Pacific parcel can be tracked."""
    return f"https://track.sf.example/parcel/{tracking_number.strip().upper()}"


def customs_line_apac(contents, value_cents):
    """One line of the customs declaration for Asia Pacific."""
    return f"{contents.strip()[:40]:<40} ${value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_apac():
    """Courier pickup windows at the warehouse for Asia Pacific parcels."""
    return [
        "09:00-11:00",
        "11:00-13:00",
        "13:00-15:00",
        "15:00-17:00",
        "17:00-19:00",
    ]


def holidays_apac():
    """Days nothing is delivered in Asia Pacific, as YYYY-MM-DD."""
    return (
        "2027-08-22",
        "2027-01-01",
        "2027-06-08",
        "2027-11-15",
        "2027-04-22",
        "2027-09-01",
    )


def restricted_items_apac():
    """Contents that need a manual check before they go to Asia Pacific."""
    return (
        "artwork",
        "live plants",
        "ammunition",
        "fireworks",
        "gas canisters",
        "matches",
        "lithium batteries",
        "perfume",
        "aerosols",
        "nail polish",
        "alcohol",
        "tobacco",
    )


def return_label_lines_apac(name, street, city, postcode):
    """Address block for a return label from Asia Pacific, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "ASIA PACIFIC",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_apac():
    """The sorting depot that Asia Pacific parcels leave from."""
    return {
        "name": "Asia Pacific hub",
        "code": "APA-08",
        "dock": 4,
        "manager": "H. Tanaka",
        "phone": "+31 20 555 1259",
    }


def carrier_apac_standard():
    """Who carries standard parcels to Asia Pacific."""
    return "SF International Standard"


def delivery_days_apac_standard():
    """Working days from dispatch to delivery for standard to Asia Pacific: (soonest, latest)."""
    return (8, 14)


def cutoff_apac_standard():
    """Latest order time, local, for standard to Asia Pacific to leave the same day."""
    return "16:00"


def service_summary_apac_standard():
    """What the checkout page says about standard to Asia Pacific."""
    return {
        "title": "Standard to Asia Pacific",
        "carrier": "SF International Standard",
        "days": "8-14 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_apac_express():
    """Who carries express parcels to Asia Pacific."""
    return "SF International Express"


def delivery_days_apac_express():
    """Working days from dispatch to delivery for express to Asia Pacific: (soonest, latest)."""
    return (3, 6)


def cutoff_apac_express():
    """Latest order time, local, for express to Asia Pacific to leave the same day."""
    return "17:30"


def service_summary_apac_express():
    """What the checkout page says about express to Asia Pacific."""
    return {
        "title": "Express to Asia Pacific",
        "carrier": "SF International Express",
        "days": "3-6 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


def format_price_latam(cents):
    """A price as shown to customers shipping to Latin America."""
    return f"${cents // 100}.{cents % 100:02d}"


def label_lines_latam(name, street, city, postcode):
    """Address block for a Latin America label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "LATIN AMERICA",
    ]


def tracking_url_latam(tracking_number):
    """Where a Latin America parcel can be tracked."""
    return f"https://track.correos.example/parcel/{tracking_number.strip().upper()}"


def customs_line_latam(contents, value_cents):
    """One line of the customs declaration for Latin America."""
    return f"{contents.strip()[:40]:<40} ${value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_latam():
    """Courier pickup windows at the warehouse for Latin America parcels."""
    return [
        "10:00-12:00",
        "12:00-14:00",
        "14:00-16:00",
        "16:00-18:00",
    ]


def holidays_latam():
    """Days nothing is delivered in Latin America, as YYYY-MM-DD."""
    return (
        "2027-09-25",
        "2027-02-04",
        "2027-07-11",
        "2027-12-18",
        "2027-05-25",
        "2027-10-04",
    )


def restricted_items_latam():
    """Contents that need a manual check before they go to Latin America."""
    return (
        "ammunition",
        "fireworks",
        "gas canisters",
        "matches",
        "lithium batteries",
        "perfume",
        "aerosols",
        "nail polish",
        "alcohol",
        "tobacco",
        "seeds",
        "fresh food",
    )


def return_label_lines_latam(name, street, city, postcode):
    """Address block for a return label from Latin America, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "LATIN AMERICA",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_latam():
    """The sorting depot that Latin America parcels leave from."""
    return {
        "name": "Latin America hub",
        "code": "LAT-09",
        "dock": 1,
        "manager": "P. Silva",
        "phone": "+31 20 555 1296",
    }


def carrier_latam_standard():
    """Who carries standard parcels to Latin America."""
    return "Correos Internacional"


def delivery_days_latam_standard():
    """Working days from dispatch to delivery for standard to Latin America: (soonest, latest)."""
    return (10, 20)


def cutoff_latam_standard():
    """Latest order time, local, for standard to Latin America to leave the same day."""
    return "16:00"


def service_summary_latam_standard():
    """What the checkout page says about standard to Latin America."""
    return {
        "title": "Standard to Latin America",
        "carrier": "Correos Internacional",
        "days": "10-20 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_latam_express():
    """Who carries express parcels to Latin America."""
    return "UPS Worldwide Saver"


def delivery_days_latam_express():
    """Working days from dispatch to delivery for express to Latin America: (soonest, latest)."""
    return (4, 7)


def cutoff_latam_express():
    """Latest order time, local, for express to Latin America to leave the same day."""
    return "17:30"


def service_summary_latam_express():
    """What the checkout page says about express to Latin America."""
    return {
        "title": "Express to Latin America",
        "carrier": "UPS Worldwide Saver",
        "days": "4-7 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


def format_price_world(cents):
    """A price as shown to customers shipping to Rest of world."""
    return f"${cents // 100}.{cents % 100:02d}"


def label_lines_world(name, street, city, postcode):
    """Address block for a Rest of world label, top to bottom."""
    return [
        name.strip(),
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "INTERNATIONAL",
    ]


def tracking_url_world(tracking_number):
    """Where a Rest of world parcel can be tracked."""
    return f"https://track.ups.example/parcel/{tracking_number.strip().upper()}"


def customs_line_world(contents, value_cents):
    """One line of the customs declaration for Rest of world."""
    return f"{contents.strip()[:40]:<40} ${value_cents // 100:>8}.{value_cents % 100:02d}"


def pickup_slots_world():
    """Courier pickup windows at the warehouse for Rest of world parcels."""
    return [
        "08:00-10:00",
        "10:00-12:00",
        "12:00-14:00",
        "14:00-16:00",
        "16:00-18:00",
    ]


def holidays_world():
    """Days nothing is delivered in Rest of world, as YYYY-MM-DD."""
    return (
        "2027-10-28",
        "2027-03-07",
        "2027-08-14",
        "2027-01-21",
        "2027-06-28",
        "2027-11-07",
    )


def restricted_items_world():
    """Contents that need a manual check before they go to Rest of world."""
    return (
        "gas canisters",
        "matches",
        "lithium batteries",
        "perfume",
        "aerosols",
        "nail polish",
        "alcohol",
        "tobacco",
        "seeds",
        "fresh food",
        "medicines",
        "knives",
    )


def return_label_lines_world(name, street, city, postcode):
    """Address block for a return label from Rest of world, sender first."""
    return [
        f"FROM: {name.strip()}",
        street.strip(),
        f"{postcode.strip().upper()} {city.strip().upper()}",
        "INTERNATIONAL",
        "TO: Returns desk",
        "Warehouse 4, Dock 2",
        "1043 AB AMSTERDAM",
        "NETHERLANDS",
    ]


def depot_world():
    """The sorting depot that Rest of world parcels leave from."""
    return {
        "name": "Rest of world hub",
        "code": "WOR-10",
        "dock": 2,
        "manager": "S. Okafor",
        "phone": "+31 20 555 1333",
    }


def carrier_world_standard():
    """Who carries standard parcels to Rest of world."""
    return "UPS Standard International"


def delivery_days_world_standard():
    """Working days from dispatch to delivery for standard to Rest of world: (soonest, latest)."""
    return (10, 25)


def cutoff_world_standard():
    """Latest order time, local, for standard to Rest of world to leave the same day."""
    return "16:00"


def service_summary_world_standard():
    """What the checkout page says about standard to Rest of world."""
    return {
        "title": "Standard to Rest of world",
        "carrier": "UPS Standard International",
        "days": "10-25 working days",
        "cutoff": "Order by 16:00",
        "tracked": True,
        "signature": False,
    }


def carrier_world_express():
    """Who carries express parcels to Rest of world."""
    return "UPS Worldwide Express"


def delivery_days_world_express():
    """Working days from dispatch to delivery for express to Rest of world: (soonest, latest)."""
    return (4, 8)


def cutoff_world_express():
    """Latest order time, local, for express to Rest of world to leave the same day."""
    return "17:30"


def service_summary_world_express():
    """What the checkout page says about express to Rest of world."""
    return {
        "title": "Express to Rest of world",
        "carrier": "UPS Worldwide Express",
        "days": "4-8 working days",
        "cutoff": "Order by 17:30",
        "tracked": True,
        "signature": True,
    }


DETAILS = {
    ("domestic", "standard"): (
        carrier_domestic_standard,
        delivery_days_domestic_standard,
        cutoff_domestic_standard,
    ),
    ("domestic", "express"): (
        carrier_domestic_express,
        delivery_days_domestic_express,
        cutoff_domestic_express,
    ),
    ("domestic", "overnight"): (
        carrier_domestic_overnight,
        delivery_days_domestic_overnight,
        cutoff_domestic_overnight,
    ),
    ("uk", "standard"): (carrier_uk_standard, delivery_days_uk_standard, cutoff_uk_standard),
    ("uk", "express"): (carrier_uk_express, delivery_days_uk_express, cutoff_uk_express),
    ("uk", "overnight"): (carrier_uk_overnight, delivery_days_uk_overnight, cutoff_uk_overnight),
    ("eu_west", "standard"): (
        carrier_eu_west_standard,
        delivery_days_eu_west_standard,
        cutoff_eu_west_standard,
    ),
    ("eu_west", "express"): (
        carrier_eu_west_express,
        delivery_days_eu_west_express,
        cutoff_eu_west_express,
    ),
    ("eu_east", "standard"): (
        carrier_eu_east_standard,
        delivery_days_eu_east_standard,
        cutoff_eu_east_standard,
    ),
    ("eu_east", "express"): (
        carrier_eu_east_express,
        delivery_days_eu_east_express,
        cutoff_eu_east_express,
    ),
    ("nordics", "standard"): (
        carrier_nordics_standard,
        delivery_days_nordics_standard,
        cutoff_nordics_standard,
    ),
    ("nordics", "express"): (
        carrier_nordics_express,
        delivery_days_nordics_express,
        cutoff_nordics_express,
    ),
    ("us", "standard"): (carrier_us_standard, delivery_days_us_standard, cutoff_us_standard),
    ("us", "express"): (carrier_us_express, delivery_days_us_express, cutoff_us_express),
    ("canada", "standard"): (
        carrier_canada_standard,
        delivery_days_canada_standard,
        cutoff_canada_standard,
    ),
    ("canada", "express"): (
        carrier_canada_express,
        delivery_days_canada_express,
        cutoff_canada_express,
    ),
    ("apac", "standard"): (
        carrier_apac_standard,
        delivery_days_apac_standard,
        cutoff_apac_standard,
    ),
    ("apac", "express"): (carrier_apac_express, delivery_days_apac_express, cutoff_apac_express),
    ("latam", "standard"): (
        carrier_latam_standard,
        delivery_days_latam_standard,
        cutoff_latam_standard,
    ),
    ("latam", "express"): (
        carrier_latam_express,
        delivery_days_latam_express,
        cutoff_latam_express,
    ),
    ("world", "standard"): (
        carrier_world_standard,
        delivery_days_world_standard,
        cutoff_world_standard,
    ),
    ("world", "express"): (
        carrier_world_express,
        delivery_days_world_express,
        cutoff_world_express,
    ),
}
RECENT_QUOTES = collections.deque(maxlen=100)


def record_quote(zone, service, weight_g, postcode):
    """Keep what the checkout page shows next to a price, for the support team."""
    carrier, days, cutoff = DETAILS.get((zone, service), (None, None, None))
    RECENT_QUOTES.append(
        {
            "zone": zone,
            "service": service,
            "weight_g": weight_g,
            "postcode": postcode,
            "carrier": carrier and carrier(),
            "days": days and days(),
            "cutoff": cutoff and cutoff(),
        }
    )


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
