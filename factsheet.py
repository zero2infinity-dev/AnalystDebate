"""Builds the fact sheet: Yahoo Finance (via yfinance) for price and ratios, SEC EDGAR for filings and annual accounts."""
import json
import os
import re
import sys
import urllib.request
from datetime import date

import filings

BENCHMARK = "SPY"

# yfinance `info` key -> label, unit, multiplier
RATIOS = {
    "marketCap": ("Market value", "USD", 1),
    "trailingPE": ("Price / trailing earnings", "x", 1),
    "forwardPE": ("Price / forecast earnings", "x", 1),
    "priceToSalesTrailing12Months": ("Price / trailing sales", "x", 1),
    "enterpriseToEbitda": ("Enterprise value / EBITDA", "x", 1),
    "revenueGrowth": ("Revenue growth, latest quarter on a year earlier", "%", 100),
    "grossMargins": ("Gross margin", "%", 100),
    "operatingMargins": ("Operating margin", "%", 100),
    "freeCashflow": ("Free cash flow, trailing year", "USD", 1),
    "totalCash": ("Cash", "USD", 1),
    "totalDebt": ("Total debt", "USD", 1),
    "beta": ("Beta", "", 1),
    "shortPercentOfFloat": ("Shares sold short, share of float", "%", 100),
}
# What goes on the sheet for each peer.
PEER_RATIOS = ("marketCap", "trailingPE", "forwardPE", "priceToSalesTrailing12Months", "revenueGrowth", "operatingMargins")
MAX_PEERS = 4
SECTOR_FUNDS = {"technology": "XLK", "financial-services": "XLF", "healthcare": "XLV", "consumer-cyclical": "XLY",
                "consumer-defensive": "XLP", "energy": "XLE", "industrials": "XLI", "basic-materials": "XLB", "utilities": "XLU",
                "real-estate": "XLRE", "communication-services": "XLC"}
# These mean nothing for a bank, so a figure for one is an artefact of the data.
NOT_FOR_BANKS = ("enterpriseToEbitda", "freeCashflow", "grossMargins")
# Headlines that name the company but are about the reader's own money.
PERSONAL_FINANCE = re.compile(r"\b(IRA|Roth|401\(?k\)?|Social Security|taxable income|retirees?|inherit(ed|ance)?)\b", re.I)
# Companies tag the same line differently; the tag with the most recent year wins.
ACCOUNTS = {
    "Revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"],
    "Net income": ["NetIncomeLoss", "ProfitLoss"],
    "Operating income": ["OperatingIncomeLoss"],
    "Operating cash flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "Capital spending": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
}


# What the item codes on an 8-K mean; 9.01 only says "exhibits attached".
ITEMS = {"1.01": "new material agreement", "1.02": "material agreement ended", "1.05": "cybersecurity incident",
         "2.01": "acquisition or sale completed", "2.02": "results", "2.03": "new debt", "2.05": "restructuring costs",
         "2.06": "write-down", "4.01": "auditor change", "4.02": "past accounts no longer reliable",
         "5.02": "director or executive change", "5.07": "shareholder vote", "7.01": "public disclosure", "8.01": "other event"}


def topics(codes):
    return ", ".join(ITEMS.get(c, f"item {c}") for c in codes.split(",") if c != "9.01") or "exhibits"


def show(value, unit):
    if not isinstance(value, (int, float)):
        return str(value)
    if unit == "USD":
        for size, letter in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
            if abs(value) >= size:
                return f"{'-' if value < 0 else ''}${abs(value) / size:,.2f}{letter}"
        return f"{'-' if value < 0 else ''}${abs(value):,.2f}"
    return f"{value:,.0f}{unit}" if unit == " shares" else f"{value:,.2f}{unit}"


def render(sheet):
    lines = [f"{sheet['name']} ({sheet['ticker']}), as of {sheet['as_of']}. Benchmark: {sheet['benchmark']['ticker']}."]
    lines += [f"[{f['id']}] {f['label']}: {show(f['value'], f['unit'])} ({f['source']}, {f['as_of']})" for f in sheet["facts"]]
    if sheet.get("missing"):
        lines.append("Not available on this sheet: " + "; ".join(sheet["missing"]) + ".")
    return "\n".join(lines)


def price_facts(closes, name):
    """closes: pandas Series of daily adjusted closes, oldest first."""
    daily = closes.pct_change().dropna()
    out = []
    for label, days in (("3-month", 63), ("6-month", 126), ("12-month", 252)):
        if len(closes) > days:
            out.append((f"{name} {label} total return", (closes.iloc[-1] / closes.iloc[-1 - days] - 1) * 100, "%"))
    year = closes.iloc[-253:]
    out.append((f"{name} volatility, annualised, past year", daily.iloc[-252:].std() * 252**0.5 * 100, "%"))
    out.append((f"{name} largest fall from a peak, past year", (year / year.cummax() - 1).min() * 100, "%"))
    return out


