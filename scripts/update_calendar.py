#!/usr/bin/env python3
"""Build data/calendar.json: upcoming market-moving U.S. economic releases.

Release dates come from the official calendars of the Bureau of Labor
Statistics (CPI, jobs report, PPI, JOLTS) and the Bureau of Economic Analysis
(GDP, PCE), plus U.S. Treasury 10- and 30-year auctions from FiscalData.
The most recent ("prior") reading for each release comes from FRED.

Standard library only. If one source fails, that source's events from the
previous run are kept so the page never goes blank.
"""
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import urllib.request
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "calendar.json")
UA = "Mozilla/5.0 (compatible; CapPointeMarketData/1.0; +https://cappointe.com)"
HORIZON_DAYS = 60
MAX_EVENTS = 8

BLS_ICS = "https://www.bls.gov/schedule/news_release/bls.ics"
BEA_ICS = "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
FISCAL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/"
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="

MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def get(url, timeout=40):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ---------------------------------------------------------------- ICS parsing
def parse_ics(text):
    lines = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    events, cur = [], None
    for ln in lines:
        if ln == "BEGIN:VEVENT":
            cur = {}
        elif ln == "END:VEVENT":
            if cur is not None:
                events.append(cur)
            cur = None
        elif cur is not None and ":" in ln:
            k, v = ln.split(":", 1)
            name = k.split(";")[0]
            cur[name] = v
            if name == "DTSTART":
                cur["_params"] = k
    out = []
    for e in events:
        s = e.get("SUMMARY", "").replace("\\,", ",").replace("\\;", ";").strip()
        d = e.get("DTSTART", "")
        m = re.match(r"(\d{8})(?:T(\d{4,6}))?(Z)?", d)
        if not s or not m:
            continue
        day = dt.datetime.strptime(m.group(1), "%Y%m%d")
        tm = m.group(2) or "0000"
        when = day.replace(hour=int(tm[:2]), minute=int(tm[2:4]))
        if m.group(3):
            when = when.replace(tzinfo=dt.timezone.utc).astimezone(ET)
        else:
            when = when.replace(tzinfo=ET)
        out.append((when, s, bool(m.group(2))))
    return out


def classify_bls(summary):
    s = summary
    period = ""
    m = re.search(r"\bfor (.+)$", s)
    if m:
        period = m.group(1).strip()
    if s.startswith("Consumer Price Index"):
        return "cpi", "Consumer Price Index (CPI)", period
    if s.startswith("Employment Situation") and "Veterans" not in s:
        return "jobs", "Employment Report", period
    if s.startswith("Producer Price Index"):
        return "ppi", "Producer Price Index (PPI)", period
    if s.startswith("Job Openings and Labor Turnover"):
        return "jolts", "Job Openings (JOLTS)", period
    return None


def classify_bea(summary):
    s = summary
    if s.startswith("Personal Income and Outlays"):
        period = s.split(",", 1)[1].strip() if "," in s else ""
        return "pce", "PCE Inflation (Personal Income & Outlays)", period
    if (s.startswith("GDP") or s.startswith("Gross Domestic Product")) and not re.match(r"^(GDP|Gross Domestic Product) by (State|County|Industry)", s):
        est = re.search(r"\((Advance|Second|Third)[^)]*\)", s)
        q = re.search(r"(\d)(?:st|nd|rd|th) Quarter(?: and Year)? (\d{4})", s)
        period = ""
        if q:
            period = "Q%s %s" % (q.group(1), q.group(2))
        label = "GDP" + (" (%s Estimate)" % est.group(1) if est else "")
        return "gdp", label, period
    return None


def short_period(p):
    """'November 2026' -> 'Nov 2026'."""
    for i, full in enumerate(["January", "February", "March", "April", "May", "June", "July",
                              "August", "September", "October", "November", "December"]):
        p = p.replace(full, MON[i])
    return p


BLS_PAGES = {"cpi": ("cpi", "Consumer Price Index (CPI)"), "jobs": ("empsit", "Employment Report"),
             "ppi": ("ppi", "Producer Price Index (PPI)"), "jolts": ("jolts", "Job Openings (JOLTS)")}


