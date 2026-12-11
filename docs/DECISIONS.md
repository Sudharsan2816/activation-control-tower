# How this product was built: every decision, who made it, what was rejected

**Who** says who made the call:
- **Sudharsan** means the person building this project made it.
- **Claude** means the AI pair programmer proposed it, and Sudharsan accepted it by approving the plan or the code.
- **Evidence** means a test, an eval or a bug forced it.

The **Rejected** column lists the alternatives considered, and why each lost.

## The tree

```
Goal: show Bundled a working answer to "keep subscriptions at providers we don't control working"   [Sudharsan]
│
├── 0. Ground rules                                                                           [Sudharsan]
│   ├── Simulated providers only, never real sites
│   └── Never defeat CAPTCHAs: detect, pause, a person solves it
│
├── 1. What to present
│   ├── v1: guided demo page + 8-slide deck                                                   [Claude]  → REJECTED by Sudharsan
│   └── v2: a working product (member site, operations console, sandbox), based on research   [Sudharsan]
│
├── 2. How work gets done at a provider
│   ├── Script first, model only when the script is wrong                                      [Claude]
│   ├── Partner API where one exists, browser where not (Tunebox = API)                       [Sudharsan, original design]
│   └── State-driven flows: read the provider's status first, do only the missing steps       [original design, tested by Claude]
│
├── 3. What "fixed" means
│   ├── "Verified" only after a separate check reads the provider                              [Claude]
│   ├── One automatic new card, then a person                                                  [Claude]
│   └── Scheduled checks, so we find failures before the member does                           [Claude]
│
├── 4. Where the AI is allowed
│   ├── Renamed button: model picks from a list → code validates → person approves → remembered  [Claude]
│   ├── Member messages: a label only; every message starts a real check                      [Claude]
│   ├── Redact before storing and before any model                                            [Evidence: a card number got stored]
│   └── Works with no key: offline rules, and the page says who decided                       [Claude]
│
├── 5. The MCP server                                                                          [Sudharsan: spec and rules]
│   ├── An AI can read and ASK; a person approves (pending_approval)                           [Sudharsan]
│   ├── member_id, not email; job_id as text                                                   [Claude, approved]
│   ├── Rebuild the jobs table to add the status                                               [Claude]
│   ├── The server never holds the vault key                                                   [Claude]
│   └── request_activation body                                                                [Sudharsan asked Claude to write it]
│
└── 6. Which model
    ├── Claude if ANTHROPIC_API_KEY, else Groq if GROQ_API_KEY, else offline rules             [Claude]
    ├── Groq (free key), over Nemotron and Gemini                                              [Sudharsan, on Claude's advice]
    └── openai/gpt-oss-20b: production-listed, strict JSON schema, fast                         [Claude]
```

---

## 0. Ground rules (Sudharsan)

| Decision | Rejected | Why |
|---|---|---|
| Simulated providers in this repo (Streamly, Tunebox, Cinebox, Dailyread) | Real streaming sites | Automating real accounts breaks their terms, needs real money, and can't be reset for a demo |
| Never defeat a CAPTCHA. The robot detects it, keeps the browser open, and a person solves it in a live view | Solving services, reading the image, fingerprint spoofing, proxy rotation | Ethical and legal: it's evasion. It's also fragile, and a company can't build provider partnerships on it |

## 1. What to present

| Decision | Who | Rejected | Why |
|---|---|---|---|
| v1: a guided demo page with four scenes, plus a slide deck | Claude | — | It looked like the fastest way to tell a story |
| **v2: a working product** with a member site, an operations console and a sandbox | **Sudharsan** | v1 (slides and a click-through) | "Show them how it runs, like an actual product." An interviewer for an automation role trusts a system they can poke more than a story |
| Build v2 around Bundled's public pain points (reviews, terms) | Sudharsan | Generic features | A demo that answers *their* problems carries more weight |
| A sandbox page where you play the provider (fail a charge, refuse cards, rename buttons) | Claude | Pre-recorded failures | The robot has to *discover* the failure itself, which proves the detection is real |