def annual(companyfacts, tags, years=3):
    """Latest full-year values from 10-Ks, newest first: [(year end, value)]."""
    best = []
    for tag in tags:
        by_end = {}
        rows = companyfacts["facts"].get("us-gaap", {}).get(tag, {}).get("units", {}).get("USD", [])
        for r in sorted(rows, key=lambda r: r["filed"]):  # a later filing restates an earlier one
            if r["form"].startswith("10-K") and "start" in r:
                if 350 <= (date.fromisoformat(r["end"]) - date.fromisoformat(r["start"])).days <= 380:
                    by_end[r["end"]] = r["val"]
        found = sorted(by_end.items(), reverse=True)[:years]
        if found and (not best or found[0][0] > best[0][0]):
            best = found
    return best


def returns(closes, name):
    return [f for f in price_facts(closes, name) if f[0].endswith("total return")]


def sec_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": f"debate-club {os.environ['SEC_CONTACT']}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def sec_json(url):
    return json.loads(sec_get(url))


def filing_text(form, filed, url, html):
    paras = filings.telling(filings.paragraphs(html))
    if not paras:
        raise LookupError(f"no readable text in the {form}")
    return {"form": form, "filed": filed, "url": url, "paragraphs": paras}


def latest_filings(cik, recent, missing):
    """The text of the newest annual or quarterly report, and of the newest results release."""
    rows = list(zip(recent["form"], recent["filingDate"], recent["items"], recent["accessionNumber"], recent["primaryDocument"]))
    report = next((r for r in rows if r[0] in ("10-K", "10-Q")), None)
    release = next((r for r in rows if r[0] == "8-K" and "2.02" in r[2].split(",")), None)
    out = []

    def folder(accession):
        return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}"

    def read_report():
        form, filed, _, accession, name = report
        url = f"{folder(accession)}/{name}"
        return filing_text(form, filed, url, sec_get(url))

    def read_release():
        _, filed, _, accession, _ = release
        name, html = filings.exhibit(sec_get(f"{folder(accession)}/{accession}.txt"))
        return filing_text("results release", filed, f"{folder(accession)}/{name}", html)

    for found, what, read in ((report, "text of the latest annual or quarterly report", read_report),
                              (release, "text of the latest results release", read_release)):
        doc = attempt(what, read, None, missing) if found else missing.append(what)
        if doc:
            out.append(doc)
    return out


def sec_facts(ticker, missing, read_filings=True):
    """Returns (rows for the sheet, filings with their text)."""
    if not os.environ.get("SEC_CONTACT"):
        raise LookupError("set sec_contact in config.ini to your email address; the SEC refuses anonymous clients")
    index = sec_json("https://www.sec.gov/files/company_tickers.json")
    cik = next((r["cik_str"] for r in index.values() if r["ticker"] == ticker.replace(".", "-")), None)
    if cik is None:
        raise LookupError(f"{ticker} is not in the SEC's ticker list")
    out = []
    accounts = sec_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
    shares = accounts["facts"].get("dei", {}).get("EntityCommonStockSharesOutstanding", {}).get("units", {}).get("shares", [])
    if shares:
        latest = max(shares, key=lambda r: (r["end"], r["filed"]))
        out.append(("Shares outstanding", latest["val"], " shares", f"SEC {latest['form']}", latest["end"]))
    for label, tags in ACCOUNTS.items():
        for end, value in annual(accounts, tags):
            out.append((f"{label}, year to {end}", value, "USD", "SEC 10-K", end))
    recent = sec_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")["filings"]["recent"]
    kept = 0
    for form, filed, items in zip(recent["form"], recent["filingDate"], recent["items"]):
        if form in ("10-K", "10-Q", "8-K") and kept < 8:
            out.append((f"Filing {form}", f"filed {filed}" + (f": {topics(items)}" if items else ""), "", "SEC EDGAR", filed))
            kept += 1
    return out, latest_filings(cik, recent, missing) if read_filings else []


