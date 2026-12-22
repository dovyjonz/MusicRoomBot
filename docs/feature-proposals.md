# MusicRoomBot feature proposals and decisions

Updated 21 December 2026. **S2 is implemented.** The remaining sections describe product decisions and proposals for discussion. Suggested numbers are starting points unless explicitly agreed. See the [bug-fix spec](../specs/bug-fixes/spec.md) for earlier fixes.

## Shared rules

Use the [Telegram interface and writing guide](telegram-ux.md) when placing new controls and drafting member-facing messages.

- Every session needs a recorded personal booking or club reservation. An availability message never authorizes entry. Only offer full hours that have yet to start. No partial bookings, early entry or public “room is free now” messages.
- Announce released hours anonymously. Show the date, time and booking action. Keep names, clubs and reasons private. Check eligibility and availability again when someone acts. Update all affected messages when a slot is taken.
- **F2** determines who can book. **S6** determines how interested members hear about a release and, if approved, how competing requests are resolved. Use the same rules in the schedule, group chat and private messages.
- Members and clubs can use the room during breaks. Semester changes never close it. Maintenance (S8) overrides booking, attendance and release notifications for the affected hours.

## Core features

### F1. Club attendance with rotating participants

**Direction pending admin input.** Clubs use consecutive hours for group rehearsals, individual practice or a mix. A single check-in at 18:00 may say nothing about who is responsible at 19:00. Requiring leaders to enter a schedule of participants for every rehearsal would add too much work.

- Let attendees check themselves in for the active club reservation using location verification. A printed QR code inside the room can open the flow. The code alone proves no attendance.
- A representative could cover a continuous rehearsal. If responsibility changes, the next person checks in for their hour. Decide how attendees indicate which hours they cover. Record the club, date, hours, representative and check-in time with the personal allowance question left open.
- Remind leaders before a session and offer to release unused hours for that date via S3. If check-in is missing, alert leaders and admins. **Do not assume the next hour is unused.** Automatic release remains undecided, especially when another rehearsal may follow. Avoid automatic personal penalties for leaders.
- Show verified, missed, cancelled and excused sessions in **Admin → Clubs → Attendance**, with representative details and a four-week or semester view. Exclude advance cancellations and maintenance from the attendance-rate denominator. Distinguish missed check-ins from confirmed vacancy.
- Before rollout, verify recurring slots are linked to the right clubs and that each club has leaders.

**Ask club leaders and admins**

1. Must participants have personal Music Room membership? Who holds the keys and takes responsibility for each session?
2. Can any approved member check in, or should leaders maintain a club roster? Could club-only members check in without personal booking privileges?
3. Is individual practice permitted during club hours? If so, does it count toward F2 limits?
4. How should handovers work, and who can confirm release of a later hour after a missed check-in?

### F2. Standard and bonus bookings

**Supported direction.** Preserve two advance hours per week. Bookings within 24 hours of the start and slots offered through Flash Book qualify for the standard-limit exemption. This includes Flash Book releases further than 24 hours away. Apply the bonus allowance first so qualifying bookings preserve the member’s advance allowance. Every booking still counts toward the daily and overall weekly ceilings.

| Proposed setting | Semester | Break |
| --- | --- | --- |
| Standard hours per week | 2 | 6 |
| Total hours per week, including bonuses | 4 | 6 |
| Hours per day | 2 | 2 |
| Bonus availability | From Monday 08:00 after Sunday 22:00 opening | Unnecessary at equal limits |

Example under the semester proposal — a member who books a same-day hour on Tuesday and claims a Friday Flash Book release has used two of four total hours and still has both standard hours available. A third hour on the same day remains unavailable. Completed hours count. A released future hour restores the allowance it used.

Show standard and total usage, the daily cap and when bonus eligibility begins. Make limits configurable. A delayed start prevents members from immediately using Monday’s proximity to take extra hours on Sunday night. Coordinated cancellations could still exploit Flash Book eligibility. The overall ceiling limits the benefit.

### F3. Optional early check-out

**Agreed.** Check-out stays optional. Forgetting it carries no penalty. Offer **Check out early** on the successful check-in message and in **My bookings**. No additional location check is needed.

