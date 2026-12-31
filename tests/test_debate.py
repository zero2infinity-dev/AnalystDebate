import json
import sys
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import anthropic
import pandas as pd
import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import debate  # noqa: E402
import factsheet  # noqa: E402
import models  # noqa: E402
from factcheck import Checker  # noqa: E402

SHEET = json.loads((ROOT / "sheets/demo.json").read_text())


def kinds(*speeches):
    c = Checker(SHEET["facts"])
    return [f["kind"] for s in speeches for f in c.check(s)]


@pytest.mark.parametrize("text", [
    "Revenue was $4.85B [F6].",
    "Revenue reached $4.9 billion [F6].",
    "It fell 6.8% in three months [F4].",
    "It fell 22.7 percent from its peak [F20].",
    "One customer is 19% of revenue [F24].",
    "It trades above its 200-day average, on 28.9x earnings [F3][F14].",
    "There are 3 reasons to wait until 2027, and the 10-K shows it.",
    "Sales grew [F6][F7] [calc: (4.85B - 4.31B) / 4.31B = 12.5%].",
    "Growth was [calc: 4.85 / 4.31 = 1.125]. That 1.125 matters.",
    "Free cash flow: [calc: $905M − $310M = $595M] [F11][F12].",
])
def test_good_numbers_pass(text):
    assert kinds(text) == []


# Ways the Nemotron models wrote correct sums in real debates.
@pytest.mark.parametrize("text", [
    "Sales grew 12.5% [F6, F7; calc: (4.85 - 4.31) / 4.31 = 0.125].",
    "Sales grew 12.5% [calc: (4.85-4.31)/4.31; F6, F7].",
    "Sales are 1.13× last year's [calc: 4.85/4.31] [F6][F7].",
    "Sales are up 13% [calc: 4.85B / 4.31B = 1.125] [F6][F7].",
    "Free cash flow was $595M [calc: 905−310=595; F11, F12].",
    "Free cash flow was $595M [calc: 905\u202f‑\u202f310 = 595 using F11 and F12].",
    "Cash was 12% of sales [calc: 905 - 310 = 595; 595M / 4.85B = 0.1227] [F6, F11‑F12].",
    "Revenue was $4,850 million [F6].",
    "Revenue ran from $4.31-4.85 billion [F6–F7].",
    "Growth over two years was 6.1% a year [calc: (4.85/4.31)^(1/2)-1 = 0.0608] [F6][F7].",
])
def test_other_ways_to_write_a_right_sum_pass(text):
    assert kinds(text) == []


@pytest.mark.parametrize("text, kind", [
    ("Sales grew 15.5% [calc: (4.85-4.31)/4.31; F6, F7].", "UNSUPPORTED"),  # the sum gives 12.5%
    ("Sales grew [F6, F7; calc: (4.85 - 4.31) / 4.31 = 0.155].", "BAD_CALC"),
    ("Sales grew [calc: (4.95-4.31)/4.31; F6, F7].", "UNSUPPORTED"),  # 4.95 is not on the sheet
    ("The ratio is [calc: 4.85 / 905 = 0.0054; F6, F11].", "BAD_CALC"),  # billions over millions
    ("Free cash flow was $595B [calc: 905 - 310 = 595; F11, F12].", "UNSUPPORTED"),
    ("Growth [calc: 9 ** 9 ** 9 = 1].", "BAD_CALC"),
    ("Backlog is strong [F6-F99].", "UNKNOWN_FACT"),
    ("Growth [calc: soon].", None),
])
def test_other_ways_to_write_a_wrong_sum_are_flagged(text, kind):
    assert set(kinds(text)) == ({kind} if kind else set())


def test_growth_implied_by_a_ratio_counts_only_beside_the_sum():
    assert kinds("Up 13% [calc: 4.85B / 4.31B = 1.125] [F6][F7].", "It rose 13%.") == ["UNSUPPORTED"]


@pytest.mark.parametrize("text, kind", [
    ("Revenue was $5.2B [F6].", "UNSUPPORTED"),
    ("Margins hit 28.9% [F14].", "UNSUPPORTED"),  # 28.9 is a multiple, not a percentage
    ("Revenue was $4.85B [F7].", "MISCITED"),
    ("Revenue was $4.85B.", "UNCITED"),
    ("Backlog is strong [F99].", "UNKNOWN_FACT"),
    ("Growth [calc: 4.85B / 4.31B = 1.35].", "BAD_CALC"),
    ("Growth [calc: 9.99B / 4.31B = 2.318].", "UNSUPPORTED"),
    ("Growth [calc: __import__('os') = 1].", "BAD_CALC"),
])
def test_bad_numbers_are_flagged(text, kind):
    assert kinds(text) == [kind]