def outlook(stock, as_of):
    """What is coming, and what analysts expect. Returns (rows, names of the parts Yahoo has nothing for)."""
    def calendar():
        c = stock.calendar
        coming = [d for d in c.get("Earnings Date") or [] if d.isoformat() >= as_of]
        if coming:
            yield "Next results due", coming[0].isoformat() + (" (Yahoo's estimate)" if c.get("Is Earnings Date Estimate") else ""), ""

    def estimates():
        table = stock.earnings_estimate
        for period, name in (("0y", "this financial year"), ("+1y", "next financial year")):
            row = table.loc[period]
            if row["avg"] == row["avg"] and row.get("currency", "USD") == "USD":
                yield f"Analysts' average forecast of earnings per share, {name}", float(row["avg"]), "USD"
                if row["growth"] == row["growth"]:
                    yield f"Analysts' forecast growth in earnings per share, {name}", float(row["growth"]) * 100, "%"

    def revisions():
        row = stock.eps_revisions.loc["+1y"]
        yield ("Changes to forecasts for next financial year, past 30 days",
               f"{int(row['upLast30days'])} analysts raised, {int(row['downLast30days'])} cut", "")

    def surprises():
        for quarter, row in stock.earnings_history.tail(4).iterrows():
            if row["surprisePercent"] == row["surprisePercent"]:
                yield f"Earnings per share against forecasts, quarter to {quarter.date()}", float(row["surprisePercent"]) * 100, "%"

    def targets():
        t = stock.analyst_price_targets
        if t.get("mean"):
            yield "Analysts' average price target", float(t["mean"]), "USD"

    def insiders():
        table = stock.insider_purchases
        shares = dict(zip(table.iloc[:, 0], table["Shares"]))
        # Yahoo counts shares received as pay as purchases, so say so rather than call it buying.
        for key, label in (("Purchases", "Shares insiders acquired, past 6 months, including share awards"),
                           ("Sales", "Shares insiders sold, past 6 months")):
            if shares[key] == shares[key]:
                yield label, float(shares[key]), " shares"

    rows, absent = [], []
    for name, get in (("next results date", calendar), ("earnings forecasts", estimates), ("changes to earnings forecasts", revisions),
                      ("past earnings surprises", surprises), ("analysts' price targets", targets), ("insider dealing", insiders)):
        try:
            found = list(get())
        except Exception:  # yfinance raises many kinds
            found = []
        rows += [(*row, "Yahoo", as_of) for row in found]
        if not found:
            absent.append(name)
    return rows, absent


def compare(yf, tickers, sector, as_of, missing):
    """Peers the user chose, and the fund that tracks the company's sector."""
    rows = []
    fund = SECTOR_FUNDS.get(sector)
    if fund:
        closes = attempt(f"returns for the sector fund {fund}", lambda: yf.Ticker(fund).history(period="2y")["Close"].dropna(), None, missing)
        if closes is not None and not closes.empty:
            rows += [(f"{label} (fund for its sector)", v, unit, "Yahoo", as_of) for label, v, unit in returns(closes, fund)]
    for ticker in tickers:
        def peer(ticker=ticker):
            stock = yf.Ticker(ticker)
            closes = stock.history(period="2y")["Close"].dropna()
            if closes.empty:
                raise LookupError(f"Yahoo has no prices for {ticker}")
            found = [r for r in returns(closes, ticker) if "12-month" in r[0]]
            found += [(f"{ticker} {RATIOS[k][0][0].lower()}{RATIOS[k][0][1:]}", stock.info[k] * RATIOS[k][2], RATIOS[k][1])
                      for k in PEER_RATIOS if isinstance(stock.info.get(k), (int, float))]
            return [(label, v, unit, "Yahoo", as_of) for label, v, unit in found]
        rows += attempt(f"figures for {ticker}", peer, [], missing)
    return rows


def peer_list(text, ticker=""):
    names = list(dict.fromkeys(p.strip().upper().replace(".", "-") for p in text.split(",") if p.strip()))
    names = [n for n in names if n != ticker]
    if len(names) > MAX_PEERS:
        raise LookupError(f"at most {MAX_PEERS} peers, so that the sheet stays readable")
    return names


def valuation(price, sec, as_of):
    """Stand-in for Yahoo's ratios: price and SEC share count against the latest full year."""
    def latest(prefix):
        return next((v for label, v, *_ in sec if label.startswith(prefix)), None)
    shares, out = latest("Shares outstanding"), []
    if shares:
        cap = price * shares
        out.append(("Market value (price x shares outstanding)", cap, "USD", "Yahoo price, SEC shares", as_of))
        for name, line in (("earnings", "Net income"), ("sales", "Revenue")):
            base = latest(line + ",")
            if base and base > 0:
                out.append((f"Market value / last full-year {name}", cap / base, "x", "Yahoo price, SEC accounts", as_of))
    return out


def about(title, ticker, name):
    """Yahoo's feed for a stock is full of other companies' news; keep headlines about this one."""
    if PERSONAL_FINANCE.search(title):
        return False
    first = re.sub(r"^The ", "", name).split()[0].strip(",.")
    return bool(re.search(rf"\b({re.escape(ticker)}|{re.escape(first)})\b", title))


