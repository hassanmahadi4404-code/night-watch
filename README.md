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
