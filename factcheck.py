"""Checks every number in a speech against the fact sheet. Plain code, no model.

It cannot see a wrong direction ("rose" for "fell"), a wrong period, or a false claim with no number: the judge covers those.
Bare whole numbers up to 12 ("two of the 3 points") and bare years are not checked.
Models write sums in many ways: with or without "= result", with or without "billion", with fact IDs in the same bracket. All are read,
but a figure still has to be on the sheet, or come from a sum that works.
"""
import ast
import itertools
import math
import operator
import re
from typing import NamedTuple

from factsheet import show

NUM = re.compile(
    r"(?<![\w.])(?P<cur>[$€£])?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<suf>\s?(?:(?i:trillion|billion|million|thousand|bn|tn)|[TBMKk])\b)?"
    r"(?P<pct>\s?%|\s(?i:percent)\b)?(?P<x>x\b)?"
)
# Look-alike characters, each swapped for one plain character so that positions still match the speech.
PLAIN = str.maketrans({**dict.fromkeys("‐‑‒–−", "-"), **dict.fromkeys("\u00a0\u2007\u2009\u202f", " "), "×": "x", "÷": "/", "≈": "~"})
CALC = re.compile(r"\[[^\[\]]*\bcalc:[^\[\]]*\]", re.I)  # the whole bracket, which can hold several sums and some fact IDs
CITE = re.compile(r"\bF(\d+)(?:\s?-\s?F(\d+))?\b")
# In a sum: everything from the first fact ID or word on is a note ("using F4 and F9"), not arithmetic.
NOTE = re.compile(r"[\s,(]*(?:\bF\d+\b|\b(?:using|from|where|with|via|per|based|inputs?|for|of|in|as)\b).*", re.I | re.S)
SCALE = {"t": 1e12, "tn": 1e12, "trillion": 1e12, "b": 1e9, "bn": 1e9, "billion": 1e9,
         "m": 1e6, "million": 1e6, "k": 1e3, "thousand": 1e3}
CONSTANTS = {100, 252, 365}  # allowed in sums without a source
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
UNITS = (1, 1e3, 1e6, 1e9, 1e12)  # what a sum may have left out: "42.26 - 7.33" for $42.26B and $7.33B


class Num(NamedTuple):
    value: float
    tol: float  # half of the last digit written
    pct: bool
    bare: bool
    text: str
    unit: bool  # written with "billion", "M" and so on


def parse(m):
    raw = m["num"].replace(",", "")
    scale = SCALE[m["suf"].strip().lower()] if m["suf"] else 1
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    bare = not (m["cur"] or m["suf"] or m["pct"] or m["x"] or decimals)
    return Num(float(raw) * scale, 0.5 * 10**-decimals * scale, bool(m["pct"]), bare, m[0].strip(), bool(m["suf"]))


def numbers(text):
    found = list(NUM.finditer(text))
    out = [parse(m) for m in found]
    for i, (a, b) in enumerate(zip(found, found[1:])):
        # "$46.25-46.40 billion" and "11-12%": the first number shares the unit of the second.
        if text[a.end():b.start()].strip() == "-" and not (a["suf"] or a["pct"] or a["x"]) and (b["suf"] or b["pct"]):
            scale = SCALE[b["suf"].strip().lower()] if b["suf"] else 1
            out[i] = out[i]._replace(value=out[i].value * scale, tol=out[i].tol * scale, pct=bool(b["pct"]), bare=False, unit=bool(b["suf"]))
    return out


def cites(text):
    """Fact IDs in the text, with "F33-F36" spelled out."""
    out = []
    for m in CITE.finditer(text):
        first, last = int(m[1]), int(m[2] or m[1])
        out += [f"F{i}" for i in range(first, last + 1)] if first <= last < first + 50 else [f"F{first}", f"F{last}"]
    return out


def trivial(n):
    return n.bare and (n.value <= 12 or 1900 <= n.value <= 2100) or n.text in ("3M", "6M", "12M")  # months, as in "6M return"


def matches(n, known):
    """known: (value, is_percent) pairs. Signs are ignored: 'fell 12%' matches -12."""
    return any(abs(n.value - abs(v)) <= n.tol * 1.001 + 1e-9 and (pct or not n.pct) for v, pct in known)


