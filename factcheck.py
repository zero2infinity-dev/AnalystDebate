"""Checks every number in a speech against the fact sheet. Plain code, no model.

It cannot see a wrong direction ("rose" for "fell"), a wrong period, or a false claim with no number: the judge covers those.
Bare whole numbers up to 12 ("two of the 3 points") and bare years are not checked.
"""
import ast
import operator
import re
from typing import NamedTuple

NUM = re.compile(
    r"(?<![\w.])(?P<cur>[$€£])?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<suf>\s?(?:(?i:trillion|billion|million|thousand|bn|tn)|[TBMK])\b)?"
    r"(?P<pct>\s?%|\s(?i:percent)\b)?(?P<x>x\b)?"
)
CALC = re.compile(r"\[calc:\s*([^=\]]+)=\s*([^\]]+)\]", re.I)
CITE = re.compile(r"\bF\d+\b")
SCALE = {"t": 1e12, "tn": 1e12, "trillion": 1e12, "b": 1e9, "bn": 1e9, "billion": 1e9,
         "m": 1e6, "million": 1e6, "k": 1e3, "thousand": 1e3}
CONSTANTS = {100, 252, 365}  # allowed in sums without a source
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


class Num(NamedTuple):
    value: float
    tol: float  # half of the last digit written
    pct: bool
    bare: bool
    text: str


def parse(m):
    raw = m["num"].replace(",", "")
    scale = SCALE[m["suf"].strip().lower()] if m["suf"] else 1
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    bare = not (m["cur"] or m["suf"] or m["pct"] or m["x"] or decimals)
    return Num(float(raw) * scale, 0.5 * 10**-decimals * scale, bool(m["pct"]), bare, m[0].strip())


def numbers(text):
    return [parse(m) for m in NUM.finditer(text)]


def trivial(n):
    return n.bare and (n.value <= 12 or 1900 <= n.value <= 2100)


def matches(n, known):
    """known: (value, is_percent) pairs. Signs are ignored: 'fell 12%' matches -12."""
    return any(abs(n.value - abs(v)) <= n.tol * 1.001 + 1e-9 and (pct or not n.pct) for v, pct in known)


def evaluate(expr):
    """Arithmetic only: numbers, + - * / and brackets."""
    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            return OPS[type(node.op)](walk(node.left), walk(node.right))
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
                self.facts[f["id"]] = {(f["value"], f["unit"] == "%")}
            else:
                self.facts[f["id"]] = {(n.value, n.pct) for n in numbers(f["value"])}
            # Numbers in labels ("200-day average") and dates need no citation.
            self.free |= {(n.value, n.pct) for n in numbers(f["label"])}
            self.free |= {(int(p), False) for p in re.findall(r"\d+", f["as_of"] or "")}
        self.sheet = set().union(*self.facts.values()) if self.facts else set()
        self.sums = set()

    def _calc(self, m, flags):
        expr, shown = m[1], m[2].strip().lstrip("~≈ ")
        for a, b in (("×", "*"), ("−", "-"), ("–", "-"), ("÷", "/")):
            expr = expr.replace(a, b)
        bad = [n.text for n in numbers(expr) if not trivial(n) and n.value not in CONSTANTS
               and not matches(n, self.sheet | self.sums | self.free)]
        if bad:
            flags.append(("UNSUPPORTED", f"{m[0]}: {', '.join(bad)} not on the sheet", m.span()))
        try:
            result = evaluate(NUM.sub(lambda n: repr(parse(n).value), expr))
            shown_num = numbers(shown)[0]
        except (ValueError, SyntaxError, ZeroDivisionError, IndexError):
            flags.append(("BAD_CALC", f"{m[0]}: could not be checked", m.span()))
            return
        options = [result, result * 100] if shown_num.pct else [result]
        if not any(abs(shown_num.value - abs(r)) <= shown_num.tol * 1.02 + 1e-9 for r in options):
            flags.append(("BAD_CALC", f"{m[0]}: works out to {result:,.4g}", m.span()))
        elif not bad:
            self.sums.add((shown_num.value, shown_num.pct))

    def check(self, speech):
        """Returns [{kind, detail, span}]; the span is where in the speech the sentence or sum is."""
        flags = []

        def blank(m):
            self._calc(m, flags)
            return " " * len(m[0])  # the same length, so that positions still match the speech

        text, start = CALC.sub(blank, speech), 0
        for gap in [*re.finditer(r"(?<=[.!?])\s+|\n+", text), None]:
            end = gap.start() if gap else len(text)
            self._sentence(text[start:end], (start, end), flags)
            start = gap.end() if gap else end
        first = {}
        for kind, detail, span in flags:
            first.setdefault((kind, detail), span)
        return [{"kind": k, "detail": d, "span": list(span)} for (k, d), span in first.items()]

    def _sentence(self, sentence, span, flags):
        cited = CITE.findall(sentence)
        flags += [("UNKNOWN_FACT", f"{c} is not on the sheet", span) for c in cited if c not in self.facts]
        under_cite = set().union(*(self.facts.get(c, set()) for c in cited))
        for n in numbers(sentence):
            if trivial(n) or matches(n, under_cite | self.sums | self.free):
                continue
            if not matches(n, self.sheet):
                flags.append(("UNSUPPORTED", f"{n.text}: not on the sheet", span))
            elif cited:
                flags.append(("MISCITED", f"{n.text}: on the sheet, but not under {', '.join(cited)}", span))
            else:
                flags.append(("UNCITED", f"{n.text}: on the sheet, but no fact cited", span))