def bls_pages(pri, now, end):
    """Per-release BLS schedule pages list dates well into next year."""
    out = []
    for key, (slug, name) in BLS_PAGES.items():
        html = get("https://www.bls.gov/schedule/news_release/%s.htm" % slug)
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"\s+", " ", text)
        for m in re.finditer(r"([A-Z][a-z]+ \d{4}) ([A-Z][a-z]{2})\.? (\d{1,2}), (\d{4}) (\d{1,2}):(\d{2}) (AM|PM)", text):
            per, mon, day, yr, hh, mm, ap = m.groups()
            if mon not in MON:
                continue
            h = int(hh) % 12 + (12 if ap == "PM" else 0)
            when = dt.datetime(int(yr), MON.index(mon) + 1, int(day), h, int(mm), tzinfo=ET)
            if when < now - dt.timedelta(hours=6) or when.date() > end:
                continue
            out.append({"key": key, "date": when.date().isoformat(), "time": fmt_time(when, True),
                        "ts": when.isoformat(), "name": name, "period": short_period(per),
                        "source": "bls", "prior": pri.get(key)})
    return out


# ------------------------------------------------------------ prior readings
def fred(series):
    rows = list(csv.reader(io.StringIO(get(FRED_CSV + series))))[1:]
    obs = []
    for r in rows:
        if len(r) >= 2 and r[1] not in ("", "."):
            obs.append((dt.date.fromisoformat(r[0]), float(r[1])))
    return obs


def yoy(obs):
    d, v = obs[-1]
    for d0, v0 in reversed(obs):
        if d0.year == d.year - 1 and d0.month == d.month:
            return d, (v / v0 - 1) * 100
    return d, None


def mlabel(d):
    return "%s %d" % (MON[d.month - 1], d.year)


def priors():
    p = {}
    def safe(key, fn):
        try:
            p[key] = fn()
        except Exception as e:  # noqa: BLE001
            print("prior %s failed: %s" % (key, e), file=sys.stderr)
    def cpi():
        d, h = yoy(fred("CPIAUCSL")); _, c = yoy(fred("CPILFESL"))
        return {"text": "%.1f%% y/y; core %.1f%%" % (h, c), "period": mlabel(d)}
    def jobs():
        pay = fred("PAYEMS"); u = fred("UNRATE")
        chg = pay[-1][1] - pay[-2][1]
        return {"text": "%+.0fK jobs; %.1f%% unemployment" % (chg, u[-1][1]), "period": mlabel(pay[-1][0])}
    def ppi():
        d, v = yoy(fred("PPIFIS"))
        return {"text": "%.1f%% y/y (final demand)" % v, "period": mlabel(d)}
    def jolts():
        o = fred("JTSJOL")
        return {"text": "%.2fM openings" % (o[-1][1] / 1000), "period": mlabel(o[-1][0])}
    def pce():
        d, h = yoy(fred("PCEPI")); _, c = yoy(fred("PCEPILFE"))
        return {"text": "%.1f%% y/y; core %.1f%%" % (h, c), "period": mlabel(d)}
    def gdp():
        o = fred("GDPC1")
        (d, v), (_, v0) = o[-1], o[-2]
        q = (d.month - 1) // 3 + 1
        return {"text": "%+.1f%% annualized" % (((v / v0) ** 4 - 1) * 100), "period": "Q%d %d" % (q, d.year)}
    for k, f in [("cpi", cpi), ("jobs", jobs), ("ppi", ppi), ("jolts", jolts), ("pce", pce), ("gdp", gdp)]:
        safe(k, f)
    return p