def test_a_checked_sum_can_be_quoted_later_but_a_wrong_one_cannot():
    assert kinds("Growth [calc: 4.85B / 4.31B = 1.125].", "That 1.125 ratio is real.") == []
    assert kinds("Growth [calc: 4.85B / 4.31B = 1.35].", "That 1.35 ratio is real.") == ["BAD_CALC", "UNSUPPORTED"]


def test_annual_picks_full_years_newest_tag_and_restated_value():
    def row(start, end, val, filed, form="10-K"):
        return {"start": start, "end": end, "val": val, "filed": filed, "form": form}
    facts = {"facts": {"us-gaap": {
        "Old": {"units": {"USD": [row("2017-01-01", "2017-12-31", 1, "2018-02-01")]}},
        "New": {"units": {"USD": [
            row("2024-01-01", "2024-12-31", 10, "2025-02-01"), row("2024-01-01", "2024-12-31", 11, "2026-02-01"),
            row("2025-01-01", "2025-12-31", 12, "2026-02-01"), row("2025-10-01", "2025-12-31", 3, "2026-02-01"),
            row("2025-01-01", "2025-12-31", 99, "2026-05-01", "10-Q")]}}}}}
    assert factsheet.annual(facts, ["Old", "New"]) == [("2025-12-31", 12), ("2024-12-31", 11)]


def test_valuation_stands_in_when_yahoo_gives_no_ratios():
    sec = [("Shares outstanding", 100, "", "", ""), ("Revenue, year to 2025-12-31", 500, "", "", ""),
           ("Revenue, year to 2024-12-31", 1, "", "", ""), ("Net income, year to 2025-12-31", -5, "", "", "")]
    assert [(label, v) for label, v, *_ in factsheet.valuation(10, sec, "2026-01-01")] == [
        ("Market value (price x shares outstanding)", 1000), ("Market value / last full-year sales", 2)]


def test_headlines_must_name_the_company():
    assert factsheet.about("Why Wedbush Is Bullish on Apple Stock", "AAPL", "Apple Inc.")
    assert factsheet.about("PANW, AAPL in focus", "AAPL", "Apple Inc.")
    assert not factsheet.about("Mizuho Sends a Wake-Up Call to Nvidia", "AAPL", "Apple Inc.")


def test_price_facts():
    closes = pd.Series([100.0] * 200 + [150.0] * 50 + [120.0] * 50)
    got = {label: v for label, v, _ in factsheet.price_facts(closes, "X")}
    assert got["X 12-month total return"] == pytest.approx(20)
    assert got["X 3-month total return"] == pytest.approx(-20)
    assert got["X largest fall from a peak, past year"] == pytest.approx(-20)


def test_add_months_clamps_to_month_end():
    assert debate.add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)
    assert debate.add_months(date(2026, 12, 30), 12) == date(2027, 12, 30)


@pytest.mark.parametrize("p, word, conf", [(0.7, "BEATS the benchmark", 0.7), (0.3, "LAGS the benchmark", 0.7), (0.5, "NO EDGE", 0.5)])
def test_call(p, word, conf):
    assert debate.call({"prob_beats_12m": p}) == (word, pytest.approx(conf))


RANGE = "\nPrice range, next 12 months: low $70, high $110"


