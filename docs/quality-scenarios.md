# Quality scenarios

## Stakeholders

| Who | What they care about |
|---|---|
| Guest | Finds a free room quickly; never loses a booking |
| Receptionist | Never promises one room twice; can cancel at the desk |
| Hotel manager (domain expert) | Knows the rules; wants deposits and SMS soon |
| Development team | Can change one area without breaking the others |
| Email/SMS and payment providers | Outside systems that can be slow or down |

## S3 · Availability: a failed message keeps the booking

| Part | S3 |
|---|---|
| Source | The email provider |
| Stimulus | It stops answering |
| Environment | For 10 minutes, during normal bookings |
| Artifact | BookingService.Reserve and the notification sender |
| Response | Every valid booking is still Accepted and saved; the failed message is reported |
| Measure | 0 lost bookings; every failed message is counted |
| Checked in | P04 (R6 test, done) and P10 |

## S1 · Performance: the free-room search stays fast

| Part | S1 |
|---|---|
| Source | 200 guests |
| Stimulus | They search free rooms for 12–14 Nov |
| Environment | Within one minute, during normal operation |
| Artifact | The free-room search in BookingService (find_free_rooms) |
| Response | Every guest gets the correct list of free rooms |
| Measure | p95 response ≤ 1 second (95 of every 100 searches answer within 1 second) |
| Checked in | P08 (cache), P23 (load test) |

## S2 · Data integrity: no double booking

| Part | S2 |
|---|---|
| Source | 100 pairs of guests |
| Stimulus | Both guests of a pair book the same room for the same nights |
| Environment | At the same moment (concurrent requests) |
| Artifact | BookingService.reserve and the reservation store |
| Response | One guest of each pair gets Confirmed; the other gets Unavailable |
| Measure | Exactly 1 Confirmed reservation per pair; 0 double bookings |
| Checked in | P09 |

## S4 · Security: a guest sees only their own reservations

| Part | S4 |
|---|---|
| Source | A guest |
| Stimulus | Tries to read another guest's reservation |
| Environment | 100 attempts, during normal operation |
| Artifact | Reading a reservation (the "view a booking" request) |
| Response | Every attempt is refused; the other guest's data is not shown |
| Measure | 0 reservations shown to the wrong guest out of 100 attempts |
| Checked in | P21 |

## S5 · Modifiability: SMS confirmations

| Part | S5 |
|---|---|
| Source | The hotel manager |
| Stimulus | Asks for SMS confirmations as well as email |
| Environment | At development time |
| Artifact | The notification sender (NotificationSender and its implementations) |
| Response | A new sender class is added; BookingService is not edited |
| Measure | 0 edits to BookingService; at most 2 files change |
| Checked in | P04 (SMS sender, done) |

## S6 · Sustainability: less energy per search

| Part | S6 |
|---|---|
| Source | The development team |
| Stimulus | Changes the free-room search (for example adds a cache) |
| Environment | The same 1,000 searches, run before and after the change |
| Artifact | The free-room search in BookingService |
| Response | The same correct results, using less energy |
| Measure | At least 20% fewer watt-hours per 1,000 completed searches |
| Checked in | P08, P24 |