- Confirm the departure and show any subsequent full hours that would be released. Preserve the current hour in history and count it toward the allowance. Record the departure time. Treat missing check-outs as unknown durations.
- If someone booked 14:00–16:00 and leaves at 14:35, only 15:00–16:00 can be released. Restore its allowance and use anonymous Flash Book and S6 alerts. For a single hour, record departure only. Never invite the next member or club to enter early.
- Track reported durations, full hours recovered and how many were rebooked. Optional reports alone cannot establish average use across all sessions.

**Open** — consider waiving late-cancellation warnings for verified attendees releasing a subsequent hour. Monitor repeated releases before adding restrictions. Revisit mandatory check-out later only if the value of more complete data justifies the extra step.

### F4. Suspensions and warnings

**Current behaviour.** The [warning service](../app/services/warning_service.py) suspends members at three warnings using a 1, 3, then 6-month progression. Bans already release future reservations and remove group access. Expiry clears active warnings and the ban. Members currently contact an admin to regain access.

**Proposed member experience.** Explain the violation, how to avoid repeating it, active warning count, expiry dates where applicable, next consequence and appeal options. Preserve disciplinary history.

## Additional proposals

### S1. Release future hours after a personal no-show

When the check-in deadline passes, retain the absence and warning history. Tell the original holder what they have forfeited, and explain this consequence in the check-in reminder. A missed check-in alone does not establish that the room is empty.

For a missed 14:00–16:00 reservation at 14:11, release only 15:00–16:00 through anonymous Flash Book and S6. A missed single hour generates no availability post. Club sessions follow F1 separately.

### S2. Booking history and admin statistics — implemented

Weekly reset preserves past bookings. **Admin → System → Stats** covers capacity, occupancy by weekday and hour, member and club hours, and attendance. Earlier deleted records cannot be recovered by this change alone.

**Proposed follow-up.** After four to six regular teaching weeks, review hours per member, share at the cap, concentration among the top 10%, repeat participation and time to reclaim released slots. Measure unsuccessful demand separately, including distinct members who tried to claim taken slots and repeatedly ended up with no bookings. Successful bookings alone cannot show who wanted access. Use aggregate reporting.

### S3. Anonymous club cancellation announcements

When a leader cancels an occurrence or an admin releases a club reservation, announce only bookable future hours in the current booking window. Group consecutive hours in one post with separate actions. Update the post as hours are claimed. Suppress announcements during bulk schedule changes and maintenance.

> 🎹 New slots available!\
> Friday, 18 December\
> [Book 18:00–19:00] [Book 19:00–20:00]

### S4. Pending swaps and gifts

**Agreed — dedicated view and slot-based expiry.** Show **My bookings → Pending offers (count)** whenever active offers exist, including when a recipient has no bookings. Separate received offers (accept or decline) from sent offers (withdraw). Show both hours for a swap. Expose a pending gift and withdrawal on the booking itself.

Withdrawal leaves the original booking intact and allows a new offer. Notify the other party of the outcome. Expire an offer when its earliest involved slot starts, with no arbitrary response deadline. Invalidate conflicting offers when bookings are cancelled or transferred. Clean up stale offers automatically and explain outdated buttons. Keep resolved offers out of the active view.

### S5. Semester management

**Proposed dashboard** under **Admin → System → New semester**. Admins can update the roster and club schedules independently as information arrives.

- Preview CSV additions, returning members and proposed removals. Review affected members and confirm before revoking access, removing anyone from chat or sending notices. Respect bans and retain historical accounts, including inactive records.
- Review club leaders and recurring hours. Allow individual edits or a separately confirmed bulk clear when rebuilding the timetable. Suppress intermediate Flash Book and S6 messages.
- Link to warning and ban management. Do not reset either automatically. Semester rollover never suspends bookings.

### S6. Availability alerts and fair allocation

Let members watch a date or specific hours even when other hours are available. **My alerts** lists and removes watches. End a watch after a matching booking, the watched period or loss of access. Skip alerts the recipient cannot act on under F2.

