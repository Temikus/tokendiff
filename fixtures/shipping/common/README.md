# shipping

Prices parcels for the checkout. `shipping.quote()` takes a destination zone, a service level and
a weight in grams, and returns the price in cents, or raises `ValueError` if the parcel can't be
shipped that way.

Run the tests with `python3 -m unittest`. No dependencies outside the standard library.
