"""Filings, events and peers, from made-up documents."""
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))
import debate  # noqa: E402
import factsheet  # noqa: E402
import filings  # noqa: E402
import models  # noqa: E402
from test_runs import SHEET, FakeLLM, home, only_run, run, sheet_file  # noqa: E402, F401

RISK = ("One customer made up 19% of our revenue this year, up from 14% last year. We do not expect this share to fall in 2027. "
        "If that customer reduced its orders, our results would be adversely affected.")
HTML = f"""<html><head><title>10-K</title></head><body><ix:header>hidden words that must not be read by anyone at all, ever, in any debate about it</ix:header>
<h2>Item 1A. Risk Factors</h2><p>{RISK.replace("We do not", "We&#160;do" + chr(10) + "not")}</p>
<table><tr><td>Revenue</td><td>4,850</td><td>4,310</td></tr></table>
<p>These forward-looking statements are made pursuant to the Private Securities Litigation Reform Act and we undertake no obligation to update them.</p>
<div>Gross margin increased, driven by lower component costs and higher prices, partly offset by freight and by tariffs on imported parts.</div></body></html>"""
DOC = {"form": "10-K", "filed": "2026-11-03", "url": "https://www.sec.gov/x.htm", "paragraphs": filings.paragraphs(HTML)}


def test_paragraphs_keep_prose_and_drop_tables_and_hidden_text():
    text = filings.paragraphs(HTML)
    assert text[0] == RISK and len(text) == 3 and "4,850" not in " ".join(text) and "hidden" not in " ".join(text)


def test_the_telling_paragraphs_win_and_keep_their_order():
    text = filings.paragraphs(HTML)
    assert filings.telling(text, limit=len(text[0]) + len(text[2])) == [text[0], text[2]]


def test_a_quote_is_widened_to_whole_sentences():
    # Cutting "We do not" off the front would reverse the meaning.
    assert filings.whole_sentences("expect this share to fall in 2027", DOC["paragraphs"]) == "We do not expect this share to fall in 2027."
    assert filings.whole_sentences("One customer made up 19% of our revenue this year", DOC["paragraphs"]).endswith("14% last year.")


@pytest.mark.parametrize("quote", ["One customer made up 29% of our revenue this year", "short", RISK + " And more."])
def test_a_quote_that_is_not_in_the_filing_is_refused(quote):
    assert filings.whole_sentences(quote, DOC["paragraphs"]) is None


def quoting(*texts):
    return FakeLLM(quotes=[{"document": 1, "topic": "risk", "text": t} for t in texts])


def test_quotes_become_facts_that_can_be_cited():
    sheet = filings.add_quotes({**SHEET, "documents": [DOC]}, quoting("One customer made up 19% of our revenue", "Profits will double next year for sure"))
    added = sheet["facts"][len(SHEET["facts"]):]
    assert [f["id"] for f in added] == ["F28"] and added[0]["url"] == DOC["url"] and "documents" not in sheet
    flags = debate.Checker(sheet["facts"]).check("One customer is 19% of revenue [F28]. It was 77% before [F28].")
    assert [f["detail"] for f in flags] == ["77%: not on the sheet"]


def test_no_usable_quotes_is_said_on_the_sheet():
    assert "quotes from the filings" in filings.add_quotes({**SHEET, "documents": [DOC]}, quoting("Made up words, not in it"))["missing"]


def test_quotes_are_picked_once_even_if_the_debate_stops(home, monkeypatch):  # noqa: F811
    llm = quoting("One customer made up 19% of our revenue")
    llm.fail_on = {3}
    with pytest.raises(RuntimeError):
        run(monkeypatch, llm, sheet_file(home, {**SHEET, "documents": [DOC]}))
    folder, state = only_run(home)
    assert "documents" not in state["sheet"] and state["sheet"]["facts"][-1]["id"] == "F28"
    llm = FakeLLM()
    run(monkeypatch, llm, "--resume", folder.name)
    assert not any(c.schema is filings.Quotes for c in llm.calls)
    assert "([SEC 10-K](https://www.sec.gov/x.htm), 2026-11-03)" in (folder / "transcript.md").read_text()


def test_a_debate_goes_on_without_quotes(home, monkeypatch):  # noqa: F811
    run(monkeypatch, FakeLLM(fail_on=[1]), sheet_file(home, {**SHEET, "documents": [DOC]}))
    assert "quotes from the filings" in only_run(home)[1]["sheet"]["missing"]


def test_reading_filings_stops_at_the_budget():
    with pytest.raises(models.BudgetReached):
        llm = FakeLLM()
        llm.limit = 0.01
        debate.debate({**SHEET, "documents": [DOC]}, llm, say=lambda *_: None)


