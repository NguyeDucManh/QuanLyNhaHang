from datetime import time, timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from .booking_service import booking_window
from .models import RestaurantInfo


class RestaurantHoursTests(TestCase):
    def test_booking_uses_vietnam_time_and_must_end_before_closing(self):
        RestaurantInfo.objects.create(name='Test restaurant', opening_time=time(8), closing_time=time(23))
        day = timezone.localdate() + timedelta(days=2)
        with self.assertRaises(ValidationError):
            booking_window(day, time(2, 30))
        with self.assertRaises(ValidationError):
            booking_window(day, time(22, 59))
        start, end = booking_window(day, time(12))
        self.assertEqual(start.utcoffset(), timedelta(hours=7))
        self.assertGreater(end, start)

    def test_overnight_restaurant_accepts_after_midnight(self):
        RestaurantInfo.objects.create(name='Test restaurant', opening_time=time(18), closing_time=time(4))
        day = timezone.localdate() + timedelta(days=2)
        start, _ = booking_window(day, time(0, 30))
        self.assertEqual(start.date(), day)
        with self.assertRaises(ValidationError):
            booking_window(day, time(12))
