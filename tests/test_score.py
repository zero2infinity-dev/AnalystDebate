import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import score  # noqa: E402

TODAY = date(2026, 7, 1)


def days(start, prices):
    """Weekdays only, one price each."""
    out, day = {}, start
    for price in prices:
        while day.weekday() > 4:
            day += timedelta(days=1)
        out[day] = price
        day += timedelta(days=1)
    return out


def entry(run="r1", ticker="ACME", start="2026-01-02", check_on="2026-04-04", prob=0.7, alone=None, months=3):
    return {"ticker": ticker, "benchmark": "SPY", "start": start, "price": 999, "model": "m", "run": run,
            "forecasts": [{"check_on": check_on, "months": months, "prob_beats": prob, "prob_sheet_only": alone}]}


# 2 January to 30 June 2026: ACME gains 10%, and SPY 5%.
ACME = days(date(2026, 1, 2), [100 + 10 * i / 127 for i in range(128)])
SPY = days(date(2026, 1, 2), [100 + 5 * i / 127 for i in range(128)])


def prices(ticker, start):
    return {"ACME": ACME, "SPY": SPY}[ticker]


def test_a_weekend_check_date_uses_the_next_trading_day_and_fresh_prices(tmp_path):
    out = tmp_path / "results.jsonl"
    results, problems, waiting = score.score([entry()], out, TODAY, prices)  # 4 April 2026 is a Saturday
    (r,) = results
    assert (r["from"], r["to"], r["beat"]) == ("2026-01-02", "2026-04-06", True)
    # The logged price of 999 is ignored: it is not adjusted for later dividends.
    assert r["stock_return"] == pytest.approx(ACME[date(2026, 4, 6)] / 100 - 1, abs=1e-6)
    assert not problems and not waiting
    assert [json.loads(line) for line in out.read_text().splitlines()] == results


def test_a_dividend_can_decide_the_result(tmp_path):
    # Both prices end flat, but adjusted closes start lower for the stock that paid out.
    flat, paid = days(date(2026, 1, 2), [100] * 128), days(date(2026, 1, 2), [98] * 60 + [100] * 68)
    (r,), _, _ = score.score([entry()], tmp_path / "r", TODAY, lambda t, s: paid if t == "ACME" else flat)
    assert r["beat"] and r["benchmark_return"] == 0


def test_scoring_twice_adds_nothing(tmp_path):
    out = tmp_path / "results.jsonl"
    score.score([entry()], out, TODAY, prices)
    results, _, _ = score.score([entry()], out, TODAY, lambda *_: pytest.fail("fetched again"))
    assert len(results) == 1 and len(out.read_text().splitlines()) == 1


def test_not_due_yet(tmp_path):
    log = [entry(check_on="2026-07-01"), entry(run="r2", check_on="2026-09-01")]
    results, problems, waiting = score.score(log, tmp_path / "r", TODAY, prices)
    assert not results and not problems and waiting == ["2026-07-01", "2026-09-01"]
    assert "next is due on 2026-07-01" in score.report(results, problems, waiting)


def test_a_check_date_on_the_latest_weekend_waits(tmp_path):
    results, problems, waiting = score.score([entry(check_on="2026-06-27")], tmp_path / "r", date(2026, 6, 29), prices)
    assert not results and not problems and waiting == ["2026-06-27"]


def test_a_stock_that_stopped_trading_is_reported_not_hidden(tmp_path):
    gone = {d: p for d, p in ACME.items() if d < date(2026, 3, 1)}
    results, problems, _ = score.score([entry()], tmp_path / "r", TODAY, lambda t, s: gone if t == "ACME" else SPY)
    assert not results and "no prices after" in problems[0]
    assert "Could not be scored" in score.report(results, problems, [])


def test_one_failed_download_does_not_stop_the_rest(tmp_path):
    def flaky(ticker, start):
        if ticker == "BAD":
            raise OSError("refused")
        return prices(ticker, start)
    results, problems, _ = score.score([entry(ticker="BAD"), entry(run="r2")], tmp_path / "r", TODAY, flaky)
    assert len(results) == 1 and problems == ["BAD: OSError: refused"]


def test_report():
    rows = [{"ticker": "A", "model": "m", "months": 12, "prob_beats": p, "prob_sheet_only": 0.5, "beat": b}
            for p, b in ((0.7, True), (0.7, False), (0.3, False), (1.0, True))]
    assert score.brier(rows) == pytest.approx((0.09 + 0.49 + 0.09 + 0) / 4)
    page = score.report(rows, [], [])
    assert "| m | 12 | 4 | 68% | 50% | 0.167 |" in page
    assert "| 70% to 80% | 2 | 50% |" in page and "| 90% to 100% | 1 | 100% |" in page
    assert "| Fact sheet alone | 4 | 0.250 |" in page and "too few" in page
