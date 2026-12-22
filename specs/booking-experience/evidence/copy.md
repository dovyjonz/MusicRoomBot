# Telegram copy and acceptance fixtures

Use these English strings for the changed states. Each quoted line is a message line. Brackets denote inline buttons, one row per line. Telegram supplies the visual styling. Do not print the brackets, field names, state IDs or quotation marks. Use at most one bold heading per message. Double asterisks mark emphasis in this document only. Replace example values from the data map.

## Data map

| Visible value | Source and rule |
| --- | --- |
| Tuesday, 22 December 2026 | Booking date or cancelled occurrence date in the configured room timezone. Spell out weekday and month. Include the year in messages to distinguish old chat history. |
| 14:00–15:00 | Start from the booking or weekly slot hour on that date. End from the configured slot length, matching the calendar link. Use 24-hour time, leading zeros and an en dash. If the end falls on another date, give both dates on separate lines with “Starts” and “Ends”. |
| 14:00–16:00 | Consecutive start hours belong to one reminder group. Display a single range only when each end exactly meets the next start. For two 30-minute bookings at 14:00 and 15:00, show 14:00–14:30 and 15:00–15:30 on separate lines. Likewise list overlaps separately. |
| 13:00 | The first instant a cancellation earns a warning, here 14:00 minus 1h. Use the actual local cutoff, including its date if different. The word “before” is exclusive. |
| 3 warnings | Automatic suspension threshold from the warning service. Explain the policy without predicting a specific member’s warning count. Never show disciplinary information in a group. |
| Available actions | Derive from the viewer’s role, current ownership, booking state, date and eligible hours. A button carries the existing booking ID or slot date and hour. Always check permission server-side. |

## M1. Main keyboard and entry points

Use the exact button text, including icons, in reply keyboards, message filters and routing tests. Use the words alone in prose. Each row represents one keyboard row. A slash separates two buttons on the same row.

| Member | Club leader |
| --- | --- |
| 🎵 Book a slot | 🎵 Book a slot / My bookings |
| My bookings / 📅 Schedule | Club slots / 📅 Schedule |
| Equipment / Rules | Equipment / Rules |

Prepend a single “📍 Send location” row when the member has a current booking with no absence reported, matching get_main_menu_kb. Append a full-width “Admin” row for admins. The separate location keyboard and inline location prompt use “📍 Send location” too. The inline action opens the location request. Only receiving a location can verify attendance.

| State | Copy |
| --- | --- |
| “Send location” arrives as text during a booking | Open Telegram on your phone. Allow location access, then tap Send location. |
| Inline location prompt | Tap Send location on your keyboard to check in. |
| Gift setup expired | This gift request expired. Open My bookings to try again. |
| No active booking | You can check in when your booking starts. Open My bookings to check the time. |
| /start for an approved member | See M2. Keep the existing access checks. |
| Entry headings | 🎵 Book a slot, My bookings, Club slots, 📅 Schedule, Equipment requests, Rules, Admin panel. Preserve the existing contents and role checks below these headings. |

### M2. Returning to the chat

> **🎵 Music Room**  
> 1 of 2 bookings this week
>
> Tuesday, 22 December 2026  
> 14:00–15:00

Use the actual count and limit for the bookable week. For a limit of 1 use “1 booking this week” when full. The count includes completed bookings. At the Sunday rollover use “next week” until Monday. For zero bookings use “No bookings this week. Tap Book a slot to choose a time.” Preserve the limit on a separate line, for example “You can book up to 2 slots.”. Do not repeat the menu or announce admin mode. The keyboard shows the available actions.

### M3. Choosing a time

> **🎵 Book a slot**  
> 1 of 2 bookings this week
>
> [Tuesday, 22 December 2026]  
> [Friday, 25 December 2026]

After a date tap, edit the same message. One tap on a time books it, so make that consequence visible before the tap.

> **Tuesday, 22 December 2026**  
> Tap a time to book it.
>
> [14:00–15:00]  
> [15:00–16:00]  
> [Choose another day]

Only list bookable dates and times. The dates shown here illustrate a separate availability fixture before the bookings in R1. A stale date must never silently select the same weekday next week.