## 2. How work gets done

| Decision | Who | Rejected | Why |
|---|---|---|---|
| Scripted Playwright flows for the normal path | Claude | A browser agent that decides every click (computer use) | The normal path is known. A script is faster, cheaper, repeatable and testable. An agent costs per step and can click "upgrade to annual" |
| A partner API where one exists (Tunebox), the browser otherwise | Original design | Browser everywhere | An API has no CAPTCHA and doesn't break when the page changes |
| State-driven flows: each attempt asks the provider where the account stands | Original design, crash-tested by Claude | Replaying a saved checkpoint | A crash between "card submitted" and "saved to our DB" would otherwise pay twice. Tested: killed mid-activation, it recovered with one account |
| Idempotency keys on orders and jobs, one job at a time per account | Original design | Trusting the client not to double-click | Retries and double clicks are normal, not rare |
| A per-provider limit on running jobs (original design), and 4 parallel workers (Claude) | Original design + Claude | One at a time | One CAPTCHA must not block everyone. A job waiting for a person holds its provider slot |
| Exact button matching | **Evidence (eval)** | Partial matching | "Start subscription" also matched "Start subscription with annual plan": a wrong click costs money |

## 3. What "fixed" means

| Decision | Who | Rejected | Why |
|---|---|---|---|
| A problem goes found → repairing → **verified** only after a *separate* check reads the right status from the provider | Claude | "The repair ran without errors, so it's fixed" | A public review says the member was told "fixed" when it wasn't. A repair can succeed on our side and fail at the provider |
| One automatic replacement card, then a person | Claude | Trying cards until one works | Repeated declines can get cards or accounts flagged. One retry is a repair; more is a person's decision |
| Every live account is checked on a schedule | Claude | Waiting for the member to complain | Finding it first is the whole value |
| A failed job and its problem record are written in one transaction | Claude | Two writes | A crash between them would make a failure nobody hears about |
| Expected setup time = measured median of recent runs | Claude | A fixed promise ("2 minutes") | Reviews complain about missed dates. A measured number is honest |

## 4. Where the AI is allowed

| Decision | Who | Rejected | Why |
|---|---|---|---|
| Renamed button: the model picks **one button from the list on the page**, with structured output | Claude | Free text, CSS selectors, or the model clicking | A list means the worst a malicious page can do is get a wrong button *proposed* |
| Plain code validates the pick: it must be exactly one real button and not low confidence | Claude | Trusting the model | The model proposes, code checks |
| A person approves, and the approved name is remembered per provider | Claude | Auto-applying high-confidence picks | One button ends the plan, the other keeps billing. The second run needs no model and no person |
| Member messages get a **label** only; every message starts a real account check | Claude | Letting the model act ("cancel my plan" → cancel) | A message is untrusted input. A label can't cancel or pay anything (there's a test) |
| Redact emails and long numbers before storing a message and before any model sees it | **Evidence** | Storing raw text | A card number pasted into a message was stored. Found and fixed |
| No key → offline rules, and the page says which engine decided | Claude | Requiring a key | The demo must work offline, and you must never call rules "AI" |
| Evals that count "wrong" apart from "no proposal" | Claude | One accuracy number | Only a *wrong* proposal can cost money. Offline rules: 4 right, 4 no proposal, 4 wrong |

## 5. The MCP server

Sudharsan wrote the spec: stdio, three tools, `pending_approval`, the approve command, read-only SQLite, nothing on stdout, no secrets, type hints and docstrings, the test list, branch `mcp-server`, no push.

