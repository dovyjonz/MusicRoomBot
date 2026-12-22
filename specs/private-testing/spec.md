# Private testing environment for Music Room Bot

**Status** — ready-for-agent when implementation is requested. This document specifies a future tool. The commands below do not exist yet.

**Source** — owner request for private testing with one or two admins, 21 December 2026. Checked against the local checkout at ed5ad1d. Supports the [booking release](../booking-experience/spec.md) and subsequent releases independently.

## 1. Goal

One person can check a candidate locally, rehearse its Telegram flows on a phone, reset the data and stop. A second tester is optional. No production credentials, member records, spare personal Telegram accounts or waiting for a particular time of day should be necessary. The candidate stays private until the owner explicitly approves a separate rollout.

## 2. Operator experience

Provide one repository-root entry point. Running it without arguments shows help and the next safe step. Each command checks its own prerequisites. Document the workflow in the repository when implemented.

| Proposed command | Expected result |
| --- | --- |
| `./playground check` | Run the automated rehearsal with disposable PostgreSQL and simulated Telegram traffic. Print pass, fail and skip counts and remove the temporary environment even on failure. No Telegram token or group required. |
| `./playground setup` | One-time private configuration. Prompt for a dedicated test bot token without echo, expected test bot username, one tester ID and private test group ID. Allow a second tester. Explain how to obtain each value and validate them before saving. |
| `./playground start` | Start an isolated local session. Print the candidate revision, test bot handle, selected fixture times and the next action. Repeating start reports the running session without starting a second poller. |
| `./playground remind` | Preview the two reminders for the primary tester’s next booking and the location request in their test DM. Use the candidate’s real message builders. Do not alter attendance, warnings or scheduled reminder markers. If no booking exists, explain how to create one. |
| `./playground reset` | Confirm once, stop the test worker, replace only its disposable data, reseed and restart. Keep private setup settings. Old test chat messages can remain, but old actions must not affect fresh data. |
| `./playground stop` | Stop the test worker and remove its disposable database and network. Preserve local settings. Already stopped is a successful outcome. |

First run requires the project’s existing uv and Docker Compose tooling. If Docker is unavailable, say “Start Docker or OrbStack, then run the command again.” Do not start desktop apps automatically. A failed setup identifies the missing or inconsistent setting without printing a token. Live mode needs a separate bot created through BotFather and a private group containing only that bot and the testers. Each tester opens the test bot and sends /start before receiving private messages. Provide a guided ID discovery step using only the verified test bot if the operator does not know their IDs.

## 3. Build order

### A. Disposable database and automated rehearsal

Use a dedicated local Compose definition with PostgreSQL 16 and no production services. Use distinct project identities for automated and live sessions. Running check or stopping a failed check must leave an active private session intact. Use disposable storage and a private network, with loopback-only access if a host runner needs it. Verify a local Docker context, test project ownership and database identity before migrations, seeding or teardown. Refuse unexpected resources. Never accept an arbitrary cleanup target or run a global prune.

The [production Compose file](../../docker-compose.yml) loads .env and [application configuration](../../app/core/config.py) loads it independently. Start from an explicit test environment before importing application modules. Exclude inherited database URLs, dotenv files, token files, chat settings, external forms and bootstrap overrides. Do not rely on a different project name alone. Use the normal migration path against the fresh test database. [Bootstrap](../../app/bootstrap.py) only inserts missing config, so verify effective stored values as well.

Use the same candidate handlers, services and database constraints as the real bot. Feed synthetic updates through the [dispatcher](../../app/bot/main.py) and record outgoing calls without making Telegram requests. Use controlled time and independent PostgreSQL sessions for the [automated scenarios](evidence/solo-rehearsal.md). Include a successful /start, booking, cancellation and release claim on the current code so the environment can be delivered before the new UI. Keep candidate-specific expectations separate from environment health.

### B. Private Telegram rehearsal

