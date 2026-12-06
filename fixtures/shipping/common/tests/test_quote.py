import unittest

from shipping import quote


class BasePrice(unittest.TestCase):
    def test_up_to_one_kilo(self):
        self.assertEqual(quote("domestic", "standard", 1000), 500)
        self.assertEqual(quote("eu", "standard", 1), 1500)
        self.assertEqual(quote("world", "standard", 999), 2500)

    def test_express_adds_fuel(self):
        self.assertEqual(quote("domestic", "express", 1000), 1260)
        self.assertEqual(quote("eu", "express", 1000), 3150)
        self.assertEqual(quote("world", "express", 1000), 5775)


class Weight(unittest.TestCase):
    def test_every_started_half_kilo_counts(self):
        self.assertEqual(quote("domestic", "standard", 1001), 600)
        self.assertEqual(quote("domestic", "standard", 1500), 600)
        self.assertEqual(quote("domestic", "standard", 1501), 700)
        self.assertEqual(quote("eu", "standard", 2000), 2000)
        self.assertEqual(quote("world", "standard", 3000), 4100)

    def test_express_doubles_the_step(self):
        self.assertEqual(quote("eu", "express", 2000), 4200)

    def test_limits(self):
        self.assertEqual(quote("domestic", "standard", 30000), 6300)
        with self.assertRaises(ValueError):
            quote("domestic", "standard", 30001)
        with self.assertRaises(ValueError):
            quote("eu", "standard", 20001)
        with self.assertRaises(ValueError):
            quote("world", "express", 0)


class Oversize(unittest.TestCase):
    def test_surcharge(self):
        self.assertEqual(quote("domestic", "standard", 1000, oversize=True), 2000)
        self.assertEqual(quote("eu", "express", 1000, oversize=True), 6300)

    def test_no_oversize_express_to_world(self):
        with self.assertRaises(ValueError):
            quote("world", "express", 1000, oversize=True)


class Members(unittest.TestCase):
    def test_free_domestic_standard_over_threshold(self):
        self.assertEqual(quote("domestic", "standard", 5000, member=True, subtotal_cents=5000), 0)
        self.assertEqual(quote("domestic", "standard", 1000, member=True, subtotal_cents=4999), 450)

    def test_ten_percent_off_otherwise(self):
        self.assertEqual(quote("domestic", "express", 1000, member=True, subtotal_cents=9999), 1134)
        self.assertEqual(quote("eu", "standard", 1000, member=True, subtotal_cents=9999), 1350)


class Unknown(unittest.TestCase):
    def test_refused(self):
        for dest, service in [("mars", "standard"), ("eu", "overnight"), ("world", "")]:
            with self.subTest(dest=dest, service=service), self.assertRaises(ValueError):
                quote(dest, service, 1000)


if __name__ == "__main__":
    unittest.main()