| State | Copy and recovery |
| --- | --- |
| Nothing available in the bookable week | No slots available this week. Check again later. Use “next week” after rollover. |
| Date filled while open | No slots left on Tuesday, 22 December 2026. [Choose another day] |
| Time taken | Someone booked that time. Choose another time. Show refreshed choices, or the filled-date state. |
| Old picker | This list is out of date. [Choose another day] |
| Weekly limit reached | You’ve reached your weekly limit. Open My bookings to see your times. Use the actual limit and week. For 1 use “You’ve used your only booking this week.” |

### M4. Schedule

Show **📅 Schedule** once, then dated headings and the existing booked entries with ranges. Replace decorative dividers with a blank line. For an empty date use “No bookings on this date.” A day without bookings does not promise access. Keep the current schedule’s permissions and owner visibility. This is separate from the anonymous release posts.

### M5. Check-in

For a session beginning at 14:00 with an 11-minute check-in window, send this with the location keyboard.

> **📍 Check in by 14:10**  
> Tuesday, 22 December 2026  
> Tap Send location when you’re at the Music Room.

Show the last accepted minute. Calculate the cutoff from the start of the booking chain plus `late_minutes`, then subtract 1 minute for display only. Use “by” so the whole displayed minute is included. With an 11-minute window, 14:10:59 is still on time and 14:11:00 is too late. Use the same display time on retries. Do not add a second check-in prompt or put the location button on an advance reminder.

| State | Private reply |
| --- | --- |
| Verified | ✅ Checked in |
| Repeat location after verification | You’re already checked in. |
| Outside the room’s accepted radius | Move closer to the Music Room and tap Send location again by 14:10. |
| Absence recorded | ⚠️ Check-in closed. You were marked absent. Contact an admin if you think this is a mistake. |
| Location check unavailable | We can’t verify your location. Contact an admin for help with check-in. |

Keep the admin distance check separate. Pair a member’s retry instruction with its keyboard in the same reply. Avoid blank messages sent just to display a keyboard.

## Private messages

Use two bookings on Tuesday, 22 December 2026 at 14:00 and 15:00, length 60 minutes, and a local clock. Each scenario starts from that fixture unless specified. Set reminder_hours to 2 unless a case specifies otherwise.

### R1. Earlier reminder, delivered at 12:00

> **🔔 Booking reminder · 14:00–16:00**  
> Tuesday, 22 December 2026
>
> Can’t make it? Cancel the 14:00 booking before 13:00 to avoid a warning.
>
> [Manage booking]

For a single booking use “Can’t make it? Cancel before 13:00 to avoid a warning.” Omit the entire cancellation paragraph at or after the cutoff. With reminder_hours set to 1, test delivery at 13:00 and at 13:14. Both omit the deadline. At 13:15 the earlier reminder is outside the delivery window. Show each hour’s actual consequence in the cancellation prompt. Never promise that one deadline applies to both hours.

### R2. Final reminder, delivered at 13:45

> **🔔 Your session starts at 14:00**  
> Tuesday, 22 December 2026  
> 14:00–16:00
>
> At the Music Room, tap Send location when check-in opens.
>
> [Manage booking]

Use the scheduled start even on a delayed delivery. For both reminders, if a single range would hide a gap, overlap or date change, use the separate intervals from the data map. In R1 use “🔔 Booking reminder” alone as the heading in that case. Do not say “in 15m” when only 8m remain.

### B1. My bookings

> **My bookings**
>
> [Tue, 22 Dec 2026 · 14:00–15:00]  
> [Tue, 22 Dec 2026 · 15:00–16:00]

Use one full-width button per booking, earliest first. In this list only, abbreviate the weekday and month to keep the complete date and time range on one line. Do not repeat the list in the message body or prefix each row with “Manage”. Each button opens B2 for its own booking ID, even when a reminder grouped the hours. Preserve the existing visible booking query and rollover handling. A multi-slot reminder opens this list. A single-slot reminder opens B2 directly. For an empty list use C3.

### B2. Selected booking

> **Your booking**  
> Tuesday, 22 December 2026  
> 14:00–15:00
>
> [Swap booking]  
> [Gift booking]  
> [Add to calendar]  
> [Cancel booking]  
> [My bookings]

