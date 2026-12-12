# Hotel contexts

## Words

| Word | Meaning here | Name in our code |
|---|---|---|
| Stay | Check-in to check-out, half-open: 12–14 Nov = the nights of the 12th and 13th | DateRange (check_in, check_out) |
| Reservation | Guest + room + stay + status, with an id such as R101 | Reservation (id, guest, room, stay, status) |
| Confirmed | The room is promised to this guest for these nights | ReservationStatus.CONFIRMED |
| Guest | The person who books and stays, with a name and an email (Maya, maya@example.com) | Guest |
| Room | A room the hotel sells, with a number and a type (R7 Standard, R8 Deluxe) | Room (number, type) |
| Room type | The kind of room, such as Standard or Deluxe | Room.type |
| Nightly price | What one night in a room costs; Deluxe costs more than Standard | not in code yet |
| Out of service | The room is not on sale for some days, for example R8 during repairs | not in code yet |
| Cancelled | The promise is withdrawn; the nights are free again | ReservationStatus.CANCELLED |
| Book | Ask for a room for a stay; the answer is Accepted with an id, Unavailable or InvalidDates | BookingService.reserve(guest, room, stay) |
| Cancel | Withdraw a reservation, for example Maya cancels R101 at the desk | BookingService.cancel(reservation_id) |
| Free rooms | The rooms with no Confirmed reservation sharing a night of the stay | BookingService.find_free_rooms(stay) |
| Deposit | 30% of the stay's price, taken when the guest books | not in code yet |
| Paid | The deposit was taken successfully | not in code yet |
| Declined | The payment provider refused the deposit | not in code yet |
| Confirmation message | The email or SMS that tells the guest the booking is confirmed | NotificationSender.send_confirmation(reservation) |
| Sent | The message reached the email or SMS provider | not in code yet |
| Failed | The message could not be sent; the booking stays Confirmed (R6) | not in code yet |

## Rooms

Job: knows which rooms the hotel sells.

| Word | Meaning here |
|---|---|
| Room | A room the hotel sells, with a number and a type (R7 Standard, R8 Deluxe) |
| Room type | The kind of room, such as Standard or Deluxe |
| Nightly price | What one night in a room costs; Deluxe costs more than Standard |
| Out of service | The room is not on sale for some days, for example R8 during repairs |

Rules this context owns:
- A room that is out of service is not offered to guests.
- The nightly price depends on the room type (Deluxe costs more than Standard).

