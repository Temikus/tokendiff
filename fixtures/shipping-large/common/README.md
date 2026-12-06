# shipping

Prices parcels for the checkout. `shipping.quote()` takes a destination zone, a service level, a
weight in grams and the parcel's details (dimensions, postcode, dangerous goods, Saturday
delivery, declared value and insurance, member tier and order subtotal). It returns the price in
cents, VAT included where it applies, or raises `ValueError` if the parcel can't be shipped that
way.

Zones: `domestic`, `uk`, `eu_west`, `eu_east`, `nordics`, `us`, `canada`, `apac`, `latam`,
`world`. Services: `standard` and `express` everywhere, `overnight` to `domestic` and `uk`.

Run the tests with `python3 -m unittest`. No dependencies outside the standard library.