Run one local worker using the candidate’s polling and scheduler lifecycle. Test setup, preview and reset controls live outside member commands. Keep secrets in an owner-only local file outside the checkout and build context. Never place credentials in command arguments, tracked files, transcripts, reports or logs. Use an isolated test-only bot name and compare the actual identity with the independently supplied expected handle before polling. Refuse an existing webhook or a mismatched identity. Do not remove a webhook or stop another bot.

Require an explicit tester list and a private, non-public test group. Verify the group and expected participants before enabling group delivery. Reject unexpected senders, chats and callback origins before application handlers. Constrain all outgoing requests, including scheduled notifications, edits and failure paths, to the test group and tester DMs. Fail closed for unsupported destinations or methods. Allow only necessary Telegram control calls and replies to accepted callbacks. Block real kicks, bans and invite creation even in the test group. Exercise those operations on the recording transport. Test post-start attempts to change stored destinations.

Seed one approved tester who leads a fictional club. Optionally grant test admin privileges. A second tester is an ordinary member. Give invented holders no deliverable Telegram IDs in live mode. Never import production data. Start with an empty personal list, two adjacent bookable hours and a separate pair reserved for the club. Pick future hours in the bot’s current bookable week and timezone. Set sufficient allowance to complete the rehearsal. If fewer than four suitable hours remain, explain the limitation and offer the fixed-clock automated rehearsal. Do not change the host clock.

Make preview messages clearly identifiable as practice. A preview must never submit a location or invite an actual early check-in. Block preview-only interaction from mutating state. Keep exact boundary tests offline. On reset clear pending messages, conversation state and caches. Reject stale inline actions from earlier runs even if a booking ID is reused. Verify by tapping a pre-reset confirmation against a newly seeded booking.

## 4. Decisions

| Decision | Basis |
| --- | --- |
| Private test first. Stop before production rollout. | Owner, 21 December 2026. Passing tests is not release approval. |
| One administrator can complete the rehearsal. | Owner, 21 December 2026. Simulate contention and other roles. |
| Local, on demand, with a token-free automated mode and optional live phone review. | Assumed. Avoids a permanent server and lets work proceed without test credentials. |
| Reset starts fresh instead of preserving sessions. | Assumed. Repeatability matters more than test history. Telegram chat history remains separate. |
| Use existing dependencies. | No new library needed for the proposed workflow. Seek approval before adding one. |

## 5. Acceptance and verification

1. From a clean checkout with Docker running and no Telegram configuration, `./playground check` succeeds twice. Assert zero real Telegram requests, no skipped required database cases and no leftover test containers. Inject a test failure and verify nonzero exit and cleanup.
2. Use synthetic sentinel values in the parent environment and a temporary .env. Prove none reach the child application. Inject wrong database identity, mismatched bot, public group, unknown sender, unrelated callback and a changed chat ID. Each fails before the corresponding unsafe action. Assert no secret appears in output.
3. With a recording transport, simulate one allowed tester, a second claimant and an unrelated sender. Verify exactly one owner after simultaneous claims. Check scheduled jobs and retries as well as button handlers. Confirm no delivery to a third party.
4. Start twice, run check alongside the live session, reset twice, tap a stale confirmation, then stop twice. Assert one live poller at most, reproducible fresh data, no stale mutation and no effect on unrelated projects. A failed reset with mismatched ownership must leave data intact.
5. Complete the [solo rehearsal](evidence/solo-rehearsal.md) with one phone when test credentials are available. Record the revision and distinguish actual Telegram results from simulations and pending candidate features. A missing live review remains visible in the report.

Run the following after implementation. The automated command supplies its own disposable database URL to the project’s PostgreSQL tests. Do not point tests at an existing deployment.

```bash
uv run ruff check app tests
uv run ruff format --check app tests
uv run mypy app
ty check app tests
./playground check
```

Include any new launcher modules in the same checks. For live acceptance use setup, start, the solo rehearsal, reset and stop in that order. Never deploy from this tool.

## 6. Out of scope

No production rollout, test accounts in the real group, changes to booking policy, feature implementation, custom Telegram client or continuously hosted staging service.

## Comments

- 21 December 2026. Extracted from the booking release plan. The command names and local workflow are proposed. No environment was provisioned by this spec.
