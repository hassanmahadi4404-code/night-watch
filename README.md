# Night Watch

Real-time fraud rule engine for the Byte City AI Hackathon (Mission 01).
One HTTP service, two endpoints: `GET /health` and `POST /decide`.

## Run

```bash
python3 server.py            # listens on $PORT (default 8080); Python 3.10+, no dependencies
```

Set `GEMINI_API_KEY` in the environment (or in a local `.env` file, which is git-ignored) to turn on
the LLM rule compiler. Without it the built-in parser is used.

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | Listening port |
| `GEMINI_API_KEY` | – | Enables the Gemini rule compiler |
| `GEMINI_MODELS` | `gemini-3.5-flash-lite,gemini-flash-lite-latest,gemini-3.5-flash` | Models tried in order |
| `COMPILE_BUDGET_S` | `6.0` | Time allowed for compiling one ruleset |
| `LLM_CONCURRENCY` | `2` | Gemini calls allowed at once |
| `LLM_COOLDOWN_S` | `20` | Pause after a rate-limit answer (429) |
| `LATE_COMPILE_S` | `120` | How long to keep retrying in the background when the LLM missed the budget |

## How it works

- `server.py` – HTTP layer and per-night sequencing. Every night (`session_id`) has its own state and lock.
  Events are processed strictly in `seq` order; an event that arrives early waits up to `gap_timeout_ms`
  for the missing ones, then the night moves on and late copies get `409 STALE_SEQ`. Each answer is stored
  under its `seq`, so a duplicate gets exactly the first answer.
- `validate.py` – request validation and the `400` error codes.
- `engine.py` – ledger (available balance, holds, freezes), the decision pipeline, analyst verdicts,
  every feature and built-in fact of the keyword table, and rule evaluation with strict typing.
- `compiler.py` – turns each spoken rule into an exact rule. Gemini gets the rule language and keyword
  table and returns JSON; the fixed outcome words (decision, reason, freeze, stop) are always read
  deterministically, and every number spoken in the text must appear in the compiled rule. If the LLM
  is slow, unavailable or fails that check, a deterministic parser built on the published wording
  conventions is used instead. Compiled rules are cached by text.

## Key engineering decision from the author

Rule text is compiled by **two methods working together: a deterministic parser and the Gemini LLM**.

1. **Gemini first, within 6 seconds.** When a ruleset arrives (`SESSION_START` or `RULES_UPDATE`), Gemini is
   asked to compile it and gets at most 6 seconds (`COMPILE_BUDGET_S`), so the answer stays inside the
   8-second request limit.
2. **Parser if Gemini has not decided in time.** If no usable Gemini answer arrives within those 6 seconds
   (slow, rate-limited, unavailable, or it fails the checks), the parser's compiled rules are used, so a
   night never waits on the LLM. Gemini is retried in the background and, if it answers later, its rules
   are used for the events that follow; answers already given never change.
3. **Parser has priority where the text is close to a table keyword.** When a phrase is *almost* a keyword of
   the table (another window, another key such as customer instead of account, another amount limit, other
   event kinds, or the current event counted differently), the LLM can get confused and pick the nearest
   keyword. The parser is exact about table rows, so in these cases its reading wins: a feature must fit the
   text in every detail, otherwise it is treated as undefined (missing), as the rule language requires.
   The LLM's answer is kept where the parser did not understand the phrase at all.

### Key points

- **Two compilers, one result.** Every rule is compiled by the parser (instant, deterministic) and, when
  available, by Gemini; the results are reconciled leaf by leaf.
- **The LLM is never trusted blindly.** Outcome words (decision, reason, freeze, stop) are always read by
  code; every number spoken in the rule must appear in the compiled rule; the number of negations must
  match; a keyword's window must be the one the text says; look-alike keywords that differ only in whether
  the current event counts are corrected in code.
- **Unknown is safe.** Anything the table does not define compiles to a missing fact, never to a near match
  and never to a `422` for the whole ruleset.
- **No dependency on LLM uptime.** With Gemini down the service runs on the parser alone. A rate-limit
  answer pauses LLM calls for 20 seconds, at most 2 calls run at once, and compiled rules are cached by text.
- **Organisers' clarifications applied.** Several matched rules: the strictest decision wins
  (DECLINE > HOLD > APPROVE); `reason_codes` come only from the matched rules whose decision is the winning
  one; a duplicate may differ from the original only in `received_at`.
- **Measured on 101 hand-written rule texts** (through the real compile path, Gemini rate-limited for part
  of the run): 82/82 on texts that follow the published wording conventions, 4/19 on texts that
  deliberately break them and had to fall back to the parser. The texts were written by the author, so this
  is not a guarantee for unseen wording.
- **Everything else is plain code**: strict per-night ordering with gap timeout, stored answers for
  duplicates, in-memory ledger with holds and freezes, and all table features computed from the night's
  history. Standard library only, no database.

### AI assistance

An AI coding assistant (Claude Code) was used to help write and test the code and to run commands
(tests, git). The engineering decisions above were directed and approved by the author.

To understand the problem statement, the author read the PDFs in Bangla, using ChatGPT in the Chrome
browser to translate them.

## Test

```bash
python3 server.py &
python3 replay.py ../Night_Watch_Night_0.json      # replays the practice night, compares every field
python3 tests/test_mechanics.py                     # validation, ordering, gaps, duplicates, ledger, rush
python3 tests/test_compilers.py --llm               # 31 rule texts -> compiled rules, both compilers
python3 tests/eval_unseen.py --llm                  # 24 unseen rule texts: parser vs raw LLM vs full pipeline
python3 tests/eval_unseen.py --traps --llm          # 16 trap texts (off-convention wording, almost-in-table features)
python3 tests/eval_extreme.py --llm                 # 30 harder rule texts, scored by behaviour: parser / LLM / pipeline
python3 tests/test_levels.py http://127.0.0.1:8080  # 30 full scenarios: 10 easy, 10 medium, 10 hard
python3 tests/test_engine.py                        # hand-computed features, window edges, operator typing
python3 tests/test_hard.py http://127.0.0.1:8080 8  # hard pipeline night, 8 isolated nights at once
```
