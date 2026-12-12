# A clash, reported

Observed on this machine on 2026-12-12, after `docker compose down -v` and `up -d --wait` for the new columns and the clashes table. Maya booked R7, 12-14 November: `201 R101`; then the three bodies in docs/requests/ went to `PUT /reservations/R101/special-request` with curl.exe, in this order. Checks before: `python -m unittest` 45 tests OK, "Contracts: 3 kept, 0 broken." (48 green).

| Edit | Based on | Stored then | Answer |
|---|---|---|---|
| Maya's phone: late checkout (maya-late-checkout.json) | {} | {} | 200, version {"A":1} |
| Maya's phone: early check-in (maya-early-check-in.json) | {} | {"A":1} | 409 VersionStale: older |
| The tablet: extra bed (front-desk-extra-bed.json) | {"B":1} | {"A":1} | 409 EditClash: kept both |

`GET /reservations/R101` afterwards: `{"id":"R101","room":"R7","checkIn":"2026-11-12","checkOut":"2026-11-14","status":"Confirmed","specialRequest":"late checkout","version":{"A":1}}`. R101 still said "late checkout"; the clashes table held both requests for the front desk:

```
 reservation_id | kept_request  | kept_version | other_request | other_version
----------------+---------------+--------------+---------------+---------------
 R101           | late checkout | {"A": 1}     | extra bed     | {"B": 1}
```

With a timestamp instead, the tablet's clock - 200 ms fast - would have won, and the late checkout would have disappeared without an error or a log line.

## The same two edits, decided by a clock instead - worked out, not observed

| Edit | Stamped | Kept |
|---|---|---|
| Maya's late checkout, machine A | 10:00:00.04 (A's clock is right) | late checkout |
| The tablet's extra bed, machine B | 10:00:00.20 (B's clock runs 200 ms fast) | extra bed |
| Last write wins keeps | the larger stamp: .20 | "extra bed" - and "late checkout" is gone, with no error and no log line |

## The other answers, tried on the same R101

- The late checkout sent again with `basedOn {}` (its reply lost): 200, `{"A":1}` - the stored text is already the one it asks for, nothing written.
- The tablet's extra bed sent again: 409 EditClash, and the clashes table still had 1 row (`ON CONFLICT DO NOTHING`).
- `basedOn {"A":5}`: 400 InvalidRequest, "basedOn counts changes on machine A that machine A never made."
- `specialRequest ""`, and a body that is not JSON: 400 InvalidRequest with the edit's own detail. R999: 404 NotFound.
- The front desk deciding, based on everything it has seen - `{"A":1,"B":1}`, "late checkout and an extra bed": 200, version `{"A":2,"B":1}` (newer: every counter kept, then A + 1).
- The edit of a cancelled reservation (R103, after `DELETE`): 404 NotFound - only a Confirmed reservation takes a special request.
