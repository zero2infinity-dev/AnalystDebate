"""The low and high price each analyst expects over the next 12 months, taken from their closing statements."""
import re

from pydantic import BaseModel, Field, model_validator

NUMBER = r"\$?\s?(\d[\d,]*(?:\.\d+)?)"
LINE = re.compile(rf"[ \t>*_#-]*Price range\b(?:(?!Price range).){{0,80}}?\blow\b\D{{0,20}}?{NUMBER}(?:(?!Price range).){{0,120}}?\bhigh\b\D{{0,20}}?{NUMBER}[^\n]*",
                  re.I | re.S)


class PriceRange(BaseModel):
    low: float = Field(gt=0, description="Lowest price you expect over the next 12 months, in dollars a share: where you would buy")
    high: float = Field(gt=0, description="Highest price you expect over the next 12 months, in dollars a share: where you would sell")

    @model_validator(mode="after")
    def in_order(self):
        if self.low >= self.high:
            raise ValueError("low must be below high")
        return self


def sensible(low, high, price):
    """False for a mix-up such as a market value given as a price."""
    return price / 20 <= low < high <= price * 20


def take(text, price):
    """Splits a closing statement into (what was said, {"low", "high"}), or (text, None) if it has no usable range."""
    found = list(LINE.finditer(text))
    if not found:
        return text, None
    m = found[-1]
    low, high = (float(n.replace(",", "")) for n in m.groups())
    rest = f"{text[:m.start()].rstrip()}\n\n{text[m.end():].strip()}".strip()
    return (rest, {"low": low, "high": high}) if rest and sensible(low, high, price) else (text, None)


def line(r):
    return f"Price range, next 12 months: low ${r['low']:,.2f}, high ${r['high']:,.2f}"


def ranges(state):
    """{analyst: {"low", "high"}} for those who gave one. Empty for debates from before this was asked."""
    return {s["speaker"]: s["range"] for s in state["speeches"] if s.get("range")}


def average(state):
    found = list(ranges(state).values())
    return {k: sum(r[k] for r in found) / len(found) for k in ("low", "high")} if found else None


def against(value, price):
    """How far from the share price: -12%."""
    return f"{value / price - 1:+.0%}"


def rows(state):
    """(who, low, high) in words, with the average last."""
    price, found = state["sheet"]["price"], ranges(state)
    if len(found) > 1:
        found["Average"] = average(state)
    return [(who, *(f"${r[k]:,.2f} ({against(r[k], price)})" for k in ("low", "high"))) for who, r in found.items()]


HEADS = ("Analyst", "Low, to buy at", "High, to sell at")


def intro(state):
    return (f"The lowest and highest price each analyst expects over the next 12 months, against ${state['sheet']['price']:,.2f} on "
            f"{state['sheet']['as_of']}. These are opinions, so they were not fact-checked.")