def evaluate(expr):
    """Arithmetic only: numbers, + - * /, brackets, and small powers for yearly growth rates."""
    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            return OPS[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            base, power = walk(node.left), walk(node.right)
            if base > 0 and abs(power) <= 10 and abs(math.log(base) * power) < 100:
                return base ** power
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -walk(node.operand)
        raise ValueError("not plain arithmetic")
    return walk(ast.parse(expr.strip(), mode="eval"))


class Checker:
    """Feed it speeches in order: sums that check out may be quoted later."""

    def __init__(self, facts):
        self.facts, self.free = {}, set()
        for f in facts:
            if isinstance(f["value"], (int, float)):
                # As stored, and as the agents see it: 1,180,731,000 is shown to them as $1.18B, so "1,180 million" is a fair quote.
                self.facts[f["id"]] = {(f["value"], f["unit"] == "%")} | {(n.value, n.pct) for n in numbers(show(f["value"], f["unit"]))}
            else:
                self.facts[f["id"]] = {(n.value, n.pct) for n in numbers(f["value"])}
            # Numbers in labels ("200-day average") and dates need no citation.
            self.free |= {(n.value, n.pct) for n in numbers(f["label"])}
            self.free |= {(int(p), False) for p in re.findall(r"\d+", f["as_of"] or "")}
        self.sheet = set().union(*self.facts.values()) if self.facts else set()
        self.sums = set()
        self.near = []  # (place, value, is_percent): what a sum lets only its own sentence say

    def _bracket(self, m, flags):
        """Checks each sum in a bracket such as "[F1, F3; calc: 5 - 3 = 2; 2 / 5 = 0.4]"."""
        for part in re.split(r";|,\s+(?=calc:)|\bvs\b", m[0][1:-1]):
            sum_ = re.sub(r"^.*?\bcalc:", "", part, flags=re.I | re.S)
            sum_ = NOTE.sub("", sum_).strip(" .,~")
            if re.search(r"\d", sum_) and (sum_ != part.strip() or re.search(r"[-+*/^x=]", sum_)):
                self._calc(sum_, m, flags)

    def _calc(self, sum_, m, flags):
        sum_ = re.sub(r"(?<=\d)\s?(?:pp|pts?|points?|percentage points?)\b", "", sum_).replace("~", "=")
        name = m[0] if m[0].lower().startswith("[calc:") and ";" not in m[0] else f"[calc: {sum_}]"
        sides = [side.strip(" ~") for side in re.split(r"=+", re.sub(r"=\s*=", "=", sum_))]
        expr, *shown = sides[1:] if len(sides) > 1 and re.fullmatch(r"[A-Za-z][A-Za-z /-]*", sides[0]) else sides  # "EV = 5 + 3 = 8"
        expr = re.sub(r"\bx(?=\s*[-(\d$€£])|(?<=[\d)])x(?=\s*[(\d$€£])", "*", expr).replace("^", "**")
        found = list(NUM.finditer(expr))
        inputs = [parse(n) for n in found]
        known = self.sheet | self.sums | self.free
        units, bad = [], []  # for each input, the units it may have left out
        for n, at in zip(inputs, found):
            fits = [u for u in UNITS if u == 1 or not (n.unit or n.pct)]
            fits = [u for u in fits if matches(n._replace(value=n.value * u, tol=n.tol * u), known if u == 1 else {k for k in known if abs(k[0]) >= 1000})]
            plain = trivial(n) or n.value in CONSTANTS or re.search(r"\*\*\s*\(?[\d./\s]*$", expr[:at.start()])
            # 0.4873 for 48.73%
            fraction = not (n.unit or n.pct) and n.value < 10 and matches(n._replace(value=n.value * 100, tol=n.tol * 100, pct=True), known)
            if not (fits or plain or fraction):
                bad.append(n.text)
            units.append(fits if fits and not plain else sorted({1, *fits}))
        if bad:
            flags.append(("UNSUPPORTED", f"{name}: {', '.join(bad)} not on the sheet", m.span()))
        try:
            written = evaluate(self._fill(expr, inputs, [1] * len(inputs)))
            ends = [numbers(side)[0] for side in shown]
        except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, IndexError):
            flags.append(("BAD_CALC", f"{name}: could not be checked", m.span()))
            return
        # Every reading of the units. Where the sum left them out evenly, the answer as written is right too.
        readings = {(written, 1)} if bad else set()
        for pick in itertools.islice(itertools.product(*units), 0 if bad else 500):
            left_out = {u for u, n in zip(pick, inputs) if not trivial(n)} - {1}
            try:
                real = evaluate(self._fill(expr, inputs, pick))
            except (ValueError, ZeroDivisionError, OverflowError):
                continue
            readings.add((real, 1))
            if len(left_out) == 1:
                readings.add((written, left_out.pop()))
        good = {(value, unit) for value, unit in readings if all(self._agrees(n, value, expr) for n in ends)}
        if not good:
            flags.append(("BAD_CALC", f"{name}: works out to {written:,.4g}", m.span()))
        elif not bad:
            share = any(n.pct for n in ends + inputs) or any(matches(n._replace(pct=True), known) for n in inputs if not trivial(n))
            for value, unit in good:
                self.sums.add((value, share and "/" not in expr))
                if "/" in expr:
                    self.sums.add((value * 100, True))
                    if not re.search(r"[-+]", expr):
                        self.near.append((m.start(), value * 100 - 100, True))  # "up 207% [calc: 1.34B / 436.77M = 3.07]"
                elif unit > 1:
                    self.sums.add((value * unit, False))
            self.sums |= {(n.value, n.pct) for n in ends} | ({(n.value * 100, True) for n in ends if not n.unit and not n.pct} if "/" in expr else set())
            # The sentence may repeat an input the way the sum has it: "0.974 / 34.64" for $974M and $34.64B.
            self.near += [(m.start(), n.value, False) for n, fits in zip(inputs, units) if 1 not in fits]

    @staticmethod
    def _fill(expr, inputs, units):
        left = iter(zip(inputs, units))

        def fill(_):
            n, unit = next(left)
            return repr(n.value * unit)
        return NUM.sub(fill, expr)

    @staticmethod
    def _agrees(n, value, expr):
        """Is n, the answer shown, the value the sum works out to?"""
        options = [value, value * 100] if n.pct else [value]
        if not n.unit and not n.pct and abs(value) >= 1e5:
            options += [value / u for u in UNITS[1:]]  # "3.27B * 0.03 = 98.1"
        # Let through: a digit cut off instead of rounded (0.501 for 0.5018), under 1% off, and slips in the last digit under 0.25%.
        gaps = [(abs(n.value - abs(v)), abs(v)) for v in options]
        return any(gap <= n.tol * 1.02 + 1e-9 or (gap <= n.tol * 2 and gap <= size * 0.01) or (gap <= n.tol * 6 and gap <= size * 0.0025) for gap, size in gaps)

    def check(self, speech):
        """Returns [{kind, detail, span}]; the span is where in the speech the sentence or sum is."""
        flags, speech, self.near = [], speech.translate(PLAIN), []

        def blank(m):
            self._bracket(m, flags)
            return " " * len(m[0])  # the same length, so that positions still match the speech

        text, start = CALC.sub(blank, speech), 0
        for gap in [*re.finditer(r"(?<=[.!?])\s+|\n+", text), None]:
            end = gap.start() if gap else len(text)
            self._sentence(text[start:end], cites(speech[start:end]), (start, end), flags)
            start = gap.end() if gap else end
        first = {}
        for kind, detail, span in flags:
            first.setdefault((kind, detail), span)
        return [{"kind": k, "detail": d, "span": list(span)} for (k, d), span in first.items()]

    def _sentence(self, sentence, cited, span, flags):
        flags += [("UNKNOWN_FACT", f"{c} is not on the sheet", span) for c in cited if c not in self.facts]
        under_cite = set().union(*(self.facts.get(c, set()) for c in cited))
        under_cite |= {(value, pct) for at, value, pct in self.near if span[0] <= at < span[1]}
        for n in numbers(sentence):
            if trivial(n) or matches(n, under_cite | self.sums | self.free):
                continue
            if not matches(n, self.sheet):
                flags.append(("UNSUPPORTED", f"{n.text}: not on the sheet", span))
            elif cited:
                flags.append(("MISCITED", f"{n.text}: on the sheet, but not under {', '.join(cited)}", span))
            else:
                flags.append(("UNCITED", f"{n.text}: on the sheet, but no fact cited", span))
