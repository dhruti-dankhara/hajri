from datetime import date, datetime, timezone
from decimal import Decimal

from django.test import SimpleTestCase
from django.urls import reverse

from hr import services
from hr.models import Attendance, Employee, Leave
from hr.money import rupees
from hr.register import month_register

from .base import HrTestCase

TODAY = date(2026, 12, 25)


class RegisterTests(HrTestCase):
    def leave(self, start, end, status):
        Leave.objects.create(employee=self.person_a, start=start, end=end, reason="x", status=status)

    def boxes(self, person):
        _, rows = month_register([person], TODAY)
        return {box.day.day: box for box in rows[0][1]}

    def test_each_day_gets_the_right_box(self):
        Attendance.objects.create(employee=self.person_a, date=date(2026, 12, 1), check_in=datetime(2026, 12, 1, 4, tzinfo=timezone.utc))
        Attendance.objects.create(employee=self.person_a, date=TODAY, check_in=datetime(2026, 12, 25, 3, 33, tzinfo=timezone.utc))
        self.leave(date(2026, 11, 28), date(2026, 12, 2), "approved")
        self.leave(date(2026, 12, 3), date(2026, 12, 3), "rejected")
        self.leave(date(2026, 12, 30), date(2027, 1, 2), "pending")
        boxes = self.boxes(self.person_a)
        self.assertEqual(len(boxes), 31)
        kinds = {day: boxes[day].kind for day in (1, 2, 3, 6, 25, 26, 27, 30, 31)}
        self.assertEqual(kinds, {1: "in", 2: "away", 3: "none", 6: "sun", 25: "in", 26: "next", 27: "sun", 30: "ask", 31: "ask"})
        self.assertEqual((boxes[1].text, boxes[25].text, boxes[2].text), ("P", "P", "L"))
        self.assertEqual([day for day, box in boxes.items() if box.near], [20, 21, 22, 23, 24])

    def test_days_before_joining_are_not_missed_days(self):
        boxes = self.boxes(self.person(self.a, "A-9", None, joined=date(2026, 12, 25)))
        self.assertEqual((boxes[24].kind, boxes[25].kind), ("next", "none"))

    def test_more_people_do_not_mean_more_queries(self):
        for number in range(10):
            self.person(self.a, f"N-{number}", None)
        with self.assertNumQueries(3):
            month_register(Employee.objects.filter(company=self.a), TODAY)

    def test_home_shows_only_who_you_may_see(self):
        Leave.objects.create(employee=self.hr_person, start=TODAY, end=TODAY, reason="Mine")
        self.client.force_login(self.hr)
        services.check_in(self.person_a)
        page = self.client.get(reverse("home"))
        self.assertContains(page, "1 of 2 are in")
        self.assertContains(page, "Person A-2")
        self.assertNotContains(page, "Person B-1")
        self.assertNotContains(page, "Mine")  # Nobody decides their own request.
        self.client.force_login(self.worker)
        page = self.client.get(reverse("home"))
        self.assertContains(page, "You are in<")
        self.assertNotContains(page, "Person A-1")

    def test_deciding_on_the_home_page_stays_there(self):
        self.leave(TODAY, TODAY, "pending")
        self.client.force_login(self.hr)
        url = reverse("leave-decide", args=[Leave.objects.get().pk, "approve"])
        self.assertRedirects(self.client.post(url, {"from": "home"}), reverse("home"))


class MoneyTests(SimpleTestCase):
    def test_indian_grouping(self):
        cases = {"0": "0", "950": "950", "27000": "27,000", "120000": "1,20,000", "12345678.5": "1,23,45,678.50"}
        self.assertEqual({amount: rupees(Decimal(amount)) for amount in cases}, cases)