| Decision | Who | Rejected | Why |
|---|---|---|---|
| A job an AI asks for starts as `pending_approval`; only `python -m act.cli approve` moves it on | Sudharsan | The tool runs the job directly | The AI can ask, a person decides. This limits the damage from prompt injection |
| SDK `mcp` 2.3: `MCPServer` (it was `FastMCP` in v1) | Claude (forced: v1's API no longer exists) | Pinning to v1 | Use the current API, and know the rename |
| `member_id: int` instead of `member_email` | Claude, approved | Adding an email column | Members have no email; the email alias is per provider account. Sending no emails to the model is better anyway |
| `job_id: str` | Claude | `int` | Job ids are UUIDs |
| Add the status by **rebuilding the jobs table** in one transaction | Claude | Dropping the CHECK, or a separate approvals table | SQLite can't alter a CHECK. Keeping the CHECK keeps bad statuses out. A crash mid-rebuild leaves the old table |
| `approve` is one guarded `UPDATE ... WHERE status = 'pending_approval'` | Claude | Read, then write | Check and change in one statement: if two people approve at once, only one counts |
| Read tools open SQLite with `mode=ro` | Sudharsan asked, Claude verified | Relying on the `read_only_hint` | The hint is advice to the client. `mode=ro` is enforced by SQLite (there's a test) |
| Columns listed by name, never `SELECT *` | Claude | `SELECT *` | A secret column added later can't leak by accident |
| `limit` clamped to 1–50 in code | Claude, Sudharsan explained why | Trusting the docstring | The model can send 1000 or -1, and in SQLite -1 means "no limit" |
| `status` typed as a `Literal` of the 7 statuses | Claude | `str` | The model sees the allowed values, and the SDK rejects others before the code runs |
| Errors are `ToolError` with the next step ("Use list_jobs…") | Claude | Stack traces | The model can correct itself, and internals stay in stderr |
| **The server never holds the vault key**, so `request_activation` only works on existing accounts | Claude | Creating accounts from MCP | Creating an account stores a password and a card. An AI-facing process should hold no secrets |
| `redact` moved to its own module | Claude | Importing it from `triage.py` | The MCP server shouldn't import an LLM SDK just to clean text |
| `request_activation` body | Sudharsan asked Claude to write it ("You write it") | Sudharsan writing it with hints | Time before the interview. Sudharsan reviews and explains it |
| `provider: str` checked by hand, error lists the valid names | Claude | `Literal` | A clear message that lists the choices, and the spec asked for "a clear error" |
| Refuse an already-active account; give the approve command only while the job is pending | Claude | Always returning the command | Never tell anyone to approve something that's already running |
| Two commits: product first, then MCP | Claude, approved | One big commit | The MCP diff stays small enough to defend line by line |

## 6. Which model

| Decision | Who | Rejected | Why |
|---|---|---|---|
| One module (`act/llm.py`) picks the model: Claude if `ANTHROPIC_API_KEY`, else Groq if `GROQ_API_KEY`, else none | Claude | Replacing Claude with Groq | Switching provider becomes a config change. Every failure becomes `LLMError` → offline fallback |
| **Groq** with a free key | **Sudharsan**, on Claude's advice | NVIDIA Nemotron Ultra (big, can be slow or rate-limited on a free endpoint), Gemini Flash (fine, slower) | Triage has a 10-second budget during a live demo. Groq is fast |
| `openai/gpt-oss-20b` | Claude, from Groq's docs | `gpt-oss-120b` (slower), preview models such as `qwen/qwen3.8-27b` (may be removed at short notice), Llama models (JSON object mode only, no strict schema) | Production-listed, supports strict JSON schema, fast |
| Strict `json_schema` built from the same pydantic class, then **validated again** by pydantic | Claude | JSON mode plus hoping | Don't trust the provider to enforce our schema |
| Plain `httpx` call to Groq's OpenAI-compatible endpoint | Claude | Adding the `openai` package | One request, and `httpx` is already a dependency |
| `temperature: 0` | Claude | Default | A label or a button name should be the same every time |
| Tests remove both keys automatically (`tests/conftest.py`) | Claude | Remembering not to load `dev.env` | Tests never call a paid or rate-limited API |
