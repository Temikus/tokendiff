---
# A change that is one table edit in `flat` and an edit in every zone/service block in `tangled`.
# Hidden check: the agent's own tests, then 119 prices (116 with weight over 1000 g, 72 of them
# different from today's; 3 that must not change) and refusals that must stay refusals.
verify: |
  python3 -m unittest -q && python3 - <<'EOF'
  from shipping import quote

  cases = [
      (("domestic", "standard", 1001), {}, 660),
      (("domestic", "standard", 1250), {}, 660),
      (("domestic", "standard", 1251), {}, 720),
      (("domestic", "standard", 1500), {}, 720),
      (("domestic", "standard", 2600), {}, 1025),
      (("domestic", "express", 1001), {}, 1645),
      (("domestic", "express", 1250), {}, 1645),
      (("domestic", "express", 1251), {}, 1775),
      (("domestic", "express", 1500), {}, 1775),
      (("domestic", "express", 2600), {}, 2410),
      (("domestic", "overnight", 1001), {}, 2805),
      (("domestic", "overnight", 1250), {}, 2805),
      (("domestic", "overnight", 1251), {}, 3000),
      (("domestic", "overnight", 1500), {}, 3000),
      (("domestic", "overnight", 2600), {}, 3980),
      (("uk", "standard", 1001), {}, 1350),
      (("uk", "standard", 1250), {}, 1350),
      (("uk", "standard", 1251), {}, 1450),
      (("uk", "standard", 1500), {}, 1450),
      (("uk", "standard", 2600), {}, 1950),
      (("uk", "express", 1001), {}, 2785),
      (("uk", "express", 1250), {}, 2785),
      (("uk", "express", 1251), {}, 2995),
      (("uk", "express", 1500), {}, 2995),
      (("uk", "express", 2600), {}, 4045),
      (("uk", "overnight", 1001), {}, 4540),
      (("uk", "overnight", 1250), {}, 4540),
      (("uk", "overnight", 1251), {}, 4860),
      (("uk", "overnight", 1500), {}, 4860),
      (("uk", "overnight", 2600), {}, 6480),
      (("eu_west", "standard", 1001), {}, 1770),
      (("eu_west", "standard", 1250), {}, 1770),
      (("eu_west", "standard", 1251), {}, 1910),
      (("eu_west", "standard", 1500), {}, 1910),
      (("eu_west", "standard", 2600), {}, 2595),
      (("eu_west", "express", 1001), {}, 3780),
      (("eu_west", "express", 1250), {}, 3780),
      (("eu_west", "express", 1251), {}, 4070),
      (("eu_west", "express", 1500), {}, 4070),
      (("eu_west", "express", 2600), {}, 5495),
      (("eu_east", "standard", 1001), {}, 1910),
      (("eu_east", "standard", 1250), {}, 1910),
      (("eu_east", "standard", 1251), {}, 2060),
      (("eu_east", "standard", 1500), {}, 2060),
      (("eu_east", "standard", 2600), {}, 2815),
      (("eu_east", "express", 1001), {}, 4070),
      (("eu_east", "express", 1250), {}, 4070),
      (("eu_east", "express", 1251), {}, 4385),
      (("eu_east", "express", 1500), {}, 4385),
      (("eu_east", "express", 2600), {}, 5975),
      (("nordics", "standard", 1001), {}, 2045),
      (("nordics", "standard", 1250), {}, 2045),
      (("nordics", "standard", 1251), {}, 2210),
      (("nordics", "standard", 1500), {}, 2210),
      (("nordics", "standard", 2600), {}, 3045),
      (("nordics", "express", 1001), {}, 4355),
      (("nordics", "express", 1250), {}, 4355),
      (("nordics", "express", 1251), {}, 4705),
      (("nordics", "express", 1500), {}, 4705),
      (("nordics", "express", 2600), {}, 6450),
      (("us", "standard", 1001), {}, 2640),
      (("us", "standard", 1250), {}, 2640),
      (("us", "standard", 1251), {}, 2835),
      (("us", "standard", 1500), {}, 2835),
      (("us", "standard", 2600), {}, 3790),
      (("us", "express", 1001), {}, 5540),
      (("us", "express", 1250), {}, 5540),
      (("us", "express", 1251), {}, 5940),
      (("us", "express", 1500), {}, 5940),
      (("us", "express", 2600), {}, 7945),
      (("canada", "standard", 1001), {}, 2805),
      (("canada", "standard", 1250), {}, 2805),
      (("canada", "standard", 1251), {}, 3010),
      (("canada", "standard", 1500), {}, 3010),
      (("canada", "standard", 2600), {}, 4030),
      (("canada", "express", 1001), {}, 5885),
      (("canada", "express", 1250), {}, 5885),
      (("canada", "express", 1251), {}, 6315),
      (("canada", "express", 1500), {}, 6315),
      (("canada", "express", 2600), {}, 8455),
      (("apac", "standard", 1001), {}, 3305),
      (("apac", "standard", 1250), {}, 3305),
      (("apac", "standard", 1251), {}, 3540),
      (("apac", "standard", 1500), {}, 3540),
      (("apac", "standard", 2600), {}, 4710),
      (("apac", "express", 1001), {}, 6925),
      (("apac", "express", 1250), {}, 6925),
      (("apac", "express", 1251), {}, 7415),
      (("apac", "express", 1500), {}, 7415),
      (("apac", "express", 2600), {}, 9865),
      (("latam", "standard", 1001), {}, 3475),
      (("latam", "standard", 1250), {}, 3475),
      (("latam", "standard", 1251), {}, 3720),
      (("latam", "standard", 1500), {}, 3720),
      (("latam", "standard", 2600), {}, 4960),
      (("latam", "express", 1001), {}, 7275),
      (("latam", "express", 1250), {}, 7275),
      (("latam", "express", 1251), {}, 7795),
      (("latam", "express", 1500), {}, 7795),
      (("latam", "express", 2600), {}, 10385),
      (("world", "standard", 1001), {}, 3800),
      (("world", "standard", 1250), {}, 3800),
      (("world", "standard", 1251), {}, 4060),
      (("world", "standard", 1500), {}, 4060),
      (("world", "standard", 2600), {}, 5360),
      (("world", "express", 1001), {}, 8070),
      (("world", "express", 1250), {}, 8070),
      (("world", "express", 1251), {}, 8615),
      (("world", "express", 1500), {}, 8615),
      (("world", "express", 2600), {}, 11340),
      (("eu_west", "express", 1000), {"dims_cm": (30, 30, 30)}, 8640),
      (("nordics", "standard", 7777), {"tier": "silver", "subtotal_cents": 100}, 5900),
      (("latam", "standard", 14999), {"value_cents": 20000, "insure": True}, 17735),
      (("domestic", "overnight", 4321), {"saturday": True}, 6920),
      (("us", "express", 3001), {"tier": "gold", "subtotal_cents": 100}, 7000),
      (("canada", "standard", 1750), {"postcode": "X1A", "dangerous": True}, 6785),
      (("uk", "standard", 1000), {}, 1250),  # unchanged
      (("domestic", "standard", 9000), {"tier": "silver", "subtotal_cents": 5000}, 0),  # unchanged
      (("apac", "express", 500), {"value_cents": 30000, "insure": True}, 7085),  # unchanged
  ]
  bad = [(args, kw, quote(*args, **kw), want) for args, kw, want in cases if quote(*args, **kw) != want]
  for args, kw, got, want in bad[:10]:
      print("wrong:", args, kw, "got", got, "want", want)
  for args in [("latam", "standard", 15001), ("uk", "overnight", 1000), ("world", "express", 0)]:
      try:
          quote(*args, dims_cm=(120, 10, 10) if args[1] == "overnight" else None)
      except ValueError:
          continue
      bad.append((args, "not refused"))
  print(f"{len(cases) - len(bad)}/{len(cases)} prices right")
  assert not bad
  EOF
timeout: 1800
---
Change how `shipping.quote()` charges for weight. Weight above the included 1000 g is now charged per started 250 g instead of per started 500 g, and each 250 g step costs half of what a 500 g step costs today for the same zone and service, rounded up to a whole cent.

Nothing else changes: every other rule, and every price for parcels up to 1000 g, must stay exactly as it is. Update `tests/test_quote.py` where today's expectations change, and cover the new rule.
