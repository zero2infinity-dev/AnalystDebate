# AI Analyst Debate Club

Four Claude agents (bull, bear, quant, skeptic) argue one stock over four rounds. A fifth scores them and forecasts
whether the stock will beat SPY over 3, 6 and 12 months. Every number is checked against a fact sheet by plain code.

## Set up

Needs Python 3.10 or newer (`python3 --version`). From this folder:

    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt

Then sign in with `ant auth login` ([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)), or set an API key:

    export ANTHROPIC_API_KEY=your-key

The SEC refuses anonymous clients, so give it a contact address:

    export SEC_CONTACT=you@example.com

In a new terminal window, activate the environment and set the variables again. The app does not read a `.env` file.

## Run

    python debate.py sheets/demo.json     # invented company, no market data needed
    python debate.py AAPL --fetch-only    # just the fact sheet, to read or edit first
    python debate.py AAPL                 # the whole thing
    python -m pytest                      # no API calls

Each debate is up to 19 model calls: one to pick quotes from filings, 16 speeches, the judge, and one forecast made from the
fact sheet alone, to compare with. `--no-baseline` skips that last one. `--judges 3` asks three judges, averages their forecasts and shows how far apart they were.

## Debate a watchlist

    python debate.py AAPL MSFT NVDA --budget 5

The budget covers the whole list. If one stock fails, the others still run. The list ends with a table ranked by the 12-month
forecast, saved as `runs/watchlist-<time>.md`, with the `--resume` command for anything unfinished.

## Come back to a stock

    python debate.py AAPL --update             # a new debate, plus what changed since the last one
    python debate.py --ask <run folder> "Bear, what about the debt?"

An update shows which facts moved, the old and new forecasts, and whether the thing that would have changed the judge's mind has
happened. The new judge isn't shown the old forecast, so that it can't lean on it.

A question goes to the analyst you name, under the same rules and number checks. It is one model call, and the answer is added to
the end of the transcript. The verdict and the logged forecast stay as they were.

## Check the track record

    python debate.py --score              # no model calls

Run this now and then. It looks up every forecast that has come due, with dividends counted, and prints how often the
forecasts came true, by model and period, and whether the debate beat the fact sheet alone. It also saves the page as
`track-record.md`. The first forecasts come due three months after your first debate.

## Set a budget

Before a debate starts, the app shows what it expects to cost and asks for a budget. Or give one up front:

    python debate.py AAPL --budget 2      # stop before spending more than $2
    python debate.py AAPL --yes           # ask nothing, no limit

- If the budget runs out, the debate stops and what was finished is kept. Carry on with `python debate.py --resume <run folder>`;
  `--budget` then covers only what is still to be spent.
- `--resume` also works after a crash, a lost connection or Ctrl-C. Finished speeches are never paid for twice.
- With Claude, each answer's length is capped so that the run stays inside the budget. Other providers differ on such limits,
  so there the budget is checked before each call, and calls already under way can go over it.
- Prices are known for the current Claude Opus, Sonnet and Fable models. For any other model, set `DEBATE_PRICE_INPUT` and
  `DEBATE_PRICE_OUTPUT`, in dollars per million tokens. The cost shown is worked out from these, so your bill is the final word.

## Choose what goes on the sheet

    python debate.py AAPL --peers MSFT,GOOGL   # compare with up to four companies you choose
    python debate.py AAPL --drop F27,F31       # leave out facts, such as headlines that don't matter
    python debate.py AAPL --no-filings         # skip the quotes from filings

Besides prices, ratios and accounts, the sheet has the next results date, analysts' forecasts and how they have changed, recent
earnings surprises, insider dealing, and the return of the fund that tracks the company's sector.

It also quotes the latest 10-K or 10-Q and the latest results release. The model picks the passages, which is one more call, and
code checks that each one is in the filing word for word and widens it to whole sentences. Each quote links to its filing.

The sheet ends with a list of what could not be found, so that the analysts and the readers both see the gaps.

## Use another model

Set these in the terminal before you run a debate:

    export DEBATE_BASE_URL=https://openrouter.ai/api/v1
    export DEBATE_MODEL=...      # the model ID, exactly as the provider writes it
    export DEBATE_API_KEY=...    # that provider's key; never commit it

This works with providers that offer an OpenAI-style chat completions API:

| Provider | DEBATE_BASE_URL |
|---|---|
| OpenAI | `https://api.openai.com/v1` |
| OpenRouter | `https://openrouter.ai/api/v1` |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` |
| Ollama, on your computer | `http://localhost:11434/v1` (any text works as the key) |

To go back to Claude, `unset DEBATE_BASE_URL DEBATE_MODEL DEBATE_API_KEY`. To use a different Claude model, set only `DEBATE_MODEL`;
the key is still `ANTHROPIC_API_KEY`. The model must accept the effort setting.

All five agents use the same model, and each verdict is logged with its name. Compare track records per model.

## What you get

- `runs/<ticker>-<time>/transcript.html`: the page to publish. One file that needs nothing else, works on a phone, and shows the fact
  behind each ID when you tap it. Fact-check flags sit beside the sentence they are about.
- `transcript.md` beside it is the same debate as Markdown, and `debate.json` has everything as data.
- `verdicts.jsonl`: one line per real debate, with both starting prices, the forecasts and the dates to check them. Keep this file safe.
- `results.jsonl`: what happened, one line per scored forecast.

## Where to change things

- `prompts.py`: the characters, house rules, rounds, judge and follow-up questions.
- `factsheet.py`: what goes on the sheet.
- `filings.py`: what is read from filings, and how quotes are picked and checked.
- `factcheck.py`: number checks. Flags: `UNSUPPORTED`, `MISCITED`, `UNCITED`, `BAD_CALC`, `UNKNOWN_FACT`.
- `debate.py`: the commands, the running order, the transcript, saving and resuming.
- `score.py`: scoring past forecasts.
- `page.py`: the web page.
- `models.py`: the providers, prices and budget.

## Limits

- The checker reads numbers only. It cannot tell "rose" from "fell", or spot a false claim with no figure in it; the judge is told to.
- Only the most telling paragraphs of two filings are read, about 30,000 characters of each. Tables are skipped. Other filings are listed by type and date.
- US-dollar listings only. Banks and foreign filers may have gaps in the SEC accounts.
- Yahoo sometimes refuses requests. The sheet is then built from what is left, with a warning.
- The default model is Claude Opus 5.6, which needs 30-day data retention on your API account.