Notify eligible watchers privately alongside the anonymous public announcement for member cancellations, S1, S3, F3 and other actual releases. Suppress maintenance and interim timetable edits. Watching grants no exclusive access.

**Allocation remains open.** Immediate Flash Book awards the slot to the first successful booking. It is simple but favours fast responders. A FIFO queue rewards early sign-up and can delay reuse. A random draw gives applicants equal odds. Usage priority helps members without hours, while weighted draws are harder to explain.

**Candidate for admin discussion**

- For an opening over an hour away, offer the same **Request slot** action in chat and DMs for five minutes. Prevent direct booking or stale Flash Book buttons from bypassing registration.
- Requesting commits the applicant to attend if selected. Recheck eligibility, prioritize the fewest weekly hours including completed sessions, draw randomly among ties, assign once and notify applicants. If nobody qualifies, restore ordinary Flash Book.
- For urgent openings, use immediate Flash Book. S1 normally falls here. Discuss the precise cutoff, whether to disable registration during breaks and whether to prioritize only members with zero hours. Giving everyone a first chance before seconds is tentative. Extending that principle to Sunday opening is a separate F2 decision.

### S7. Room issues and known problems

**Agreed direction.** Keep direct messages and group reports available. Add **Report an issue** to the main menu and check-in confirmation. Encourage reporting pre-existing issues before practice. No active personal booking is required.

- Collect a category (damage, missing equipment, cleanliness, technical or other), description and optional photo. Send admins the reporter, time, current and preceding personal or club booking context. Context never establishes blame or triggers a warning.
- Admins can log reports received elsewhere, dismiss or resolve them, publish an edited notice, or initiate S8. Keep reporter identity, original submissions and booking context private.
- Show only approved active notices in the booking menu, such as a broken piano pedal. Remove notices on resolution. Minor issues need no group broadcast or closure.

### S8. Maintenance closures (High Impact, Medium Effort)

The room stays open to members and clubs between semesters. Admins close it separately through **Admin → System → Room availability**.

- **Schedule maintenance or close immediately.** Enter a reason and an optional reopening time. Preview affected member bookings and club reservations before confirming. Announce the closure in the members chat and notify affected members and club leaders directly.
- **For a known interval**, cancel overlapping member bookings without penalty and suspend only the affected club occurrences. Keep recurring schedules intact.
- **For an indefinite closure**, interrupt any session in progress and suspend future reservations. Cancel them without penalty as their start times arrive during the closure. Restore remaining suspended reservations when the room reopens.
- **While closed**, label affected hours as maintenance. Block new reservations, invalidate affected swaps and gifts, and suppress attendance checks, no-show penalties, Flash Book posts and S6 alerts for those hours. Preserve booking history and exclude maintenance cancellations from booking limits.
- **Reopen** automatically at the scheduled time or manually. Announce reopening with a booking button and remind members that a confirmed reservation is required.

## Agreed small improvements

All three are on the backlog. Implementation is on hold.

1. **Show the cancellation penalty before confirmation.** The [current prompt](../app/bot/handlers/my_bookings.py) asks only whether to cancel. The [service](../app/services/booking_service.py) issues a warning at **60 minutes or less**, including exactly one hour. For a 15:00 booking, say “Cancel before 14:00 to avoid a warning.” Once inside the window, state the consequence explicitly. Recheck on confirmation if the deadline passed while the prompt was open.
2. **Add Manage booking to reminders.** The [existing reminders](../app/services/reminder_service.py) are text-only. Open the existing booking controls directly, letting members choose the right hour in a chain. Keep the confirmation step. Start with the earlier reminder, when timely cancellation is still possible.
3. **Show the full date and session range.** Use “Tuesday, 22 December · 14:00–16:00” for a two-hour reminder instead of a list of start times. Show each booking’s date and end time in its details. Keep individual hours actionable.

## Suggested sequence

- Start with cancellation clarity and reminders. Reuse anonymous release messages across S1, S3 and F3.
- Prioritize S8 ahead of S5. S4 can proceed independently. S7 can use S8 once available.
- Confirm F2 limits before deciding S6 allocation. Review F1 with club leaders before automating penalties or releases. S2 is complete.
