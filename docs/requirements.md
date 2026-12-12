# Requirements: hotel booking app, version 1

## R1 · Search
A guest or receptionist can list the rooms that are free for given dates.
Check: empty hotel, 12–14 November → R7, R8.
Proof: Free rooms 12-14 Nov: R7, R8

## R2 · Book
A guest or receptionist can book a free room. The app answers with a reservation id.
Check: Maya books R7 for 12–14 November → Accepted R101.
Proof: Maya books R7 12-14 Nov: Accepted R101

## R3 · No clash
A room never has two Confirmed bookings on the same night. Check-out must be after check-in.
Check: Omar asks for R7 on 13–15 → Unavailable. 15–15 → InvalidDates.

More examples:
- Maya R7 12–14 → Confirmed (already booked: nights of the 12th and 13th)
- Omar R7 13–15 → Unavailable (night of the 13th)
- Nora R7 14–16 → Accepted (no shared night: Maya checks out on the 14th)
- R8 is already booked for 20–22 November. Request R8 22–24 → Accepted (check-in on the 22nd, the old guest's check-out day; no shared night)
- R8 is already booked for 20–22 November. Request R8 19–21 → Unavailable (night of the 20th is shared)

Proof: Omar books R7 13-15 Nov: Unavailable
Proof: Omar books R8 15-15 Nov: InvalidDates

## R4 · Cancel
A booking can be cancelled. It is kept as Cancelled and no longer blocks the room.
Check: Maya cancels R101 → R7 is free again for 12–14.
Proof: Maya cancels R101: True, then Free rooms 12-14 Nov: R7, R8

## R5 · View
A booking can be looked up by its id.
Check: R101 → Maya, R7, 12–14 November, Confirmed.
Proof: Maya cancels R101: True (BookingService.cancel finds R101 with store.find("R101") before cancelling it; the demo has no separate "view" line in version 1)

## R6 · Failed message
If the confirmation cannot be sent, the booking stays saved and Accepted, and the failure is reported.
Check: the sender fails ("The mail server is down.") while Maya books R7 for 12–14 November → Accepted R101, notification_failed is True, and the store still has 1 reservation.
Proof: test_a_failed_confirmation_keeps_the_booking passes (`python -m unittest -v`).
P12c changes R6 (ADR-008): the confirmation is no longer sent inside the booking - it is a row in the outbox, written in the same transaction that confirms the booking, and the email service sends it later, at least once and recorded once. A confirmation that cannot be *sent* never touches the booking (the note waits in the outbox or the broker); a note that cannot be *written* fails that step, which rolls back and is driven on again at the next start. Proof: test_a_confirmation_that_cannot_be_written_fails_the_booking, test_outbox.py, and docs/outbox-trace.md.
