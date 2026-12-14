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

    try:
        update_history(rows, today)
    except Exception as e:  # history is a nice-to-have; never fail the main update
        print(f"warn: history: {e}", file=sys.stderr)


HIST = OUT.parent / "history.json"
HIST_TENORS = ("5Y", "10Y")
HIST_YEARS = 5
YEAR_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
            "pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={y}")


def fetch_year(year):
    req = urllib.request.Request(YEAR_URL.format(y=year),
                                 headers={"User-Agent": "cappointe-market-data/1.0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        got = parse(r.read().decode("utf-8"))
    if got:
        return got
    out = {}  # fall back to month-by-month
    for m in range(1, 13):
        try:
            out.update(fetch_month(year, m))
        except Exception as e:
            print(f"warn: {year}-{m:02d}: {e}", file=sys.stderr)
    return out


def update_history(rows, today):
    """Keep data/history.json: daily closes for the 5Y and 10Y, last HIST_YEARS years."""
    start = today.replace(year=today.year - HIST_YEARS).isoformat()
    series = {t: {} for t in HIST_TENORS}
    if HIST.exists():
        old = json.loads(HIST.read_text())
        for t in HIST_TENORS:
            series[t] = {d: v for d, v in old.get("series", {}).get(t, [])}
    have = sorted(series[HIST_TENORS[0]])
    if not have or have[0] > (dt.date.fromisoformat(start) + dt.timedelta(days=10)).isoformat():
        for y in range(today.year - HIST_YEARS, today.year + 1):
            try:
                got = fetch_year(y)
            except Exception as e:
                print(f"warn: year {y}: {e}", file=sys.stderr)
                continue
            for d, vals in got.items():
                for t in HIST_TENORS:
                    if t in vals:
                        series[t][d] = vals[t]
    for d, vals in rows.items():  # recent months fetched above always win
        for t in HIST_TENORS:
            if t in vals:
                series[t][d] = vals[t]
    out = {"source": "U.S. Department of the Treasury, Daily Par Yield Curve Rates",
           "series": {t: [[d, series[t][d]] for d in sorted(series[t]) if d >= start]
                      for t in HIST_TENORS},
           "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    HIST.write_text(json.dumps(out, separators=(",", ":")) + "\n")
    print(f"wrote {HIST}: " + ", ".join(f"{t} {len(out['series'][t])} days" for t in HIST_TENORS))


if __name__ == "__main__":
    main()
