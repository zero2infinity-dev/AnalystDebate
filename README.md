# AI Analyst Debate Club

Four Claude agents (bull, bear, quant, skeptic) argue one stock over four rounds. A fifth scores them and forecasts
whether the stock will beat SPY over 3, 6 and 12 months. Every number is checked against a fact sheet by plain code.

## Set up

    python3 -m venv .venv && . .venv/bin/activate
    pip install -r requirements.txt
    ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
    export SEC_CONTACT=you@example.com   # sent to the SEC, which refuses anonymous clients

## Run

    python debate.py sheets/demo.json     # invented company, no market data needed
    python debate.py AAPL --fetch-only    # just the fact sheet, to read or edit first
    python debate.py AAPL                 # the whole thing
    python -m pytest                      # no API calls

Each debate is 17 Claude calls. The cost is printed at the end.

## What you get

- `runs/<ticker>-<time>/transcript.md`: the page to publish. `debate.json` beside it has everything as data.
- `verdicts.jsonl`: one line per real debate, with both starting prices, the forecasts and the dates to check them. Keep this file safe.

## Where to change things

- `prompts.py`: the characters, house rules, rounds and judge.
- `factsheet.py`: what goes on the sheet.
- `factcheck.py`: number checks. Flags: `UNSUPPORTED`, `MISCITED`, `UNCITED`, `BAD_CALC`, `UNKNOWN_FACT`.
- `debate.py`: the running order, the transcript, the model.

## Limits

- The checker reads numbers only. It cannot tell "rose" from "fell", or spot a false claim with no figure in it; the judge is told to.
- Filings are listed by type and date. Their text is not read yet.
- US-dollar listings only. Banks and foreign filers may have gaps in the SEC accounts.
- Yahoo sometimes refuses requests. The sheet is then built from what is left, with a warning.
- Uses Claude Opus 5.6, which needs 30-day data retention on your API account.