def test_full_debate_through_the_real_sdk_against_a_stub_server():
    requests = []
    score = {"evidence": 6, "logic": 7, "accuracy": 8, "comment": "Fine | good"}
    verdict = {**{r: score for r in ("bull", "bear", "quant", "skeptic")}, "prob_beats_3m": 0.45, "prob_beats_6m": 0.5,
               "prob_beats_12m": 0.6, "reasoning": "Because.", "would_change_my_mind": "A new CFO."}

    class Stub(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            requests.append(body)
            judge = "format" in body["output_config"]
            text = json.dumps(verdict) if judge else "Revenue was $5.2B [F6]." + RANGE * ("Price range" in body["messages"][0]["content"])
            data = json.dumps({"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                               "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
                               "usage": {"input_tokens": 1000, "output_tokens": 100}}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    claude = debate.Claude(anthropic.Anthropic(api_key="test", base_url=f"http://127.0.0.1:{server.server_port}"))
    speeches, v = debate.debate(SHEET, claude, say=lambda *_: None)
    server.shutdown()

    assert len(requests) == 17 and len(speeches) == 16
    openings, rebuttal, judge = requests[:4], requests[4], requests[-1]
    assert all("so far" not in r["messages"][0]["content"] for r in openings)
    assert len({r["system"][1]["text"] for r in openings}) == 4
    assert rebuttal["messages"][0]["content"].count("<speech") == 4
    assert judge["messages"][0]["content"].count("UNSUPPORTED $5.2B") == 16
    page = debate.transcript({**debate.new_state(SHEET, "m"), "speeches": speeches, "verdict": v})
    assert "BEATS the benchmark, 60% confidence" in page and "invented" in page and "Fine / good" in page
    assert claude.cost() == pytest.approx(17 * (1000 * 4 + 100 * 20) / 1e6)


class FakeProvider:
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(handler):
                body = json.loads(handler.rfile.read(int(handler.headers["content-length"])))
                self.requests.append((handler.path, handler.headers["authorization"], body))
                text, reason = self.answers.pop(0)
                data = json.dumps({"id": "1", "object": "chat.completion", "created": 1, "model": body["model"], "choices": [
                    {"index": 0, "finish_reason": reason, "message": {"role": "assistant", "content": text}}]}).encode()
                handler.send_response(200)
                handler.send_header("content-type", "application/json")
                handler.send_header("content-length", str(len(data)))
                handler.end_headers()
                handler.wfile.write(data)

            def log_message(handler, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.env = {"DEBATE_BASE_URL": f"http://127.0.0.1:{self.server.server_port}/v1",
                    "DEBATE_MODEL": "other-model", "DEBATE_API_KEY": "other-key"}


SCORE = {"evidence": 6, "logic": 7, "accuracy": 8, "comment": "Fine"}
VERDICT = json.dumps({**{r: SCORE for r in ("bull", "bear", "quant", "skeptic")}, "prob_beats_3m": 0.45, "prob_beats_6m": 0.5,
                      "prob_beats_12m": 0.6, "reasoning": "Because.", "would_change_my_mind": "A new CFO."})


def test_full_debate_on_another_provider():
    fake = FakeProvider(*[("<think>hmm</think>Revenue was $4.85B [F6].", "stop")] * 12, *[("Revenue was $4.85B [F6]." + RANGE, "stop")] * 4,
                        ("not json", "stop"), (f"```json\n{VERDICT}\n```", "stop"))
    llm = debate.connect(fake.env)
    speeches, v = debate.debate(SHEET, llm, say=lambda *_: None)
    fake.server.shutdown()
    assert len(fake.requests) == 18  # 16 speeches, and the judge asked twice
    assert {(path, auth, body["model"]) for path, auth, body in fake.requests} == {
        ("/v1/chat/completions", "Bearer other-key", "other-model")}
    assert "You are the BULL" in "".join(b["messages"][0]["content"] for _, _, b in fake.requests[:4])
    assert speeches[0]["text"] == "Revenue was $4.85B [F6]."
    assert v["prob_beats_12m"] == 0.6 and llm.cost() is None


@pytest.mark.parametrize("answers, message", [
    ([("cut off", "length")], "length"), ([("nope", "stop")] * 2, "valid verdict")])
def test_unusable_answers_from_another_provider_stop_the_debate(answers, message):
    fake = FakeProvider(*answers)
    with pytest.raises(RuntimeError, match=message):
        debate.connect(fake.env).ask("system", "text", "high", debate.Verdict)
    fake.server.shutdown()


def test_settings(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    assert debate.connect({}).model == models.DEFAULT_MODEL
    assert debate.connect({"DEBATE_MODEL": "claude-other"}).model == "claude-other"
    for bad in ({"DEBATE_API_KEY": "k"}, {"DEBATE_BASE_URL": "http://x"}, {"DEBATE_BASE_URL": "http://x", "DEBATE_MODEL": "m"}):
        with pytest.raises(RuntimeError):
            debate.connect(bad)
