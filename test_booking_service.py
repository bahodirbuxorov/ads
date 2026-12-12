"""Tests for the booking service: the 8 tests from P04, now importing from the P06 modules.
P12c: a booking is a saga - hold, charge, confirm - so each test books through BookingSaga, with the
card company, saga_runs and the front desk in memory.

Run them from the hotel-booking folder:  python -m unittest -v
"""
import unittest
from datetime import date

from hotel_booking.api_saga import BookingSaga, HotelWork, InMemorySagaLog, Outcome, SagaAnswer
from hotel_booking.notifications import Confirmation, NotificationSender
from hotel_booking.notifications.internal import SmsNotificationSender
from hotel_booking.payments.internal import STARTING_BALANCES, InMemoryCardCompany
from hotel_booking.reservations import BookingService, DateRange, Guest
from hotel_booking.reservations.internal import InMemoryIdempotencyStore, InMemoryReservationStore
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import InMemoryFrontDesk

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
MAYA = Guest("Maya", "maya@example.com")
OMAR = Guest("Omar", "omar@example.com")
NORA = Guest("Nora", "nora@example.com")


def nov(check_in: int, check_out: int) -> DateRange:
    return DateRange(date(2026, 11, check_in), date(2026, 11, check_out))


class FakeNotificationSender:
    """A stand-in sender for tests: remembers what it would send, or fails on purpose."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[str] = []

    def send_confirmation(self, confirmation: Confirmation) -> None:
        if self.fail:
            raise RuntimeError("The outbox row could not be written.")
        self.sent.append(confirmation.reservation_id)


def new_saga(sender: NotificationSender):
    """The only place that builds the service, and the saga that books through it."""
    store = InMemoryReservationStore()
    service = BookingService([R7, R8], store, InMemoryFrontDesk(), sender)
    keys, runs = InMemoryIdempotencyStore(), InMemorySagaLog()
    saga = BookingSaga(lambda work: work(HotelWork(service, keys, runs)), InMemoryCardCompany(STARTING_BALANCES))
    return saga, service, store


def new_service(failing_sender: bool = False):
    sender = FakeNotificationSender(failing_sender)
    saga, service, store = new_saga(sender)
    return saga, service, store, sender


def booked(reservation_id: str) -> SagaAnswer:
    return SagaAnswer(reservation_id, Outcome.BOOKED)


class BookingServiceTests(unittest.TestCase):
    def test_maya_gets_r7_when_it_is_free(self):
        saga, _, _, _ = new_service()
        self.assertEqual(booked("R101"), saga.book(MAYA, R7, nov(12, 14)))

    def test_omar_is_refused_when_a_night_is_shared(self):
        saga, _, store, _ = new_service()
        saga.book(MAYA, R7, nov(12, 14))
        self.assertEqual("Unavailable", saga.book(OMAR, R7, nov(13, 15)).refused)
        self.assertEqual(1, store.count())

    def test_nora_can_arrive_on_the_day_maya_leaves(self):
        saga, _, _, _ = new_service()
        saga.book(MAYA, R7, nov(12, 14))
        self.assertEqual(booked("R102"), saga.book(NORA, R7, nov(14, 16)))

    def test_check_out_must_be_after_check_in(self):
        saga, _, store, _ = new_service()
        self.assertEqual("InvalidDates", saga.book(OMAR, R8, nov(15, 15)).refused)
        self.assertEqual(0, store.count())

    def test_cancelling_frees_the_room_again(self):
        saga, service, _, _ = new_service()
        saga.book(MAYA, R7, nov(12, 14))
        self.assertTrue(service.cancel("R101"))
        self.assertIn(R7, service.find_free_rooms(nov(12, 14)))

    def test_one_confirmation_per_accepted_booking(self):
        saga, _, _, sender = new_service()
        saga.book(MAYA, R7, nov(12, 14))
        saga.book(OMAR, R7, nov(13, 15))
        saga.book(NORA, R7, nov(14, 16))
        self.assertEqual(["R101", "R102"], sender.sent)

    def test_a_confirmation_that_cannot_be_written_fails_the_booking(self):
        # P12c: the confirmation is a row in the confirm step's own transaction (the outbox), so its
        # failure is that step's failure: in PostgreSQL the step rolls back, the run stays charged,
        # and the next start confirms it again. P10's rule "a failed message keeps the booking" was
        # right for a queue in memory and is wrong for a row in the same commit.
        saga, _, _, _ = new_service(failing_sender=True)
        with self.assertRaises(RuntimeError):
            saga.book(MAYA, R7, nov(12, 14))

    def test_sms_confirmations_need_no_change_to_booking_service(self):
        sms = SmsNotificationSender()
        saga, _, _ = new_saga(sms)
        saga.book(MAYA, R7, nov(12, 14))
        self.assertEqual(1, sms.sent)


if __name__ == "__main__":
    unittest.main()
