# market-data

Public market data used on [cappointe.com](https://cappointe.com).

- `data/treasury.json` — U.S. Treasury Daily Par Yield Curve (1M–30Y), with 1-day, 1-week, 1-month and 1-year changes in basis points. Source: U.S. Department of the Treasury.
- Updated automatically each weekday evening by `.github/workflows/update-treasury.yml`, which runs `scripts/update_treasury.py`. Nothing here needs manual upkeep.
