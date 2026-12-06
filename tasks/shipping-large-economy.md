---
# Stdlib only, so no setup. The inline check is hidden from the agent; it also re-checks a few
# existing prices so a rewrite that breaks them fails.
verify: |
  python3 -m unittest -q && python3 - <<'EOF'
  from shipping import quote

  def refused(*args, **kw):
      try:
          quote(*args, **kw)
      except ValueError:
          return True
      return False

  cases = [
      (quote("domestic", "economy", 1000), 425),
      (quote("domestic", "economy", 1001), 545),
      (quote("domestic", "economy", 10000), 2605),
      (quote("domestic", "economy", 1000, dims_cm=(50, 40, 30)), 425),
      (quote("uk", "economy", 1000, dims_cm=(50, 40, 30)), 5300),
      (quote("eu_west", "economy", 3000), 2240),
      (quote("nordics", "economy", 1000, postcode="9500"), 2300),
      (quote("uk", "economy", 1000, postcode="IV1 1AA"), 1550),
      (quote("uk", "economy", 1000, value_cents=15000), 1250),
      (quote("domestic", "economy", 1000, tier="silver", subtotal_cents=3000), 0),
      (quote("uk", "economy", 1000, tier="gold", subtotal_cents=3000, value_cents=15000), 350),
      (quote("eu_east", "economy", 1000, tier="silver", subtotal_cents=2999), 1145),
      (quote("domestic", "economy", 1000, tier="gold", subtotal_cents=2999), 340),
      (refused("us", "economy", 1000), True),
      (refused("world", "economy", 1000), True),
      (refused("domestic", "economy", 10001), True),
      (refused("uk", "economy", 10001), True),
      (refused("domestic", "economy", 1000, dims_cm=(120, 10, 10)), True),
      (refused("eu_west", "economy", 1000, dims_cm=(90, 60, 60)), True),
      (refused("eu_east", "economy", 1000, dims_cm=(151, 10, 10)), True),
      (refused("domestic", "economy", 1000, dangerous=True), True),
      (refused("uk", "economy", 1000, saturday=True), True),
      (refused("nordics", "economy", 1000, value_cents=5000, insure=True), True),
      (refused("domestic", "economy", 1000, dangerous=True, tier="gold", subtotal_cents=9999), True),
      # Unchanged behaviour.
      (quote("domestic", "standard", 1000), 600),
      (quote("domestic", "standard", 1000, dims_cm=(50, 40, 30)), 600),
      (quote("domestic", "standard", 1000, tier="silver", subtotal_cents=3000), 540),
      (quote("uk", "express", 1000, saturday=True), 3415),
      (quote("us", "standard", 1000, value_cents=30000, insure=True), 3200),
      (refused("uk", "overnight", 1000, postcode="ZE1 0AA"), True),
  ]
  bad = [(i, got, want) for i, (got, want) in enumerate(cases) if got != want]
  assert not bad, f"case, got, want: {bad}"
  print("economy ok")
  EOF
timeout: 1800
---
Add a fourth service level, `economy`, to `shipping.quote()`:

- It is offered to `domestic`, `uk`, `eu_west`, `eu_east` and `nordics` only. `economy` to any other zone is refused with `ValueError`.
- Base prices: 350 cents `domestic`, 900 `uk`, 950 `eu_west`, 1050 `eu_east`, 1150 `nordics`.
- Weight is charged exactly as for `standard` to the same zone, including when volumetric weight applies.
- The maximum weight is 10000 g to every zone. The usual maximum side length still applies.
- Oversize parcels, dangerous goods, Saturday delivery and insurance (`insure=True`) are refused.
- The remote-area surcharge applies as it does for `standard`.
- There is no fuel surcharge.
- Members of either tier ship `economy` free when `subtotal_cents` is 3000 or more. Below that, they get their usual tier discount.
- Customs, VAT and rounding work as they do today.

A parcel that can't be shipped is refused with `ValueError` before any member discount, as it is today. Everything that works today must give exactly the same result. Cover `economy` in `tests/test_quote.py`.