Preserve action availability and the calendar destination. Keep cancellation separate from the other actions. Hide actions the member cannot take.

### B3. Ordinary booking success

> **✅ Booking confirmed**  
> Tuesday, 22 December 2026  
> 14:00–15:00
>
> [Book next hour]  
> [Add to calendar]

Only offer the next hour when available under the existing rules. For a non-hourly duration use “Book 15:00–15:30” with the actual next range. After a consecutive booking, show the combined range if both bookings still belong to this member and are contiguous. Otherwise show only confirmed intervals the member owns. Keep the calendar link consistent with the displayed time.

### C1. Confirmation at 12:59:59

> **Cancel this booking?**  
> Tuesday, 22 December 2026  
> 14:00–15:00  
> Cancel before 13:00 to avoid a warning.
>
> [Cancel booking]  
> [Keep booking]

### C2. Confirmation at 13:00:00 or later, before the start

> **⚠️ Cancel this booking?**  
> Tuesday, 22 December 2026  
> 14:00–15:00  
> Cancelling now counts as a warning. At 3 warnings, your access is suspended.
>
> [Cancel booking]  
> [Keep booking]

Use the actual suspension threshold. The prompt explains the rule. Only the separate warning notification reports the recorded outcome. The warning reason is “Cancelled 1h or less before the booking”.

### C3. Result and recovery

| State | Message | Action |
| --- | --- | --- |
| Committed | ✅ Booking cancelled | Show the selected date and range, then [My bookings]. Keep the existing separate warning or suspension notice when applicable. |
| Empty list | No bookings yet. Tap Book a slot to choose a time. | Use the existing main menu. |
| Removed, transferred, expired or inaccessible booking | This booking is no longer available. | [My bookings] |
| Already started | This booking has started, so you can’t cancel it. | [My bookings] |
| Confirmed rollback | We couldn’t cancel this booking. Check your bookings and try again. | [My bookings] |
| Outcome uncertain | We couldn’t confirm the cancellation. Check your bookings before trying again. | [My bookings] |

“Keep booking” returns to the selected booking without modifying it. After suspension, use the existing access guidance instead of offering a blocked action.

## Public availability and private responses

### P1. One released hour

> **🎵 Slot available**  
> Friday, 25 December 2026  
> Wait for booking confirmation before entering.
>
> [⚡ Book 18:00–19:00]

### P2. Two released hours

> **🎵 Slots available**  
> Friday, 25 December 2026  
> Wait for booking confirmation before entering.
>
> [⚡ Book 18:00–19:00]  
> [⚡ Book 19:00–20:00]

After one claim render P1 with the remaining range. When no hours remain, remove the buttons and show “These slots are no longer available” with the date. For a single original slot use “This slot is no longer available”. This avoids claiming that a closed or expired hour was booked.

### P3. Private callback responses

| Result | Text |
| --- | --- |
| Successful claim | Booking confirmed. Friday, 25 December 2026, 18:00–19:00. |
| Taken, started, outside hours or expired | This slot is no longer available. Tap Book a slot to choose another time. |
| At the limit | You’ve reached your weekly limit. Open My bookings to see your times. |
| No access | You can’t book right now. Send /start to check your access. |
| Busy or weekly reset | Bookings are paused briefly. Try again in a moment. |
| Unknown result | We couldn’t confirm your booking. Check My bookings before trying again. |

For a group button, show the response only to the person who tapped it. Keep success brief and use a dismissible alert when someone needs to act on an error. Never include a name in a group edit.

Keep the existing private leader and admin navigation. A successful dated cancellation can say “Club slot cancelled” followed by the date and range. A repeated request can say “This club slot was already cancelled. Check the schedule for other dates.” Never promise a group post was delivered.

## Review on a phone

Read each first line on its own as a notification preview. Then read the messages in sequence. A member should be able to identify the date, the exact hour affected, the consequence and the next action without the previous message. Check the longest weekday and month, a two-slot chain, a 30-minute slot, a year boundary, and the late cancellation warning. No clipped action labels, extra icons, redundant headings, names in public updates or unexplained internal terms. Use native Telegram rendering, with one action per row where labels could compete for space.
