# Night Watch

An HTTP rule engine for BYTE CITY AI Hackathon, RUET CSE Fest 2K27.
It orders simulated banking events, compiles English rules, and maintains balances,
holds, freezes, and exact duplicate responses independently for each night.

## Submission details

- Public HTTPS base URL: https://ruet-ai-hackathon-2027.onrender.com
- Submission repository: https://github.com/ayan0310/RUET-AI-HACKATHON-2027-SUBMISSION
- Submission repository created: **10 December 2026, 9:32:53 PM Bangladesh time**
  (UTC+06:00), after the portal's 6:00 PM requirement.
- Development history is preserved with its original commit timestamps.
- Get the current full commit hash with `git rev-parse HEAD`.
- The submission repository is private. Follow the portal's instructions to make
  it public or grant organizer access after the deadline.

During setup, `origin` remains the repository Render currently follows and the
`submission` remote points to the new submission repository. Before the deadline,
push any further changes to both so they contain the same final commit:

```text
git push origin main
git push submission main
```

## Technology and AI disclosure

- Development editor: Visual Studio Code (VS Code).
- Backend: Python 3.12 in Docker, FastAPI, asyncio, httpx, and asyncpg.
- Storage: Neon PostgreSQL in deployment; SQLite for local development/tests.
- Browser demo: plain HTML, CSS, and JavaScript. Hosting: Render Docker Web Service.
- Runtime AI: Google Gemini `gemini-3.5-flash-lite` translates English rules that
  the exact amount-only grammar cannot parse. All decisions and ledger effects
  execute in deterministic Python. Keys are provided through environment variables.
- Coding assistant: OpenAI Codex assisted with planning, code, tests, debugging,
  and deployment verification.
- Optional provider: the code supports OpenAI `gpt-4.1-mini`, but the verified live
  configuration uses Gemini. OpenAI provider tests use mocked API responses.

## Run locally (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
# Edit .env and set GEMINI_API_KEY. Never commit the key.
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

The application loads `.env` without overriding existing environment variables.
Leave `DATABASE_URL` empty locally to use durable SQLite at
`data/night-watch.sqlite3`. With `DATABASE_URL` set, it uses PostgreSQL instead.
Use exactly **one worker and one service instance**: session queues are process-local.
Do not enable automatic reload during evaluation.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts/check_database.py
.\.venv\Scripts\python.exe scripts/replay.py http://127.0.0.1:8000
```

Two additional live examples (start the API on port 8765, or pass `--url`):

```powershell
.\.venv\Scripts\python.exe scripts/demo.py 1
.\.venv\Scripts\python.exe scripts/demo.py 2
```

Demo 1 declines a 60,000-Taka transfer after a recent SIM swap and freezes the
account. Demo 2 holds 15,000 Taka, releases the reservation after a FRAUD verdict,
and verifies the restored balance with a 5,000-Taka salary credit. Each run uses
a unique synthetic session and prints real API responses. The server uses its
configured Gemini key; the demo client never needs or displays it.

The live replay requires a Gemini key with model access and available free-tier
quota (or an OpenAI key if you explicitly select the OpenAI provider).
The database check runs a read-only `SELECT 1` against `DATABASE_URL` and never
prints the connection string. Neon's CLI can populate both `DATABASE_URL` (pooled,
used by this app) and `DATABASE_URL_UNPOOLED` (direct, available for admin tools).
It uses a fresh session ID on every run, sends Night 0's `4, 3` wave concurrently,
and compares all expected fields except the free-form explanation.
The local test suite injects published translations to verify engine behavior
independently, and uses mocked provider responses to test the compiler integration.
Those tests do **not** prove a live model's translation accuracy or latency.
Pytest uses `.test-artifacts/` for cache and a unique temporary directory per run,
avoiding Windows `TEMP` paths or directories owned by a different test runner.

## API

- `GET /health`: HTTP 200 with `{"status":"ok"}` after database startup succeeds.
- `POST /decide`: one event JSON object, with the contest's response schema.
- `GET /`: browser demo page with buttons for both synthetic scenarios. Open the
  service's base URL to run real events and inspect responses without a terminal.
- `GET /demo/examples/1` through `/demo/examples/4`: fresh synthetic scenarios for the
  page; pressing Run sends each event to the same `/decide` endpoint as the grader.
- `POST /demo/manual`: build a fresh scenario from integer `balance`, `amount`,
  and `sim_minutes` plus boolean `new_payee`. The browser provides editable fields
  and presets for exact thresholds, one Taka below, expired SIM-swap recency,
  insufficient funds, and an existing payee. Limits are 0–1e12 balance, 1–1e12
  amount, and 0–300 whole minutes. This creates demo inputs, not decisions;
  actual results still come from submitting each event to `/decide`.
- No authentication, callbacks, polling, or dashboard required by the grader.
- Ordinary events return 200. Invalid requests return the contest's 400 codes.
  Conflicting duplicates and skipped sequence numbers return 409.
- Failed rule translation returns 422 `COMPILATION_FAILED`, consumes the sequence,
  and keeps previous rules (or the initial default when no rules were compiled).
- Infrastructure errors return 503. These are failures for contest scoring;
  they must not be mistaken for expected contest validation errors.

`fixtures/night_0.json` is the official practice fixture extracted from the supplied
ZIP. It is used only for replay/testing, never to answer production requests.

## How requests flow

```text
JSON validation → session lookup → account validation → duplicate/stale checks
               → per-session sequence queue → process candidate state
               → atomic durable snapshot + original response → HTTP response

