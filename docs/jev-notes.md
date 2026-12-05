# Jev (`jevos-v5`) notes

Phase 2 spike: install the local [Jev](https://github.com/feder-cr/jev) server, measure it, and
compare it with the embedding router. Jev is MIT-licensed and runs entirely on this machine.

## What it is

`jevos-v5` is a small decision model that answers typed questions about a piece of text: yes/no,
rating, or **choice**. It does not generate prose. The bot asks one `choice` question with one
criterion per route (`schedule_event`, `taxi`, `doctors`, `housing`, `sports`, `ignore`) and reads
the chosen option, its confidence and the per-option probabilities.

The server is a single C++ binary plus an OpenVINO INT8 model, CPU only.

## Install (macOS arm64)

```bash
mkdir -p ~/.local/share/jev && cd ~/.local/share/jev

curl -fL -O https://github.com/feder-cr/jev/releases/download/jevos-v5/jev-macos-arm64.tar.gz
curl -fL -O https://github.com/feder-cr/jev/releases/download/jevos-v5/jevos-v5-openvino-int8.zip

tar -xzf jev-macos-arm64.tar.gz
unzip -q jevos-v5-openvino-int8.zip
mv model jev/model          # the binary looks for ./model next to itself

cd jev && ./jev serve
```

The archives are ~21 MB and ~601 MB. The extracted install is 775 MB (the model alone is 652 MB);
delete the archives afterwards.

## Run

```bash
cd ~/.local/share/jev/jev
./jev serve                 # http://127.0.0.1:8017
```

Options (from `src/main.cpp`): `--host`, `--port`, `--model-dir`, `--name`, `--threads`,
`--ctx`, `--dynamic-quantization`, `--warmup`, `--batch-tokens`, `--state-cache`,
`--state-cache-tokens`. Defaults: all logical CPUs, port 8017, 8192 context.

Set `JEV_API_KEY` before `jev serve` to require `Authorization: Bearer <key>` on every call
except `/health`. Without it the server has no auth. The bot sends the same variable.

```bash
curl -s http://127.0.0.1:8017/health
```

`/health` returns `{"status":"ready","model":"jevos-v5", ...}` plus SHA-256 hashes of the model
files and engine details. `GET /v1/models` lists `jevos-v5` and the `jev-latest` alias; the
concrete name is used in requests.

## API shape

```bash
curl -s http://127.0.0.1:8017/v1/systemone \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "jevos-v5",
    "state": "Dentist appointment Friday 3pm at Smile Clinic",
    "questions": {
      "intent": {
        "type": "choice",
        "instructions": "Which category best describes this WhatsApp group message?",
        "criteria": {
          "schedule_event": "Proposes or announces a specific event with a date, time or place.",
          "taxi": "Asks about taxis, cabs, ride apps or airport transfers.",
          "doctors": "Asks about doctors, dentists, clinics or health services.",
          "housing": "Asks about apartments, rooms, rent, leases or landlords.",
          "sports": "Asks about sports, gyms, teams, matches or training.",
          "ignore": "Chat, greetings, reminders, complaints or anything else."
        }
      }
    }
  }'
```

```json
{
  "model": "jevos-v5",
  "answers": {
    "intent": {
      "type": "choice",
      "choice": "doctors",
      "probabilities": {
        "schedule_event": 0.149,
        "taxi": 0.003,
        "doctors": 0.839,
        "housing": 0.001,
        "sports": 0.001,
        "ignore": 0.007
      },
      "confidence": 0.807
    }
  },
  "usage": {"input_tokens": 538, "output_tokens": 0}
}
```

Notes:

- `confidence` is **not** the chosen option's probability (0.807 vs 0.839 here). The adapter
  prefers `confidence` and falls back to the probability when it is missing.
- Criteria length dominates cost: the payload above (medium-length criteria) used 538 tokens and
  ~1.3 s. The long criteria used ~2,100 tokens and ~2.1 s. The compact criteria in
  `bot/router/routes.py` use ~870 tokens and ~0.7–0.9 s, with no accuracy loss.
- The message is sent only to `127.0.0.1`. The bot never logs or stores it; Jev's log shows only
  startup information, not requests.
- The adapter sets `trust_env=False` for localhost URLs, so `HTTP(S)_PROXY` can't send local
  traffic through a proxy.

## Measurements (this machine)

Apple Silicon Mac, CPU, 8 threads (server default):

| Metric | Value |
| --- | --- |
| Cold start to `/health` ready | 6.9–8.1 s |
| Physical footprint after warmup | 2.6 GB (`vmmap -summary`) |
| `ps` RSS | 4.6 GB (includes shared pages) |
| Median latency, compact criteria | 690–940 ms across runs (~0.9 s typical) |
| p95 latency, compact criteria | 0.8–1.1 s |
| Input tokens per request | ~870 |
| Disk after extraction | 775 MB |

The release notes' ~1 GB memory estimate was optimistic here; budget ~2.6 GB while Jev is running.

## Results on the 80-case eval

`tests/data/router_eval.jsonl` has 80 synthetic English messages (24 `ignore`, the rest spread
across the five actionable routes). Tricky and ambiguous cases are marked in the `note` field.
Thresholds: `schedule_event` 0.85, knowledge routes 0.6, `ignore` never acts.

| Router | Accuracy | Median latency | Would act | Wrong actions | Missed actions |
| --- | --- | --- | --- | --- | --- |
| `jev` | **85.0%** | ~0.9 s (0.69–0.94 s) | 54 | 8 | 10 |
| `embedding` | 68.8% | ~20 ms | 10 | 1 | 47 |

- **Wrong action**: the bot would reply with the wrong route (or reply to a chat message).
- **Missed action**: an actionable message the bot would stay silent on.

Jev per-route:

| Route | Precision | Recall | F1 | Support |
| --- | --- | --- | --- | --- |
| `schedule_event` | 80.0% | 61.5% | 69.6% | 13 |
| `taxi` | 90.9% | 90.9% | 90.9% | 11 |
| `doctors` | 78.6% | 100.0% | 88.0% | 11 |
| `housing` | 69.2% | 90.0% | 78.3% | 10 |
| `sports` | 91.7% | 100.0% | 95.7% | 11 |
| `ignore` | 95.0% | 79.2% | 86.4% | 24 |

Jev's eight wrong actions are two failure modes:

1. **Dated event vs. topic.** Four events lost to the topic route: apartment viewing → housing
   (0.78), football match → sports (0.73), dentist appointment → doctors (0.90), movie night at
   my apartment → housing (0.81).
2. **Personal statement vs. request.** Four chat messages were read as topic requests: "I hate
   taxi drivers" → taxi (0.93), "The rent is too high" → housing (0.97), "My doctor said I
   should rest" → doctors (0.95), "The housing market is crazy" → housing (0.96).

The ignore class is otherwise strong (precision 95%). The remaining errors are the intended
ambiguous cases: reminders, complaints, and topic mentions that are not requests.

Criteria variants tested:

- **Event-first** wording ("a specific plan, appointment... even if it mentions doctors") fixed
  the four event cases but made the model read far more chat as events: accuracy fell to 73.8%,
  with 4 wrong actions and 18 missed. Rejected.
- **Long criteria** with "not a..." clauses: roughly twice the latency and no accuracy
  improvement. Rejected.

## Embedding fallback

`bot/router/embedding_router.py` embeds the message and each route's example utterances with
Ollama's `nomic-embed-text`, then takes the best cosine similarity per route. It is fast
(~20 ms) but weak: argmax accuracy is 68.8%, and the margin between the best and second-best
route barely separates correct from incorrect cases. At the current thresholds it acts on only
10 of 80 messages. It is kept as a comparison and as a last-resort fallback, not as a
replacement for Jev.

**Leakage lesson:** the first version of `ROUTE_EXAMPLES` shared texts and close paraphrases
with the eval set. That inflated the embedding score from 68.8% to 85.0% — pure memorisation.
The examples are now written independently, and `tests/test_eval_router.py` fails if an example
text appears verbatim in the eval set. Never tune examples against the eval cases.

## Recommendation

- Keep `ROUTER=jev` for Phase 5. It is 16 points more accurate than the embedding fallback.
- If Jev is unreachable or returns an error, stay silent and log; do not fall back to a weaker
  router silently.
- The event/topic boundary is Jev's known weak spot. The `!schedule-event` fast path remains the
  reliable way to save an event. If Phase 5 adds a post-rule (for example, a knowledge route plus
  an explicit "appointment/booking/viewing" phrase and a date → prefer `schedule_event`), test it
  on the eval set first and check both wrong and missed actions.
- Re-run the eval after any change to criteria, examples or thresholds:

```bash
uv run python -m scripts.eval_router            # both routers
uv run python -m scripts.eval_router --router jev
uv run python -m scripts.eval_router --json     # machine-readable
```
