import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))
import debate  # noqa: E402
import page  # noqa: E402
from factcheck import Checker  # noqa: E402
from test_runs import SHEET, answer  # noqa: E402

EVIL = '<script>alert(1)</script><img src=x onerror="alert(2)">'


def state(text="Revenue was $4.85B [F6].", sheet=SHEET, **changes):
    checker = Checker(sheet["facts"])
    speeches = [{"round": r, "speaker": role, "text": text, "flags": checker.check(text)} for r, _ in debate.ROUNDS for role in debate.ROLES]
    return {**debate.new_state(sheet, "m"), "speeches": speeches, "verdict": answer(debate.Verdict).model_dump(), **changes}


def html(s):
    return page.render(s, debate.call(s["verdict"])[0], debate.MONTHS, debate.ROLES)


def test_the_page_stands_alone_and_leads_with_the_verdict():
    out = html(state())
    assert "likely to beat SPY</h1>" in out and "This is not investment advice" in out and "are invented" in out
    assert not re.search(r'(src|href)="(?!#)', out)  # nothing is loaded from elsewhere
    assert out.count("<details open>") == 1 and out.count("<details") == 4
    assert out.count('href="#F6"') == 16 and 'id="F6" data-say="Revenue, year to 2026-09-30: $4.85B' in out


def test_text_from_outside_cannot_run_as_code():
    facts = [*SHEET["facts"], {"id": "F28", "label": "Headline", "value": EVIL, "unit": "", "source": EVIL, "as_of": "2026-12-29", "url": "javascript:alert(3)"}]
    sheet = {**SHEET, "facts": facts, "name": EVIL, "ticker": EVIL, "missing": [EVIL]}
    verdict = answer(debate.UpdateVerdict, reasoning=EVIL, would_change_my_mind=EVIL, trigger_note=EVIL,
                     bull={"evidence": 1, "logic": 1, "accuracy": 1, "comment": EVIL}).model_dump()
    out = html(state(EVIL + " costs $9.9B [F6].", sheet, verdict=verdict, model=EVIL,
                     previous={"as_of": EVIL, "trigger": EVIL, "changes": [EVIL], "forecast": verdict, "run": EVIL},
                     follow_ups=[{"question": EVIL, "speaker": "Bull", "text": EVIL, "flags": [{"kind": "UNSUPPORTED", "detail": EVIL}]}]))
    assert out.count("<script") == 1 and "<img" not in out and "javascript:" not in out
    assert out.count("&lt;script&gt;") > 20


def test_a_flag_sits_with_its_sentence():
    text = "Sales grew [F6]. Revenue was $5.2B [F6]. All is well.\n\nGrowth [calc: 4.85B / 4.31B = 1.35] is fast."
    out = page.speech(text, Checker(SHEET["facts"]).check(text), {"F6"})
    first, second = out.split("</p>\n")
    assert '<mark>Revenue was $5.2B [<a class="fact" href="#F6">F6</a>].</mark><span class="flag">Fact check: unsupported. $5.2B: not on the sheet</span> All is well.' in first
    assert re.search(r'<mark><span class="calc">\[calc: 4\.85B / 4\.31B = 1\.35\]</span></mark><span class="flag">Fact check: bad calc', second)


@pytest.mark.parametrize("text", ["Revenue was $5.2B [F6]. Cash is $1B. Fine.", "One.\n\nTwo is $5.2B.\nThree [calc: 1 / 0 = 3] and $7.7B.", ""])
def test_no_words_are_lost(text):
    out = page.speech(text, Checker(SHEET["facts"]).check(text), {"F6"})
    plain = re.sub(r"<[^>]+>", " ", re.sub(r'<span class="flag">.*?</span>', "", out))
    assert re.sub(r"\s", "", plain) == re.sub(r"\s", "", text)


def test_flags_from_older_debates_are_still_shown():
    assert "$5.2B: not on" in page.speech("Revenue was $5.2B.", [{"kind": "UNSUPPORTED", "detail": "$5.2B: not on the sheet"}], set())


def test_a_sum_with_facts_in_its_bracket_is_set_as_a_sum():
    out = page._inline("Up 12.5% [F6, F7; calc: 4.85 / 4.31 = 1.125].", {"F6"})
    assert '<span class="calc">[<a class="fact" href="#F6">F6</a>, F7; calc: 4.85 / 4.31 = 1.125]</span>.' in out
