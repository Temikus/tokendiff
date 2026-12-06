import unittest

from shipping import quote


class Base(unittest.TestCase):
    def test_vat_and_rounding_at_home(self):
        self.assertEqual(quote("domestic", "standard", 1000), 600)
        self.assertEqual(quote("domestic", "overnight", 1000), 2610)

    def test_no_vat_outside_the_eu(self):
        self.assertEqual(quote("uk", "standard", 1000), 1250)

    def test_fuel(self):
        self.assertEqual(quote("us", "express", 1000), 5140)


class Weight(unittest.TestCase):
    def test_every_started_half_kilo_counts(self):
        self.assertEqual(quote("eu_west", "standard", 2600), 2725)

    def test_volumetric(self):
        self.assertEqual(quote("uk", "standard", 1000, dims_cm=(50, 40, 30)), 5650)

    def test_no_volumetric_for_domestic_standard(self):
        self.assertEqual(quote("domestic", "standard", 1000, dims_cm=(50, 40, 30)), 600)

    def test_limits(self):
        with self.assertRaises(ValueError):
            quote("latam", "standard", 15001)
        with self.assertRaises(ValueError):
            quote("eu_east", "express", 0)
        with self.assertRaises(ValueError):
            quote("latam", "standard", 1000, dims_cm=(130, 10, 10))
        for dims in [(0, 10, 10), (10, 10)]:
            with self.subTest(dims=dims), self.assertRaises(ValueError):
                quote("uk", "standard", 1000, dims_cm=dims)


class Oversize(unittest.TestCase):
    def test_surcharge(self):
        self.assertEqual(quote("domestic", "standard", 1000, dims_cm=(120, 10, 10)), 2415)

    def test_refused(self):
        for zone, service in [("uk", "overnight"), ("apac", "express")]:
            with self.subTest(zone=zone), self.assertRaises(ValueError):
                quote(zone, service, 1000, dims_cm=(120, 10, 10))


class Remote(unittest.TestCase):
    def test_surcharge(self):
        self.assertEqual(quote("uk", "standard", 1000, postcode="hs1 2ab"), 1900)
        self.assertEqual(quote("domestic", "standard", 1000, postcode="9712 AB"), 1025)

    def test_no_overnight(self):
        with self.assertRaises(ValueError):
            quote("uk", "overnight", 1000, postcode="ZE1 0AA")


class Dangerous(unittest.TestCase):
    def test_surcharge(self):
        self.assertEqual(quote("domestic", "express", 1000, dangerous=True), 3045)
        self.assertEqual(quote("us", "standard", 1000, dangerous=True), 5100)

    def test_refused(self):
        for zone, service in [("uk", "express"), ("apac", "standard")]:
            with self.subTest(zone=zone), self.assertRaises(ValueError):
                quote(zone, service, 1000, dangerous=True)


class Saturday(unittest.TestCase):
    def test_surcharge(self):
        self.assertEqual(quote("uk", "express", 1000, saturday=True), 3415)

    def test_refused(self):
        with self.assertRaises(ValueError):
            quote("domestic", "standard", 1000, saturday=True)


class Members(unittest.TestCase):
    def test_free_over_threshold(self):
        self.assertEqual(quote("domestic", "standard", 1000, tier="silver", subtotal_cents=5000), 0)
        self.assertEqual(quote("domestic", "standard", 1000, tier="gold", subtotal_cents=2500), 0)

    def test_discount_otherwise(self):
        self.assertEqual(quote("domestic", "standard", 1000, tier="silver", subtotal_cents=4999), 540)
        self.assertEqual(quote("uk", "standard", 1000, tier="gold", subtotal_cents=4999), 1000)

    def test_free_shipping_still_pays_insurance_and_vat(self):
        price = quote(
            "domestic", "standard", 1000, tier="gold", subtotal_cents=2500, value_cents=20000, insure=True
        )
        self.assertEqual(price, 245)

    def test_unknown_tier(self):
        with self.assertRaises(ValueError):
            quote("uk", "standard", 1000, tier="platinum")


class Insurance(unittest.TestCase):
    def test_minimum_fee(self):
        self.assertEqual(quote("domestic", "standard", 1000, value_cents=5000, insure=True), 720)

    def test_express_includes_cover(self):
        self.assertEqual(quote("domestic", "express", 1000, value_cents=10000, insure=True), 1520)

    def test_with_customs(self):
        self.assertEqual(quote("us", "standard", 1000, value_cents=30000, insure=True), 3200)

    def test_refused(self):
        with self.assertRaises(ValueError):
            quote("uk", "standard", 1000, insure=True)
        with self.assertRaises(ValueError):
            quote("us", "standard", 1000, value_cents=200001, insure=True)


class Customs(unittest.TestCase):
    def test_from_threshold(self):
        self.assertEqual(quote("uk", "standard", 1000, value_cents=15000), 1600)
        self.assertEqual(quote("uk", "standard", 1000, value_cents=14999), 1250)


class Unknown(unittest.TestCase):
    def test_refused(self):
        for zone, service in [("mars", "standard"), ("eu_west", "overnight"), ("us", "economy")]:
            with self.subTest(zone=zone, service=service), self.assertRaises(ValueError):
                quote(zone, service, 1000)


if __name__ == "__main__":
    unittest.main()
