"""Talks to the model, keeps count of what it costs, and stops at the budget."""
import json
import os
import re
import threading

import anthropic
import openai
from pydantic import ValidationError

DEFAULT_MODEL = "claude-opus-5-6"


def _prices(input, output, cache_read):
    return {"input": input, "cache_write": input * 1.25, "cache_read": cache_read, "output": output}


# $ per million tokens. For any other model, set DEBATE_PRICE_INPUT and DEBATE_PRICE_OUTPUT.
PRICES = {
    "claude-opus-5-6": _prices(4, 20, 0.20),
    "claude-opus-5-5": _prices(4, 20, 0.20),
    "claude-sonnet-5-6": _prices(2, 10, 0.10),
    "claude-sonnet-5-5": _prices(2, 10, 0.10),
    "claude-fable-5-2": _prices(8, 40, 0.20),
}
NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
MAX_TOKENS = 16000  # the longest answer allowed, thinking included
# The shortest limit worth sending. Below this an answer may be cut off, which costs money and gives nothing.
MIN_TOKENS = {"medium": 4000, "high": 6000}
CHARS_PER_TOKEN = 2.5  # cautious: ordinary English is nearer 4, but the sheet is mostly figures
FALLBACK_MARKUP = 1.25  # a declined call can be retried on an older model that costs up to a quarter more


class BudgetReached(RuntimeError):
    pass


class Meter:
    """Adds up the cost of every call. `limit` is the most the run may spend, in dollars, or None."""

    def __init__(self, model, prices):
        self.model, self.prices, self.limit, self.spent = model, prices, None, 0.0
        self._lock = threading.Lock()

    def cost(self):
        """Dollars, or None when we have no prices for the model."""
        return self.spent if self.prices else None

    def charge(self, dollars):
        with self._lock:
            self.spent += dollars

    def share(self, calls=1):
        """What each of `calls` calls made at the same time may spend, or None for no limit."""
        return None if self.limit is None else max(0.0, self.limit - self.spent) / calls

    def at_once(self, calls, chars, effort):
        """How many of these calls to make together. Fewer when money is short, so that more of the budget can be used."""
        for n in range(calls, 1, -1):
            try:
                self.max_tokens(chars, effort, self.share(n))
                return n
            except BudgetReached:
                pass
        return 1

    def max_tokens(self, chars, effort, allowance):
        """The longest answer the allowance pays for. Stops the run if that is too short to be useful."""
        if allowance is None:
            return MAX_TOKENS
        left = allowance / FALLBACK_MARKUP - chars / CHARS_PER_TOKEN * self.prices["cache_write"] / 1e6
        tokens = int(left / self.prices["output"] * 1e6) if self.prices["output"] else MAX_TOKENS
        if tokens < MIN_TOKENS[effort]:
            raise BudgetReached(f"Stopped at the budget: ${self.spent:.2f} of ${self.limit:.2f} spent, "
                                "and the next call might not fit in the rest.")
        return min(MAX_TOKENS, tokens)


def _length(system, text, schema):
    if not isinstance(system, str):
        system = "".join(block["text"] for block in system)
    return len(system) + len(text) + (len(json.dumps(schema.model_json_schema())) if schema else 0)