SUBMISSION = f"""<SEC-DOCUMENT>
<DOCUMENT>
<TYPE>8-K
<FILENAME>a8k.htm
<TEXT>cover</TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>EX-99.1
<FILENAME>release.htm
<TEXT>{HTML}</TEXT>
</DOCUMENT>"""
RECENT = {"form": ["4", "8-K", "8-K", "10-Q", "10-K"], "filingDate": ["2026-12-01", "2026-11-20", "2026-11-05", "2026-11-04", "2026-02-01"],
          "items": ["", "5.02", "2.02,9.01", "", ""], "accessionNumber": [f"0000000001-26-00000{i}" for i in range(5)],
          "primaryDocument": ["a", "b.htm", "c.htm", "q.htm", "k.htm"]}


def test_the_newest_report_and_results_release_are_read(monkeypatch):
    asked = []

    def get(url):
        asked.append(url)
        return SUBMISSION if url.endswith(".txt") else HTML
    monkeypatch.setattr(factsheet, "sec_get", get)
    missing = []
    docs = factsheet.latest_filings(7, RECENT, missing)
    assert [(d["form"], d["filed"]) for d in docs] == [("10-Q", "2026-11-04"), ("results release", "2026-11-05")]
    base = "https://www.sec.gov/Archives/edgar/data/7"
    assert asked == [f"{base}/000000000126000003/q.htm", f"{base}/000000000126000002/0000000001-26-000002.txt"]
    assert docs[1]["url"] == f"{base}/000000000126000002/release.htm" and not missing


def test_a_filing_that_cannot_be_read_is_said_on_the_sheet(monkeypatch):
    monkeypatch.setattr(factsheet, "sec_get", lambda url: "<html></html>")
    missing = []
    assert factsheet.latest_filings(7, RECENT, missing) == []
    assert missing == ["text of the latest annual or quarterly report", "text of the latest results release"]


STOCK = SimpleNamespace(
    calendar={"Earnings Date": [date(2026, 10, 1), date(2027, 1, 28)], "Is Earnings Date Estimate": True},
    earnings_estimate=pd.DataFrame({"avg": [9.43, 10.6], "growth": [0.05, float("nan")], "currency": "USD"}, index=["0y", "+1y"]),
    eps_revisions=pd.DataFrame({"upLast30days": [5.0], "downLast30days": [10.0]}, index=["+1y"]),
    earnings_history=pd.DataFrame({"surprisePercent": [0.058]}, index=[pd.Timestamp("2026-09-30")]),
    analyst_price_targets={},
    insider_purchases=pd.DataFrame({"Insider Purchases Last 6m": ["Purchases", "Sales"], "Shares": [823587.0, 503836.0]}))


def test_outlook():
    rows, absent = factsheet.outlook(STOCK, "2026-12-30")
    got = {label: factsheet.show(value, unit) for label, value, unit, *_ in rows}
    assert got["Next results due"] == "2027-01-28 (Yahoo's estimate)"
    assert got["Analysts' forecast growth in earnings per share, this financial year"] == "5.00%"
    assert "Analysts' forecast growth in earnings per share, next financial year" not in got
    assert got["Changes to forecasts for next financial year, past 30 days"] == "5 analysts raised, 10 cut"
    assert got["Earnings per share against forecasts, quarter to 2026-09-30"] == "5.80%"
    assert got["Shares insiders acquired, past 6 months, including share awards"] == "823,587 shares"
    assert absent == ["analysts' price targets"]


def test_outlook_with_nothing_from_yahoo():
    rows, absent = factsheet.outlook(SimpleNamespace(), "2026-12-30")
    assert rows == [] and len(absent) == 6


def test_peers_and_sector_fund(capsys):
    class Ticker:
        def __init__(self, name):
            self.info = {"forwardPE": 20.0, "operatingMargins": 0.4, "beta": 1}
            self.prices = [] if name == "GONE" else [100.0] * 200 + [110.0] * 100

        def history(self, period):
            return pd.DataFrame({"Close": pd.Series(self.prices, dtype=float)})

    missing = []
    rows = factsheet.compare(SimpleNamespace(Ticker=Ticker), ["MSFT", "GONE"], "technology", "2026-12-30", missing)
    got = {label: factsheet.show(value, unit) for label, value, unit, *_ in rows}
    assert got["XLK 12-month total return (fund for its sector)"] == "10.00%"
    assert got["MSFT price / forecast earnings"] == "20.00x" and got["MSFT operating margin"] == "40.00%"
    assert missing == ["figures for GONE"]


def test_peer_list():
    assert factsheet.peer_list("msft, BRK.B,msft,aapl", "AAPL") == ["MSFT", "BRK-B"]
    with pytest.raises(LookupError):
        factsheet.peer_list("A,B,C,D,E")


