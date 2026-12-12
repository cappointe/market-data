"""Fetch the U.S. Treasury Daily Par Yield Curve and write data/treasury.json.

Source: U.S. Department of the Treasury, Daily Treasury Par Yield Curve Rates
https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve
"""
import datetime as dt
import json
import pathlib
import sys
import urllib.request
import xml.etree.ElementTree as ET

BASE = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
        "pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month={ym}")
NS = {"m": "http://schemas.microsoft.com/ado/2007/08/dataservices/metadata",
      "d": "http://schemas.microsoft.com/ado/2007/08/dataservices"}
TENORS = [("1M", "BC_1MONTH", 1 / 12), ("3M", "BC_3MONTH", 0.25), ("6M", "BC_6MONTH", 0.5),
          ("1Y", "BC_1YEAR", 1), ("2Y", "BC_2YEAR", 2), ("3Y", "BC_3YEAR", 3),
          ("5Y", "BC_5YEAR", 5), ("7Y", "BC_7YEAR", 7), ("10Y", "BC_10YEAR", 10),
          ("20Y", "BC_20YEAR", 20), ("30Y", "BC_30YEAR", 30)]
OUT = pathlib.Path(__file__).resolve().parent.parent / "data" / "treasury.json"


def parse(xml_text):
    rows = {}
    root = ET.fromstring(xml_text)
    for props in root.iter("{%s}properties" % NS["m"]):
        date_el = props.find("d:NEW_DATE", NS)
        if date_el is None or not date_el.text:
            continue
        day = date_el.text[:10]
        vals = {}
        for label, key, _ in TENORS:
            el = props.find("d:" + key, NS)
            if el is not None and el.text and el.text.strip():
                vals[label] = float(el.text)
        if vals:
            rows[day] = vals
    return rows


def fetch_month(year, month):
    url = BASE.format(ym=f"{year}{month:02d}")
    req = urllib.request.Request(url, headers={"User-Agent": "cappointe-market-data/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return parse(r.read().decode("utf-8"))


def months_back(d, n):
    y, m = d.year, d.month - n
    while m <= 0:
        m += 12
        y -= 1
    return y, m


def on_or_before(rows, target):
    days = sorted(k for k in rows if k <= target)
    return days[-1] if days else None


def main():
    today = dt.date.today()
    rows = {}
    for n in (0, 1, 2, 12, 13):
        y, m = months_back(today, n)
        try:
            rows.update(fetch_month(y, m))
        except Exception as e:  # keep going if one month fails
            print(f"warn: {y}-{m:02d}: {e}", file=sys.stderr)
    if not rows:
        sys.exit("no data fetched")

    days = sorted(rows)
    as_of = days[-1]
    prior = days[-2] if len(days) > 1 else None
    a = dt.date.fromisoformat(as_of)
    week = on_or_before(rows, (a - dt.timedelta(days=7)).isoformat())
    month = on_or_before(rows, (a - dt.timedelta(days=30)).isoformat())
    year = on_or_before(rows, (a - dt.timedelta(days=365)).isoformat())

    def bps(cur, ref_day, label):
        if not ref_day or label not in rows[ref_day]:
            return None
        return round((cur - rows[ref_day][label]) * 100, 1)

    tenors = []
    for label, _, years in TENORS:
        if label not in rows[as_of]:
            continue
        cur = rows[as_of][label]
        tenors.append({"tenor": label, "years": years, "yield": cur,
                       "chg1d": bps(cur, prior, label), "chg1w": bps(cur, week, label),
                       "chg1m": bps(cur, month, label), "chg1y": bps(cur, year, label)})

    def curve(day):
        if not day:
            return None
        return {"date": day, "yields": {t: rows[day].get(t) for t, _, _ in TENORS}}

    data = {"source": "U.S. Department of the Treasury, Daily Par Yield Curve Rates",
            "asOf": as_of, "prior": prior, "tenors": tenors,
            "curves": {"current": curve(as_of), "weekAgo": curve(week),
                       "monthAgo": curve(month), "yearAgo": curve(year)},
            "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, indent=1) + "\n")
    print(f"wrote {OUT} as of {as_of}")


if __name__ == "__main__":
    main()
