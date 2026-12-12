# Gaps today, and how I'd close them

Honest list. Each gap says why it matters, what I'd build and how I'd know it worked. The numbers in brackets point to [FAILURE_MODES.md](FAILURE_MODES.md).

## Gaps in the product today

| # | Gap | Why it matters | Solution | Done when |
|---|---|---|---|---|
| 1 | **Simulated providers only.** The speeds and failure rates aren't real | The numbers can't be compared with a real site | Keep the simulators for tests and CI. In production, measure per provider with the same code | Each provider has its own measured success rate and median time |
| 2 | **No staff login or audit log** (F1) | Anyone on the network can open the console or a live browser | SSO, roles (viewer, operator, approver), an audit log of approvals and live-view sessions | Every approval shows a real person; the live view needs the approver role |
| 3 | **SQLite and one runner process** (D1, D2) | Can't scale past one machine; a dead worker leaves a job "running" | Postgres with `SKIP LOCKED`, leases and heartbeats | Kill a worker: its job is picked up again within the lease time |
| 4 | **A waiting run holds a worker** (D4) | One CAPTCHA takes one of 4 workers | Hosted browsers (Browserbase or Steel); the job releases the worker and resumes when the person is done | 50 hand-offs waiting, and the workers still run other jobs |
| 5 | **Nobody is paged** | A problem shows in the console only | Alerts to Slack or on-call: per-provider error rate, hand-off queue age, stale accounts, LLM fallback rate | An injected outage pages within 5 minutes |
| 6 | **No circuit breaker per provider** (A1, D3) | One redesign burns every job's retries | Pause a provider's queue after N failures, resume with a canary run | A renamed page causes 1 incident, not 1,000 failed jobs |
| 7 | **No canary accounts** (A1, A2, D5) | Members find a redesign before we do | Synthetic accounts run each flow hourly and after each deploy | A redesign is found before any member job fails |
| 8 | **No pattern detection for card refusals** (B1) | 500 members, 500 separate hand-offs | Group problems by provider + BIN + decline code into one incident | One refused BIN creates one incident |
| 9 | **No reconciliation with the card issuer** (B2, B3, B5) | Double charges, charges after a cancel and price changes go unseen | A daily job matches issuer transactions to the accounts we believe are live, at the expected price | Every mismatch becomes a problem record |
| 10 | **"Account locked" looks like "wrong password"** (A4, C4) | We can't tell an enforcement action from a typo | Classify locked, suspended and changed-credentials pages; stop the provider on a locked spike | A test page for each case is classified correctly |
| 11 | **Vault key in an env file** (C6) | One leaked file exposes everything | A cloud KMS with envelope encryption and rotation; only the worker role can decrypt | The web app and the MCP server can't decrypt, which a test proves |
| 12 | **Page repair covers renamed buttons only**, and an approved name can't be undone in the UI | A new page structure still needs an engineer; a bad approval sticks | An "undo approval" control. For structural changes, a model *drafts* a code patch for review in a PR, and never applies it live | A rejected approval stops being used at once |
| 13 | **Small eval set that I wrote myself** (E1, E7) | The accuracy numbers may be optimistic | Add every real hand-off as an eval case; run evals in CI and nightly against the live model | The eval grows weekly, and a drop pages someone |
| 14 | **The Groq and Claude model paths are untested against the live APIs** | The demo can only claim "offline rules" until they're tested | Add the key and run `python -m evals.run --model` | Real numbers for right / no proposal / wrong |
| 15 | **A cancelled service can't be ordered again** by the same member | A real member comes back (serial churners are a large share of subscribers) | Allow re-activation of a cancelled account (a new job with a new idempotency key) | Cancel, then order again, and it works |
| 16 | **Household or device codes for the member** (C3) | A member is stuck on their TV | Push the code to the portal in real time | The code reaches the member in under 30 seconds |
| 17 | **Member portal protected by a link only** (F2) | A forwarded link exposes the account | A real login and short-lived magic links | An old link stops working |

## Gaps in the MCP server

| # | Gap | Solution |
|---|---|---|
| M1 | **"Who approved" is the Linux username**, and an AI client with a shell could run `approve` itself (F3) | Approvals only in the console behind SSO, by someone other than the requester |
| M2 | Not yet tested in MCP Inspector, Claude Code or Claude Desktop | Run the Inspector with this venv, then `claude mcp add` |
| M3 | No rate limit on `request_activation` (E3) | A per-client limit per hour |
| M4 | No ADR or README section yet | `docs/adr/001-mcp-server.md` and a README "MCP server" section |
| M5 | Not committed | Commit on `mcp-server`. You push it yourself |

## Where Bundled is going, and what I'd build toward it

These follow from the public research. They're ideas to discuss, not claims about Bundled's internals.

| Their direction or problem | What I'd build next on this base |
|---|---|
| **AI Auto Cancellations** (launched June 2026: cancel services you don't use; their help centre says members are notified first, can opt out or mark "Keep active", and changes are logged) | They have the consent side. The execution side is now built (`act/autocancel.py`): notice with Keep active → the ordinary cancel job → a separate check must read "cancelled" on the provider's page, every step in the member's log. Still missing: a real usage signal (the sandbox button stands in for it) and an undo window where the provider supports it. The same propose / validate / approve / verify pattern as page repair, and it fits California's auto-renewal law and FTC enforcement under ROSCA |
| Members are told not to change plans directly with the provider | Detect drift between the provider's state and ours on every scheduled check, and resync instead of failing |
| Providers refuse some virtual cards; card updater networks exist | Pattern incidents (gap 8), issuer reconciliation (gap 9), account-updater enrolment |
| The industry is moving toward partner channels and declared agents (signed agents, agent payment protocols) | Keep the adapter design: browser today, partner API or signed-agent channel tomorrow, per provider, without touching jobs, care or the console |
| Agents connected through MCP | The MCP server is the safe pattern: AI reads and *asks*, a person approves, nothing secret is exposed |

## Order I'd do it in (first 90 days)

1. **Weeks 1–2: see everything.** Alerts (5), the staleness monitor, per-provider dashboards, and eval numbers from real hand-offs (13).
2. **Weeks 3–6: stop the bleeding.** Circuit breakers (6), canary accounts (7), card-refusal incidents (8), locked-account classification (10).
3. **Weeks 7–10: money is right.** Issuer reconciliation (9), card freezing on cancel, account updater.
4. **Weeks 11–13: scale.** Postgres with leases (3), hosted browsers (4), SSO and an audit log (2), KMS (11).
5. **In parallel: the AI auto-cancel path** with member confirmation and proof.