# --------------------------------------------------------------- auctions
def auctions(today):
    out, prior = [], {}
    for term in ("10-Year", "30-Year"):
        try:
            q = (FISCAL + "auctions_query?fields=auction_date,security_term,high_yield,security_type"
                 "&filter=security_term:eq:%s,auction_date:lte:%s&sort=-auction_date&page[size]=5"
                 % (term, today.isoformat()))
            for r in json.loads(get(q))["data"]:
                if r.get("high_yield") not in (None, "", "null"):
                    prior[term] = {"text": "%.3f%% high yield" % float(r["high_yield"]),
                                   "period": "%s auction" % mlabel(dt.date.fromisoformat(r["auction_date"]))}
                    break
        except Exception as e:  # noqa: BLE001
            print("auction prior %s failed: %s" % (term, e), file=sys.stderr)
    data = json.loads(get(FISCAL + "upcoming_auctions?filter=auction_date:gte:%s&sort=auction_date&page[size]=100" % today.isoformat()))["data"]
    for r in data:
        term = (r.get("security_term") or "").strip()
        if term not in ("10-Year", "30-Year") and not re.match(r"^(9-Year 1\d-Month|29-Year 1\d-Month)$", term):
            continue
        base = "10-Year" if term.startswith(("10", "9")) else "30-Year"
        kind = "Note" if base == "10-Year" else "Bond"
        d = dt.date.fromisoformat(r["auction_date"])
        when = dt.datetime(d.year, d.month, d.day, 13, 0, tzinfo=ET)
        reopen = "" if term == base else " (Reopening)"
        out.append({"key": "auction" + base[:2], "date": d.isoformat(), "time": "1:00 PM",
                    "ts": when.isoformat(), "name": "%s Treasury %s Auction%s" % (base, kind, reopen),
                    "period": "", "source": "treasury", "prior": prior.get(base)})
    return out


# ------------------------------------------------------------------- main
def fmt_time(when, has_time):
    if not has_time:
        return ""
    h = when.hour % 12 or 12
    return "%d:%02d %s" % (h, when.minute, "AM" if when.hour < 12 else "PM")


def from_ics(url, classify, source, pri, now, end):
    out = []
    allev = parse_ics(get(url))
    for when, summary, has_time in allev:
        c = classify(summary)
        if not c or when < now - dt.timedelta(hours=6) or when.date() > end:
            continue
        key, name, period = c
        out.append({"key": key, "date": when.date().isoformat(), "time": fmt_time(when, has_time),
                    "ts": when.isoformat(), "name": name, "period": short_period(period),
                    "source": source, "prior": pri.get(key)})
    return out


def main():
    now = dt.datetime.now(ET)
    end = (now + dt.timedelta(days=HORIZON_DAYS)).date()
    previous = {}
    if os.path.exists(OUT):
        try:
            previous = json.load(open(OUT))
        except Exception:  # noqa: BLE001
            previous = {}
    old = [e for e in previous.get("events", []) if e.get("ts", "") >= (now - dt.timedelta(hours=6)).isoformat()]
    pri = priors()

    events, status = [], {}
    for source, fn in [
        ("bls", lambda: from_ics(BLS_ICS, classify_bls, "bls", pri, now, end)),
        ("bls_pages", lambda: bls_pages(pri, now, end)),
        ("bea", lambda: from_ics(BEA_ICS, classify_bea, "bea", pri, now, end)),
        ("treasury", lambda: auctions(now.date())),
    ]:
        try:
            got = fn()
            status[source] = "ok (%d)" % len(got)
        except Exception as e:  # noqa: BLE001
            got = [e2 for e2 in old if e2.get("source") == source.split("_")[0]]
            for e2 in got:  # refresh prior readings on carried-over events
                e2["prior"] = pri.get(e2["key"], e2.get("prior"))
            status[source] = "failed, kept %d previous: %s" % (len(got), str(e)[:120])
        events += got

    # de-duplicate (same release, same day) and keep the next few
    seen, uniq = set(), []
    for e in sorted(events, key=lambda x: (x["ts"], x["period"] == "")):
        k = (e["key"], e["date"])
        if k not in seen:
            seen.add(k)
            uniq.append(e)
    uniq = [e for e in uniq if e["date"] <= end.isoformat()]
    ups = uniq[:MAX_EVENTS]

    doc = {"source": "U.S. Bureau of Labor Statistics; U.S. Bureau of Economic Analysis; "
                     "U.S. Department of the Treasury; prior readings from FRED (Federal Reserve Bank of St. Louis)",
           "generated": now.isoformat(timespec="seconds"), "status": status, "events": ups}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(doc, f, indent=1)
    print(json.dumps(status))
    for e in ups:
        print(e["date"], e["time"], e["name"], e["period"], (e.get("prior") or {}).get("text"))
    if not ups:
        sys.exit("no events found")


if __name__ == "__main__":
    main()
