# Private testing with one admin

Follow the [testing environment spec](../spec.md). Use the [booking copy fixtures](../../booking-experience/evidence/copy.md) for expected member-facing states. These are candidate acceptance checks. Until a feature is implemented, report it as pending rather than simulating its success.

## Solo rehearsal

Use one Telegram account. Give it ordinary booking access and leadership of a fictional club. Room admin privileges are optional for the leader flow. The tester can be a production admin without holding that role in the test database.

| Step | What to verify |
| --- | --- |
| Open the test bot and send /start | Check the bot identity, menu and week. Open My bookings while empty. Book two adjoining future hours and check the two buttons and calendar times. |
| Review the cancellation prompt | Open the second booking, choose Keep booking and verify both remain. Cancel it, then check that only that hour is released in the private group. |
| Release two club hours | Start with a fresh fixture and two adjacent club hours. Cancel each dated occurrence as leader. Expect one anonymous post with two buttons. |
| Claim both hours | Use the same account to book one hour from the group and the other through Book a slot. Start with enough weekly allowance. Verify the post loses one button, then both. Check the schedule and My bookings. |
| Review reminders and check-in | Run `./playground remind` after booking a future hour. Check that management opens separately. Inspect the check-in keyboard on a phone using the private preview. Test precise time and location decisions offline. |

If a second admin is available, give them ordinary member access in the test database and repeat the claim from their account. No extra accounts or volunteers are required.

## Automated scenarios

- Use the [dispatcher test pattern](../../../tests/test_routing_06.py) for ordinary member, leader, admin and denied access. Test a stale button after a transfer and the Sunday rollover.
- Use [independent PostgreSQL sessions](../../../tests/test_booking_concurrency_postgres.py) for two simultaneous claims on one hour. Assert exactly one booking, private loser feedback and a usable neighbouring button. Repeat the same cancellation twice.
- Use controlled clocks for both reminders, the cancellation cutoff and the check-in grace minute. Exercise the actual scheduler job functions with simulated recipients. No waiting for Sunday or deliberate warnings against real accounts.
- Test failed message edits, missing test configuration and an unexpected destination. Assert no external calls escape the test boundary. Keep suspension and group removal tests entirely on the recording transport.

## Release decision

Report the tested revision, scenarios passed, failures, skips and any live observations separately. Keep the deployment on hold until the owner explicitly approves that candidate. If a fix changes a reviewed flow, repeat its checks first.