Money-out pipeline:
frozen check → available funds check → deterministic rules → HOLD capacity
             → freeze action → debit/reserve/internal credit
```

Incoming money is credited before any freeze or rule checks. Non-money events
update history, rules, or analyst state and return ACK. Approved internal transfers
credit the recipient immediately; held transfers do so only on a LEGIT verdict.
FRAUD releases an open reservation and marks transfer payees as confirmed fraud.

The actor processes each session serially and allows other sessions to run
concurrently. Higher sequences wait for missing predecessors without holding an
HTTP-wide lock. A gap's timer starts with the first waiting higher-sequence event;
after the configured timeout, all missing slots before the smallest pending event
are skipped. Later deliveries for those slots receive `STALE_SEQ`.

Canonical payload comparison ignores JSON object-key order and only the top-level
`received_at` field. It retains all other fields, value types, and unknown fields,
and distinguishes a changed payload from an identical retry.
Duplicate responses retain their original balances, rules, status, and explanation.
Older saved fingerprints are normalized when loaded; stored responses are never
recomputed. A retry with a different valid arrival timestamp has no ledger,
capacity, history, rule-compilation, or analyst effect.
State is changed on a copy and made visible only after storage commits. PostgreSQL
revision checks prevent stale snapshots from overwriting committed state.

## English rules and exact features

`RuleCompiler` supports Gemini's Interactions API with JSON-schema output and the
OpenAI Responses API with strict JSON-schema output. Set `AI_PROVIDER=gemini` or
`AI_PROVIDER=openai` to select one explicitly. Without that setting, a configured
Gemini key selects Gemini; otherwise it selects OpenAI. Gemini defaults to
`gemini-3.5-flash-lite`, configurable with `GEMINI_MODEL`; OpenAI defaults to
`gpt-4.1-mini`, configurable with `OPENAI_MODEL`. Only rule texts and the published
language catalog go to the selected provider, not transactions or balances.
An exact, fully anchored grammar handles explicit amount-only rules without a
model call (the published numeric comparison, outcome, reason, freeze, and stop
words). It accepts an entire ruleset only if every enabled rule matches that
grammar. Any unsupported wording or compound condition uses the AI compiler;
the fast path never guesses based on rule IDs, examples, or expected answers.
Gemini transports each condition tree as a JSON-encoded string to avoid its
recursive-schema complexity limit. The adapter decodes it and applies the same
strict condition validation before activating or caching any rules.
Compiled output is validated before activation and cached durably by compiler
version, provider, model, and rule texts/identities. Translation metadata such as priorities and
ruleset version is applied from the current request, not stale cache entries.

There is no model call while evaluating a transaction. Model compilation has a
6.5-second maximum budget, reduced for queue delay; there are no automatic retries.
Supported Gemini 3.x Flash-Lite models use minimal thinking for lower compilation
latency; override with `GEMINI_THINKING_LEVEL` if needed. Other models default to low.
Timeouts, refusal, malformed output, and invalid trees fail compilation rather than
silently approving under a guessed rule. Strict schema output does not guarantee
correct interpretation; test live paraphrases before submission.

The feature registry implements all **49 published feature keywords**, including
inclusive windows, key scoping, current-event inclusion, full-minute differences,
latest values, and missing-versus-zero behavior. History includes declined events
and predates rule updates. Unknown facts/windows remain missing. Comparisons treat
booleans separately from integers and normalize substring checks using NFC and
lowercase, while equality remains exact. Money uses Python integer Taka.

Facts echoed in responses include every enabled rule's referenced non-event facts,
even if evaluation stops before reaching that rule. Early pipeline exits omit facts.

## Free deployment: Render + Neon

1. Create a free Neon PostgreSQL project. Copy its pooled connection URL with
   TLS enabled (`sslmode=require`); keep it private.
2. Put the application files in your GitHub repository. Exclude `.env`, `.venv`,
   local databases, and the PDF-rendering dependency folders. If temporary files
   were already staged, unstage them first; `.gitignore` does not unstage entries.
3. In Render, create a Blueprint from the repository's `render.yaml`, or a Docker
   Web Service on the Free plan. Set `AI_PROVIDER=gemini`, `GEMINI_API_KEY`,
   `DATABASE_URL`, and optionally `GEMINI_MODEL`. Use the `/health` health check.
   Keep one instance.
4. Deploy. Startup creates the two application tables if absent; the database user
   needs permission to create and read/write tables. The container honors `$PORT`.
5. Test `https://YOUR-SERVICE/health`, then run the replay script against that base
   URL. Check live compilation and decision latency, not only the health response.
