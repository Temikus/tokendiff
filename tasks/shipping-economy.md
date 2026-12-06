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
      (quote("domestic", "economy", 1000), 300),
      (quote("domestic", "economy", 1001), 400),
      (quote("domestic", "economy", 10000), 2100),
      (quote("eu", "economy", 2500), 1650),
      (quote("eu", "economy", 1000, member=True, subtotal_cents=2999), 810),
      (quote("domestic", "economy", 1501, member=True, subtotal_cents=2999), 450),
      (quote("domestic", "economy", 9000, member=True, subtotal_cents=3000), 0),
      (quote("eu", "economy", 2500, member=True, subtotal_cents=3000), 0),
      (refused("world", "economy", 1000), True),
      (refused("domestic", "economy", 10001), True),
      (refused("eu", "economy", 10001), True),
      (refused("domestic", "economy", 0), True),
      (refused("eu", "economy", 1000, oversize=True), True),
      (refused("domestic", "economy", 1000, oversize=True, member=True, subtotal_cents=3000), True),
      # Unchanged behaviour.
      (quote("domestic", "standard", 1000, member=True, subtotal_cents=3000), 450),
      (quote("domestic", "express", 1000), 1260),
      (quote("eu", "standard", 20000), 11000),
      (refused("world", "express", 1000, oversize=True), True),
  ]
  bad = [(i, got, want) for i, (got, want) in enumerate(cases) if got != want]
  assert not bad, f"case, got, want: {bad}"
  print("economy ok")
  EOF
timeout: 900
---
Add a third service level, `economy`, to `shipping.quote()`:

- It is offered to `domestic` and `eu` only. `economy` to `world` is refused with `ValueError`.
- The base price is 300 cents domestic and 900 cents eu, with the first 1000 g included.
- Extra weight is charged like `standard`: each started 500 g over 1000 g adds 100 cents domestic, 250 cents eu.
- The maximum weight is 10000 g to either zone.
- Oversize parcels are refused.
- There is no fuel surcharge.
- Members ship `economy` free when `subtotal_cents` is 3000 or more, to either zone. Below that, they get the usual 10% off.

A parcel that can't be shipped is refused with `ValueError` before any member discount, as it is today. Everything that works today must give exactly the same result. Cover `economy` in `tests/test_quote.py`.
