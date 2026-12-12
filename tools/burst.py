# tools/burst.py
"""Sends a burst of bookings as fast as it can, then reads GET /stats.

  python tools/burst.py

Every booking is for a different room and night - R7 and R8, one night each, 1 to 15 December -
so all 30 are legal under P09's exclusion constraint and nothing is refused by the booking rule.

P10 measured the notification queue with it. From P12c there is no queue to measure: every booking
writes its note in the outbox, in its own transaction, and the email service sends behind - so all
30 answer 201 however slow the mail server is, and GET /stats's four notification counters stay 0.
To see the emails catch up, start the app with HOTEL_EMAIL_SECONDS=1 and count the outbox rows
still unsent (SELECT count(*) FROM outbox WHERE NOT sent) and the emails table.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

BASE = "http://localhost:5080"
BURST = 30


def book(night: int, room: str) -> tuple[int, float]:
    body = {
        "guestName": f"Guest{night}{room}", "guestEmail": f"guest{night}{room}@example.com",
        "room": room, "checkIn": f"2026-12-{night:02d}", "checkOut": f"2026-12-{night + 1:02d}",
    }
    request = urllib.request.Request(f"{BASE}/reservations", method="POST",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request) as response:
            response.read()
            return response.status, time.monotonic() - started
    except urllib.error.HTTPError as error:
        error.read()
        return error.code, time.monotonic() - started


def main() -> None:
    print(f"Sending {BURST} bookings, one after another...")
    print()
    accepted = rejected = 0
    slowest = 0.0
    started = time.monotonic()
    for index in range(BURST):
        night, room = 1 + index // 2, "R7" if index % 2 == 0 else "R8"
        status, seconds = book(night, room)
        slowest = max(slowest, seconds)
        if status == 201:
            accepted += 1
        else:
            rejected += 1
    total = time.monotonic() - started

    print(f"Accepted: {accepted}")
    print(f"Rejected: {rejected}")
    print(f"Slowest booking: {slowest * 1000:.0f} ms" if slowest < 1 else f"Slowest booking: {slowest:.2f} s")
    print(f"Total: {total:.1f} s")
    print()
    with urllib.request.urlopen(f"{BASE}/stats") as response:
        print("GET /stats")
        print(response.read().decode())


if __name__ == "__main__":
    main()
