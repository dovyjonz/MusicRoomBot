# Telegram interface and writing guide

Use this guide when adding a feature or changing bot copy. It records the design direction agreed on 21 December 2026. Some changes are still planned. See the [first batch](../specs/booking-experience/spec.md) and [message examples](../specs/booking-experience/evidence/copy.md) for exact states.

## Where actions belong

Keep the reply keyboard stable. Use short nouns for destinations and verbs for actions. A slash separates buttons on the same row.

| Member | Club leader |
| --- | --- |
| 🎵 Book a slot | 🎵 Book a slot / My bookings |
| My bookings / 📅 Schedule | Club slots / 📅 Schedule |
| Equipment / Rules | Equipment / Rules |

Prepend **📍 Send location** for a current booking with no reported absence. Append **Admin** for admins. Keep the visible label and the handler’s text filter in sync. Verify permissions independently.

Put actions next to the thing they affect. A reminder opens existing booking controls. A pending gift belongs in My bookings. A watch belongs beside the date or time being watched. A new feature rarely needs a permanent menu button.

## How messages behave

| Situation | Telegram behaviour |
| --- | --- |
| Choosing a date, opening details or confirming a change | Edit the current private message. Give a clear way back. |
| Reminder or time-sensitive check-in | Send a new message. Lead with the time or deadline so the preview is useful. Keep the reminder intact when management opens. |
| Choosing a booking | Show one full-width dated button per booking, earliest first. Avoid repeating the list above the buttons. |
| Public availability | Group adjacent releases when possible. Give each hour its own button. Edit the post as availability changes. Keep identities and reasons private, including after the last claim. |
| Personal result of a group action | Respond privately to the tap. Use a brief acknowledgement for success and an alert when the member needs recovery instructions. |
| Error or empty state | Explain what happened and offer the next useful action. Recheck old buttons against current data. |

## Writing and visual cues

- Write in English, sentence case, with short active sentences. Lead with the task or result. Use one clear heading and omit generic introductions, internal terms and repeated instructions.
- A **slot** is available to book. A **booking** is a reservation. A **session** can span consecutive bookings. Use “Book” on public buttons. Keep “Flash Book” internal.
- Use icons as landmarks. 🎵 signals booking availability, 📅 schedule, 📍 location, 🔔 reminders, ⚡ immediate booking, ✅ success and ⚠️ a consequence that needs attention. Reserve 🔧 for maintenance and 🚫 for restricted access. Use at most one per heading or button. Leave routine rows plain. Text must carry the full meaning without icons.
- Prefer en dashes for ranges. Use em dashes sparingly. Keep to one middle dot per line. Use compact durations such as 15m. Avoid countdowns in messages that will go stale.
- Name the affected booking and consequence before a destructive action. Use **Cancel booking** and **Keep booking**. If the consequence changes while the prompt is open, ask again.

## Dates and cutoffs

Use the configured room timezone. Show “Tuesday, 22 December 2026” and “14:00–15:00”. In list buttons use “Tue, 22 Dec 2026 · 14:00–15:00”. Combine only touching intervals into a continuous range. Bind date choices to the displayed date so an old button cannot move a booking into another week.

| Case | Member sees | Actual rule |
| --- | --- | --- |
| Check-in opens at 14:00 with an 11-minute window | 📍 Check in by 14:10 | Display the exclusive cutoff minus 1 minute. Accept through 14:10:59. Close at 14:11:00. Use the same wording on retries. |
| Cancellation for a 14:00 booking | Cancel before 13:00 to avoid a warning. | The warning applies at 13:00 exactly. Show the actual cutoff with “before”. |

The check-in adjustment is for display only. Derive it from the configured window. Never subtract a minute from enforcement or unrelated deadlines.

## Before shipping

Read the notification preview, then open the message without earlier chat context. Test a narrow phone, a stale button, a role without access, a date rollover and an unsuccessful action. Check that the keyboard routes correctly, the right person sees the result and no message implies permission to enter without a confirmed reservation. Present changed Telegram strings for owner review before committing.