6. Verify PostgreSQL recovery before submission: make requests, restart the service,
   and confirm a duplicate returns the identical response without another debit.
7. Record the explanation video. Prepare the Team ID, public HTTPS base URL,
   GitHub repository URL, and final full commit hash (`git rev-parse HEAD`) for
   the official submission form. The portal requires a repository created after
   6:00 PM Bangladesh time with regular commits, a complete README disclosing
   AI models/assistants, and public visibility or organizer access after the deadline.
   Keep the service running until 12 December 2026, 10:00 PM Bangladesh time.

Automatic deployment is disabled in the Blueprint. Do not make commits or redeploy
after the statement's 10 December 2026, 10:00 PM submission cutoff.

Render Free sleeps after idle periods and can restart; its local filesystem is
ephemeral. Neon provides durable state, but free tiers do not guarantee eight-second
responses during cold starts or infrastructure failures. Health allows the grader
to warm the service initially, not recover every failed request. Review current
provider limits before relying on this setup:
[Render Free](https://render.com/docs/free),
[Neon scale-to-zero](https://neon.com/docs/introduction/scale-to-zero),
[Gemini model and pricing](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite),
[OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs).

## Assumptions and limits

- Organizer clarification: the strictest matched decision wins (**DECLINE > HOLD
  > APPROVE**). Only matching rules with that winning rule-engine decision
  contribute reason codes. Reasons remain distinct and in evaluation order;
  `NONE` is omitted whenever any other winning reason exists, and `["NONE"]`
  is retained when no other winning reason exists.
  `matched_rules` still lists every matched rule up to a matching stop rule.
- Browser checks "Check winning rules" and "Check duplicate arrivals" cover
  mixed rule decisions and retries with different arrival timestamps. The latter
  compares entire replayed responses and leaves the displayed current balance
  unchanged when an original historical balance is replayed. They are also
  available as `scripts/demo.py 3` and `scripts/demo.py 4`.
- The gap-timer interpretation above is explicit; confirm it against organizer
  guidance if more precise instructions become available.
- Participant Guidelines were referenced but absent from the supplied ZIP. Obtain
  them for conduct rules, final submission form, and any organizer clarifications.
- Completed events and responses survive restarts; in-flight HTTP requests do not.
  Full history and snapshots are appropriate for the contest's small nights, not an
  unbounded production payment ledger. No horizontal scaling or high availability
  is claimed.
- `SERVICE_TIMEOUT` and `SERVICE_UNAVAILABLE` are infrastructure diagnostics, not
  acceptable answers to valid graded events. Logs include session, sequence, status,
  latency, compiler failures, gap skips, and storage failures without API keys.

## Test coverage

Tests cover official Night 0 engine replay; all feature keywords; strict operators
and Unicode; early pipeline exits; hold capacity and verdicts; internal transfers;
concurrent withdrawals; out-of-order and lost events; duplicate conflicts; session
isolation; failed compilation; mocked Gemini/OpenAI schema, caching, refusal, and
quota failures; durable local
restart recovery; and storage failures without publishing uncommitted state.

PostgreSQL deployment, live model quality/latency, and public HTTPS uptime require
credentials and a real deployed service to verify.
