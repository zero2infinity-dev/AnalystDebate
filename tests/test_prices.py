import re
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))
import debate  # noqa: E402
import prices  # noqa: E402
from test_runs import REAL, FakeLLM, home, only_run, run, sheet_file  # noqa: E402, F401
from test_summary import edit, make  # noqa: E402


@pytest.mark.parametrize("ending", [
    "Price range, next 12 months: low $70.00, high $1,110.50",
    "**Price range, next 12 months:** low **$70**, high **$1,110.50**.",
    "Price\u202frange, next 12\u2011months: Low (buy) $70 [F1], High (sell) $1,110.50 [F2]",
    "- Price range, next 12 months:\n- low: $70\n- high: $1,110.50",
    "My price range rests on volatility.\n\nPrice range, next 12 months: low 70, high 1110.5",
])
def test_the_range_is_read_and_taken_out_of_the_speech(ending):
    text, r = prices.take(f"The low bar matters [F1].\n\n{ending.replace(chr(0x202f), ' ')}", 100)
    assert r == {"low": 70, "high": 1110.5} and text.startswith("The low bar matters [F1].") and "1,110" not in text


@pytest.mark.parametrize("text", [
    "The 52-week low is $70 and the high is $110.", "Done.\nPrice range, next 12 months: low $110, high $70",
    "Done.\nPrice range, next 12 months: low $<price>, high $<price>", "Done.\nPrice range, next 12 months: low $70B, high $9,000B",
    "Price range, next 12 months: low $70, high $110"])
def test_an_unusable_range_is_left_in_the_text(text):
    assert prices.take(text, 100) == (text, None)


def test_low_must_be_below_high():
    with pytest.raises(ValidationError):
        prices.PriceRange(low=2, high=1)


def test_ranges_reach_every_output_and_the_judge_without_being_fact_checked(home, monkeypatch, capsys):  # noqa: F811
    llm = FakeLLM()
    run(monkeypatch, llm, sheet_file(home))
    folder, state = only_run(home)
    assert prices.ranges(state) == {r: {"low": 70, "high": 110} for r in debate.ROLES}
    assert not any(s["flags"] or "Price range" in s["text"] for s in state["speeches"])
    said = capsys.readouterr().out
    assert "| Average | $70.00 (-17%) | $110.00 (+31%) |" in said
    judge = next(c for c in llm.calls if c.schema and "bull" in c.schema.model_fields)
    assert judge.text.count("low $70.00, high $110.00") == 4
    assert "| Bear | $70.00 (-17%) | $110.00 (+31%) |" in (folder / "transcript.md").read_text()
    html = (folder / "transcript.html").read_text()
    assert "What price each analyst expects" in html and "low $70.00, high $110.00" in html


def test_an_analyst_who_forgets_is_asked_once_and_may_still_fail(home, monkeypatch):  # noqa: F811
    llm = FakeLLM(fail_on=[17])
    llm.prices_line = ""
    run(monkeypatch, llm, sheet_file(home))
    _, state = only_run(home)
    assert len(llm.calls) == 18 + 4
    assert sorted(map(str, prices.ranges(state).values())) == ["{'low': 60.0, 'high': 120.0}"] * 3
    assert state["verdict"]


def test_an_older_debate_shows_no_prices_and_is_not_asked_again(home, monkeypatch):  # noqa: F811
    run(monkeypatch, FakeLLM(), sheet_file(home))
    edit(home, "ACME", lambda s: [x.pop("range", None) for x in s["speeches"]])
    folder, _ = only_run(home)
    llm = FakeLLM()
    run(monkeypatch, llm, "--resume", folder.name)
    assert not llm.calls and "What price" not in (folder / "transcript.html").read_text()
    assert "to buy at" not in make(home, monkeypatch)


def test_the_summary_shows_prices_and_leaves_older_debates_blank(home, monkeypatch):  # noqa: F811
    for ticker in ("OLD", "NEW"):
        run(monkeypatch, FakeLLM(), sheet_file(home, {**REAL, "ticker": ticker}))
    edit(home, "OLD", lambda s: [x.pop("range", None) for x in s["speeches"]])
    out = make(home, monkeypatch)
    cells = {t: re.findall(r'data-l="(?:Low|High)[^"]*" class="n" data-v="([^"]*)">(.*?)</td>', row)
             for row in re.findall(r"<tr class.*?</tr>", out) for t in ("OLD", "NEW") if f">{t}</a>" in row}
    assert cells["OLD"] == [("", ""), ("", "")]
    assert [c[1] for c in cells["NEW"]] == ["$70.00<small>-17%</small>", "$110.00<small>+31%</small>"]