Needs from other contexts: nothing.
Tells other contexts: nothing (it answers Reservations' question "which rooms exist?").

## Reservations

Job: decides whether a guest gets a room for some nights, and keeps every reservation.

| Word | Meaning here |
|---|---|
| Stay | Check-in to check-out, half-open: 12–14 Nov = the nights of the 12th and 13th |
| Reservation | Guest + room number + stay + status, with an id such as R101 |
| Confirmed | The room is promised to this guest for these nights |
| Cancelled | The promise is withdrawn; the nights are free again |
| Guest | The person who books and stays, with a name and an email |
| Book | Ask for a room for a stay; Accepted with an id, Unavailable or InvalidDates |
| Cancel | Withdraw a reservation; its nights become free again |
| Free rooms | The rooms with no Confirmed reservation sharing a night of the stay |

Rules this context owns:
- A room never has two Confirmed reservations that share a night.
- Check-out must be after check-in.
- Cancelling a reservation frees its nights for new bookings.

Needs from other contexts: the list of rooms (Rooms); from P17, a deposit taken (Payments).
Tells other contexts: ReservationConfirmed (Notifications).

## Payments

Job: takes deposits and records whether they were paid.

| Word | Meaning here |
|---|---|
| Deposit | 30% of the stay's price, taken when the guest books |
| Paid | The deposit was taken successfully |
| Declined | The payment provider refused the deposit |

Rules this context owns:
- The deposit is 30% of the stay's price.
- Only a Paid deposit can be refunded.

Needs from other contexts: the nightly price (Rooms).
Tells other contexts: nothing (it answers Reservations' "take a deposit" with Paid or Declined).

## Notifications

Job: tells guests what happened, by email or SMS.

| Word | Meaning here |
|---|---|
| Confirmation message | The email or SMS that tells the guest the booking is confirmed |
| Sent | The message reached the email or SMS provider |
| Failed | The message could not be sent; the booking stays Confirmed (R6) |

Rules this context owns:
- A failed message is recorded as Failed and never changes the reservation.

Needs from other contexts: nothing (it only listens to ReservationConfirmed).
Tells other contexts: nothing.

## Same word, different meaning

| Word | Rooms | Reservations | Payments | Notifications |
|---|---|---|---|---|
| Status | In service / out of service | Confirmed / Cancelled | Paid / Declined | Sent / Failed |
| Room | The full room: R8, Deluxe, its nightly price, whether it is out of service | Only the room number R8 on a reservation | Not used | Text in the message: "Room R8" |
| Cancel | Take a room off sale | Withdraw a reservation and free its nights | Refund a deposit | Not used |

If Notifications could set a reservation's status to Failed, one failed SMS would overwrite Confirmed and Maya would lose R7 because of a message, which breaks rule R6 (a failed message never undoes or hides a saved booking).

## Rule owners

| Card | Rule | Owner | Why this owner |
|---|---|---|---|
| 1 | A room never has two Confirmed reservations that share a night. | Reservations | It keeps every reservation of the room, so it can check them all together. |
| 2 | Check-out must be after check-in. | Reservations | The stay is its word, and it refuses wrong dates before anything else. |
| 3 | Cancelling a reservation frees its nights for new bookings. | Reservations | It keeps the reservation status; only Confirmed reservations block, Cancelled ones do not. |
| 4 | A room that is out of service is not offered to guests. | Rooms | It knows which rooms are on sale and when. |
| 5 | The nightly price depends on the room type (Deluxe costs more than Standard). | Rooms | It keeps each room's type and price. |
| 6 | The deposit is 30% of the stay's price. | Payments | Money rules belong to Payments; it asks Rooms for the nightly price. |
| 7 | Only a Paid deposit can be refunded. | Payments | It keeps each deposit's status (Paid or Declined). |
| 8 | A failed message is recorded as Failed and never changes the reservation. | Notifications | It keeps the message status, and Reservations' status is not its data (rule R6). |

## Between contexts

### Reservations → Notifications: ReservationConfirmed (event)

Sent when: a reservation is saved as Confirmed.

Fields:
- reservationId: R101
- guestEmail: maya@example.com
- roomNumber: R7
- checkIn: 2026-11-12
- checkOut: 2026-11-14

Reservations does not wait for an answer. A failed message never changes R101 (rule R6).

Never crosses: Reservations' list of reservations. Notifications never reads it.

### Reservations → Rooms: which rooms exist? (question)

Sent when: a guest searches free rooms or books a room; Reservations needs the rooms the hotel sells.

What Reservations sends: nothing today (the whole list); later the stay, so Rooms can leave out rooms that are out of service.

The answer and its fields: one entry per room on sale:
- number: R7
- type: Standard

(for example R7 Standard, R8 Deluxe). Reservations waits for the list.

Never crosses: Reservations' reservations. Rooms never learns who booked which room; Reservations never changes a room's type, price or service state.

### Reservations → Payments: take a deposit (question, from P17)

Sent when: a guest books, once the room is held (from P17, as a step of the booking saga).

What Reservations sends:
- reservationId: R101
- amount: 30% of the stay's price (Payments works it out from the nightly price it gets from Rooms)

The answer and its fields:
- reservationId: R101
- status: Paid or Declined

Reservations waits for the answer: Paid lets the booking go on to Confirmed; Declined undoes the hold.

Never crosses: card numbers and payment provider details (they stay in Payments); Reservations' list of reservations (Payments never reads it).