class Claude(Meter):
    def __init__(self, client=None, model=DEFAULT_MODEL, prices=None):
        super().__init__(model, prices or PRICES.get(model))
        self.client = client or anthropic.Anthropic()

    def _price(self, usage, served_by):
        p = self.prices
        total = sum((getattr(usage, field) or 0) * p[price] for field, price in (
            ("input_tokens", "input"), ("cache_creation_input_tokens", "cache_write"),
            ("cache_read_input_tokens", "cache_read"), ("output_tokens", "output"))) / 1e6
        return total * (1 if served_by == self.model else FALLBACK_MARKUP)

    def ask(self, system, text, effort, schema=None, allowance=None):
        chars = _length(system, text, schema)
        for attempt in (1, 2):
            limit = self.max_tokens(chars, effort, allowance)
            args = dict(model=self.model, max_tokens=limit, system=system, messages=[{"role": "user", "content": text}],
                        output_config={"effort": effort},
                        # If a safety filter declines a call, the API retries it on another model.
                        betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            try:
                if schema:
                    r = self.client.beta.messages.parse(**args, output_format=schema)
                else:
                    r = self.client.beta.messages.create(**args)
                spent = self._price(r.usage, r.model) if self.prices else 0
            except ValidationError:
                # The SDK drops the token count with the bad answer, so assume it used everything it could.
                spent = ((chars / CHARS_PER_TOKEN * self.prices["input"] + limit * self.prices["output"]) / 1e6
                         if self.prices else 0)
                r = None
            self.charge(spent)
            if allowance is not None:
                allowance -= spent
            if r and r.stop_reason != "schema_enforcement_failed":
                break
            if attempt == 2:
                raise RuntimeError(f"{self.model} did not return a valid answer, even on a second try.")
        out = r.parsed_output if schema else "".join(b.text for b in r.content if b.type == "text").strip()
        if r.stop_reason == "max_tokens" and limit < MAX_TOKENS:
            raise BudgetReached("Stopped at the budget: what was left did not cover a full answer.")
        if r.stop_reason != "end_turn" or not out:
            raise RuntimeError(f"Claude stopped without a usable answer ({r.stop_reason})")
        return out


class OpenAICompatible(Meter):
    """Any provider with an OpenAI-style chat completions endpoint."""

    def __init__(self, base_url, model, key, prices=None):
        super().__init__(model, prices)
        # Free tiers allow only so many requests a minute, so keep trying for longer than the usual two times.
        self.client = openai.OpenAI(base_url=base_url, api_key=key, max_retries=6)
        # NVIDIA has been reported to cut answers short unless the request says how long they may be.
        self.sends_limit = base_url.rstrip("/") == NVIDIA_URL

    def ask(self, system, text, effort, schema=None, allowance=None):
        # Effort, output limits and enforced schemas differ between providers, so none are sent, but for NVIDIA's limit.
        # The schema goes in the prompt and pydantic checks the answer.
        # Without an output limit the budget can only be checked before each call, not during it.
        chars = _length(system, text, schema)
        if not isinstance(system, str):
            system = "\n\n".join(block["text"] for block in system)
        if schema:
            text += ("\n\nReply with one JSON object and nothing else, matching this JSON schema:\n"
                     + json.dumps(schema.model_json_schema()))
        for attempt in (1, 2):
            limit = self.max_tokens(chars, effort, allowance)
            r = self.client.chat.completions.create(
                **({"max_tokens": limit} if self.sends_limit else {}), model=self.model, messages=[{"role": "system", "content": system}, {"role": "user", "content": text}])
            if not r.choices:
                raise RuntimeError(f"{self.model} returned no answer")
            choice = r.choices[0]
            if self.prices:
                tokens_in = r.usage.prompt_tokens if r.usage else chars / CHARS_PER_TOKEN
                tokens_out = r.usage.completion_tokens if r.usage else len(choice.message.content or "") / CHARS_PER_TOKEN
                spent = (tokens_in * self.prices["input"] + tokens_out * self.prices["output"]) / 1e6
                self.charge(spent)
                if allowance is not None:
                    allowance -= spent
            # Some open models put their reasoning in the answer.
            out = re.sub(r"^\s*<think>.*?</think>", "", choice.message.content or "", flags=re.S).strip()
            if choice.finish_reason == "length" and self.sends_limit and limit < MAX_TOKENS:
                raise BudgetReached("Stopped at the budget: what was left did not cover a full answer.")
            if choice.finish_reason != "stop" or not out:
                raise RuntimeError(f"{self.model} stopped without a usable answer ({choice.finish_reason})")
            if not schema:
                return out
            try:
                return schema.model_validate_json(out[out.find("{"):out.rfind("}") + 1])
            except ValidationError:
                if attempt == 2:
                    raise RuntimeError(f"{self.model} did not return a valid verdict, even on a second try. "
                                       "Try a more capable model.") from None


def custom_prices(env):
    given = [env.get(f"DEBATE_PRICE_{name}") for name in ("INPUT", "OUTPUT")]
    if not any(given):
        return None
    try:
        price_in, price_out = (float(p) for p in given)
    except (TypeError, ValueError):
        price_in = price_out = -1
    if not (0 <= price_in < float("inf") and 0 <= price_out < float("inf")):
        raise RuntimeError("Set both DEBATE_PRICE_INPUT and DEBATE_PRICE_OUTPUT, in dollars per million tokens.")
    # No cache discount is assumed, so the cost shown is never too low.
    return {"input": price_in, "cache_write": price_in * 1.25, "cache_read": price_in, "output": price_out}


def connect(env=os.environ):
    """Claude, unless DEBATE_BASE_URL names another provider."""
    base_url, model, key = (env.get(f"DEBATE_{name}") for name in ("BASE_URL", "MODEL", "API_KEY"))
    prices = custom_prices(env)
    if not base_url:
        if key:
            raise RuntimeError("DEBATE_API_KEY needs DEBATE_BASE_URL. For Claude, set ANTHROPIC_API_KEY instead.")
        return Claude(model=model or DEFAULT_MODEL, prices=prices)
    if not model or not key:
        raise RuntimeError("DEBATE_BASE_URL also needs DEBATE_MODEL and DEBATE_API_KEY. See 'Use another model' in README.md.")
    return OpenAICompatible(base_url, model, key, prices)