def ratios(info):
    """Returns the rows Yahoo has, and the names of those it does not."""
    bank = (info.get("industryKey") or "").startswith("banks")
    rows, missing = [], []
    for key, (label, unit, mult) in RATIOS.items():
        value = info.get(key)
        if bank and key in NOT_FOR_BANKS:
            missing.append(f"{label} (does not apply to banks)")
        elif not isinstance(value, (int, float)) or value != value or (key == "grossMargins" and value == 0):
            missing.append(label)  # Yahoo writes a gross margin of 0 when there isn't one
        else:
            rows.append((label, value * mult, unit))
    return rows, missing


def drop(sheet, ids):
    """Take facts off the sheet. The rest keep their IDs."""
    ids = {i.strip().upper() for i in ids if i.strip()}
    unknown = ids - {f["id"] for f in sheet["facts"]}
    if unknown:
        raise LookupError(f"not on the sheet: {', '.join(sorted(unknown))}")
    return {**sheet, "facts": [f for f in sheet["facts"] if f["id"] not in ids]}


def attempt(what, get, default, missing):
    """A sheet missing one source is still usable, so say what is missing and carry on."""
    try:
        return get()
    except Exception as e:  # yfinance raises many kinds
        print(f"warning: no {what} on this sheet: {type(e).__name__}: {str(e)[:150]}", file=sys.stderr)
        missing.append(what)
        return default


def fetch(ticker, peers="", read_filings=True):
    import yfinance as yf

    ticker, missing = ticker.upper(), []
    peer_list(peers)  # so that a bad list fails before anything is fetched
    stock = yf.Ticker(ticker)
    closes = stock.history(period="2y")["Close"].dropna()
    if closes.empty and "." in ticker:  # share classes: Yahoo writes BRK.B as BRK-B
        ticker = ticker.replace(".", "-")
        stock = yf.Ticker(ticker)
        closes = stock.history(period="2y")["Close"].dropna()
    bench = yf.Ticker(BENCHMARK).history(period="2y")["Close"].dropna()
    if closes.empty or bench.empty:
        raise LookupError(f"Yahoo returned no prices for {ticker} or {BENCHMARK}")
    as_of = closes.index[-1].date().isoformat()
    currency = stock.history_metadata.get("currency", "USD")
    if currency != "USD":
        raise LookupError(f"{ticker} trades in {currency}; only US-dollar listings are supported")
    info = attempt("ratios from Yahoo", lambda: stock.info, {}, missing)
    if "marketCap" not in info:
        print("warning: Yahoo gave no ratios; using valuation worked out from SEC accounts", file=sys.stderr)

    price = float(closes.iloc[-1])
    rows = [("Share price", price, "USD", "Yahoo", as_of)]
    for days in (50, 200):
        if len(closes) >= days:
            rows.append((f"{days}-day average price", closes.iloc[-days:].mean(), "USD", "Yahoo", as_of))
    for label, value, unit in price_facts(closes, ticker) + price_facts(bench, BENCHMARK):
        rows.append((label, value, unit, "Yahoo", as_of))
    if info:
        found, absent = ratios(info)
        rows += [(label, value, unit, "Yahoo", as_of) for label, value, unit in found]
        missing += absent

    coming, absent = outlook(stock, as_of)
    rows += coming
    missing += absent
    rows += compare(yf, peer_list(peers, ticker), info.get("sectorKey"), as_of, missing)

    sec, documents = attempt("SEC filings and annual accounts", lambda: sec_facts(ticker, missing, read_filings), ([], []), missing)
    if sec:
        missing += [f"{label} (annual accounts)" for label in ACCOUNTS if not any(r[0].startswith(label + ",") for r in sec)]
    if "marketCap" not in info:
        worked_out = valuation(price, sec, as_of)
        rows += worked_out
        if worked_out:
            missing = [m for m in missing if m != RATIOS["marketCap"][0]]
    rows += sec

    name, kept = info.get("longName") or ticker, 0
    for item in attempt("news headlines", lambda: stock.get_news(count=40), [], missing):
        c = item.get("content") or {}
        if kept < 8 and about(c.get("title") or "", ticker, name):
            kept += 1
            who = (c.get("provider") or {}).get("displayName") or "unknown publisher"
            rows.append(("Headline", c["title"], "", who, (c.get("pubDate") or "")[:10]))

    return {
        "ticker": ticker, "name": name, "as_of": as_of, "fictional": False,
        "price": price, "benchmark": {"ticker": BENCHMARK, "price": float(bench.iloc[-1])},
        "missing": missing, **({"documents": documents} if documents else {}),
        "facts": [{"id": f"F{i}", "label": label, "value": float(v) if isinstance(v, (int, float)) else v,
                   "unit": unit, "source": src, "as_of": when}
                  for i, (label, v, unit, src, when) in enumerate(rows, 1)],
    }
