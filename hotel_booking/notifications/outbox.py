"""P12c Step 2: the transactional outbox and its relay.

The fact "somebody must be told" is a row in the outbox table, written on the booking's own session,
so it commits with the booking or not at all. The relay, a loop in the app on its own connection,
publishes the oldest unsent note to the broker and only then marks it sent.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import date
from typing import Callable, Protocol

from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from hotel_booking.notifications import Confirmation

# The one kind of note the hotel writes today.
CONFIRMED_EVENT = "BookingConfirmed"


@dataclass(frozen=True)
class Note:
    """One outbox row as the relay and the email service see it. payload is the jsonb as text."""
    id: int
    event: str
    reservation_id: str
    payload: str

    def confirmation(self) -> Confirmation:
        """The Confirmation the note was written from, for the email sender."""
        fields = json.loads(self.payload)
        return Confirmation(fields["reservationId"], fields["guestEmail"], fields["room"],
                            date.fromisoformat(fields["checkIn"]), date.fromisoformat(fields["checkOut"]))


class BrokerUnavailable(Exception):
    """The broker did not answer. Raised by the broker file, so nothing else needs to know it is Redis."""


class Outbox(Protocol):
    """The relay's view of the outbox table, for one pass."""

    def lock_next_unsent(self) -> Note | None: ...
    def mark_sent(self, note_id: int) -> None: ...


class Publisher(Protocol):
    """The half of the broker the relay uses."""

    def publish(self, note: Note) -> None: ...
    def reconnect(self) -> None: ...


class OutboxNotificationSender:
    """Keeps the NotificationSender promise by writing a row, not by sending anything.

    It writes on the session it is given - the booking's own - so the note and the booking commit
    together or not at all. There is no try/except here on purpose: a note that cannot be written
    must fail the booking, or the booking would commit with nothing remembering that an email is owed.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def send_confirmation(self, confirmation: Confirmation) -> None:
        payload = {"reservationId": confirmation.reservation_id, "guestEmail": confirmation.guest_email,
                   "room": confirmation.room_number, "checkIn": confirmation.check_in.isoformat(),
                   "checkOut": confirmation.check_out.isoformat()}
        self._session.execute(
            text("INSERT INTO outbox (event, reservation_id, payload) VALUES (:event, :id, CAST(:payload AS jsonb))"),
            {"event": CONFIRMED_EVENT, "id": confirmation.reservation_id, "payload": json.dumps(payload)})


def relay_one(outbox: Outbox, broker: Publisher, before_mark: Callable[[int], None]) -> bool:
    """Publishes the oldest unsent note, then marks it sent. False when there was none.

    The order is the whole point. Marking first and crashing would lose the note for ever;
    publishing first and crashing only sends it twice - and the email service skips a note it has
    already handled. before_mark is where Step 2's crash switch stops the app.
    """
    note = outbox.lock_next_unsent()
    if note is None:
        return False
    broker.publish(note)  # 1. tell the broker
    before_mark(note.id)
    outbox.mark_sent(note.id)  # 2. only then write down that it was told
    return True


class PostgresOutbox:
    """The relay's view of the outbox table for one pass: one transaction, one note."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def lock_next_unsent(self) -> Note | None:
        # FOR UPDATE SKIP LOCKED: the row stays locked until this pass commits, and a second relay
        # (a second app instance) skips it instead of publishing it at the same moment.
        row = self._session.execute(text(
            "SELECT id, event, reservation_id, payload::text AS payload FROM outbox WHERE NOT sent"
            " ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED")).first()
        return None if row is None else Note(row.id, row.event, row.reservation_id, row.payload)

    def mark_sent(self, note_id: int) -> None:
        self._session.execute(text("UPDATE outbox SET sent = true WHERE id = :id"), {"id": note_id})


def describe(error: Exception) -> str:
    """One line for a loop's log. (Not in the sheet's Python excerpts; written to match its output.)"""
    if isinstance(error, BrokerUnavailable):
        return "the broker did not answer"
    if isinstance(error, OperationalError):
        return "the hotel database did not answer"
    return " ".join(f"{type(error).__name__}: {error}".split())


def reconnect_quietly(broker: Publisher) -> None:
    """After an error: a fresh connection to the broker next time. Never raises - the loop tries again
    in a second anyway. (Not in the sheet's Python excerpts.)"""
    try:
        broker.reconnect()
    except Exception:
        pass


class OutboxRelay:
    """Runs relay_one every 200 ms on its own connection, for as long as the app runs.

    A relay that stopped at its first error would be the lost email again, so an error is printed
    and the next pass simply tries again.
    """

    def __init__(self, engine: Engine, broker: Publisher, before_mark: Callable[[int], None]) -> None:
        self._engine = engine
        self._broker = broker
        self._before_mark = before_mark
        self._stopping = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="outbox-relay", daemon=True).start()

    def stop(self) -> None:
        self._stopping.set()

    def pass_once(self) -> bool:
        with Session(self._engine) as session, session.begin():
            return relay_one(PostgresOutbox(session), self._broker, self._before_mark)

    def _run(self) -> None:
        failing = False
        while not self._stopping.is_set():
            try:
                published = self.pass_once()
            except Exception as error:
                # Said once, not every second: the relay keeps trying quietly until it works again.
                if not failing:
                    print(f"Relay: {describe(error)} - trying again every second.", flush=True)
                    failing = True
                reconnect_quietly(self._broker)
                self._stopping.wait(1)
                continue
            if failing:
                print("Relay: publishing again.", flush=True)
                failing = False
            if not published:
                self._stopping.wait(0.2)  # nothing to send; after a note, look again at once
