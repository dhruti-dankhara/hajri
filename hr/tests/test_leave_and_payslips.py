from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.utils import timezone

from hr import services
from hr.leave_balance import balance_for
from hr.models import Leave, Payslip

from .base import HrTestCase

PAID, UNPAID = Leave.Kind.PAID, Leave.Kind.UNPAID
NOV = date(2026, 11, 1)


class RuleTests(HrTestCase):
    def setUp(self):
        # Every test runs on 25 December 2026, so the results don't depend on the real date.
        now = timezone.make_aware(datetime(2026, 12, 25, 10, 0))
        clock = patch("django.utils.timezone.now", return_value=now)
        clock.start()
        self.addCleanup(clock.stop)

    def ask(self, start, end, kind=PAID, person=None):
        return services.request_leave(person or self.person_a, start, end, kind, "Reason")

    def refused(self, words, action, *args):
        with self.assertRaisesRegex(ValidationError, words):
            action(*args)


class LeaveTests(RuleTests):
    def test_overlapping_requests_are_refused(self):
        first = self.ask(date(2027, 1, 5), date(2027, 1, 8))
        self.refused("already a leave request", self.ask, date(2027, 1, 8), date(2027, 1, 9))
        self.ask(date(2027, 1, 9), date(2027, 1, 9))
        services.decide_leave(first, self.hr, approve=False)
        self.ask(date(2027, 1, 5), date(2027, 1, 5))

    def test_impossible_dates_are_refused(self):
        self.refused("before the first day", self.ask, date(2027, 1, 5), date(2027, 1, 4))
        self.refused("up to 60 days", self.ask, date(2027, 1, 1), date(2027, 3, 2))
        self.refused("before the joining date", self.ask, date(2023, 12, 31), date(2024, 1, 2))

    def test_a_request_is_decided_once_and_by_someone_else(self):
        leave = self.ask(date(2027, 1, 5), date(2027, 1, 5))
        services.decide_leave(leave, self.hr, approve=True)
        self.refused("already been decided", services.decide_leave, leave, self.admin, False)
        own = self.ask(date(2027, 1, 5), date(2027, 1, 5), person=self.hr_person)
        self.refused("Someone else", services.decide_leave, own, self.hr, True)
        self.assertEqual(services.decide_leave(own, self.admin, True).decided_by, self.admin)


class BalanceTests(RuleTests):
    def setUp(self):
        super().setUp()
        self.a.paid_leave_days = 5
        self.a.save()

    def left(self, year):
        return balance_for(self.person_a, year).left

    def test_pending_and_approved_paid_leave_is_used_up(self):
        first = self.ask(date(2027, 1, 4), date(2027, 1, 6))
        self.assertEqual(self.left(2027), 2)
        self.refused("Only 2 paid leave days are left in 2027", self.ask, date(2027, 2, 1), date(2027, 2, 3))
        self.ask(date(2027, 2, 1), date(2027, 2, 3), UNPAID)
        self.assertEqual(self.left(2027), 2)
        services.decide_leave(first, self.hr, approve=False)
        self.assertEqual(self.left(2027), 5)
        self.ask(date(2027, 3, 1), date(2027, 3, 5))
        self.assertEqual(self.left(2027), 0)

    def test_leave_over_new_year_is_split_between_the_years(self):
        self.ask(date(2026, 12, 30), date(2027, 1, 3))
        self.assertEqual((self.left(2026), self.left(2027)), (3, 2))
        self.refused("left in 2027", self.ask, date(2027, 12, 29), date(2028, 1, 1))

    def test_lowering_the_limit_never_gives_a_minus_number(self):
        self.ask(date(2027, 1, 4), date(2027, 1, 8))
        self.a.paid_leave_days = 2
        self.a.save()
        self.person_a.refresh_from_db()
        self.assertEqual(self.left(2027), 0)


class AttendanceTests(RuleTests):
    def test_one_check_in_and_one_check_out_a_day(self):
        self.refused("no open check-in", services.check_out, self.person_a)
        services.check_in(self.person_a)
        self.refused("already checked in", services.check_in, self.person_a)
        with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(hours=8, minutes=5)):
            self.assertEqual(services.check_out(self.person_a).hours, "8h 05m")
            self.refused("no open check-in", services.check_out, self.person_a)

    def test_no_check_in_while_on_approved_leave(self):
        leave = self.ask(date(2026, 12, 25), date(2026, 12, 25))
        services.decide_leave(leave, self.hr, approve=True)
        self.refused("on approved leave", services.check_in, self.person_a)


class PayslipTests(RuleTests):
    def test_payslips_use_approved_unpaid_leave_only(self):
        services.decide_leave(self.ask(date(2026, 11, 2), date(2026, 11, 4), UNPAID), self.hr, True)
        services.decide_leave(self.ask(date(2026, 11, 9), date(2026, 11, 9), UNPAID), self.hr, False)
        services.decide_leave(self.ask(date(2026, 11, 16), date(2026, 11, 17), PAID), self.hr, True)
        self.assertEqual(services.create_payslips(self.a, NOV), 2)
        self.assertEqual(self.person_a.payslips.get().net, Decimal("27000.00"))
        self.assertFalse(Payslip.objects.filter(employee=self.person_b).exists())

    def test_old_payslips_never_change(self):
        services.create_payslips(self.a, NOV)
        self.person_a.salary = 90000
        self.person_a.save()
        self.assertEqual(services.create_payslips(self.a, NOV), 0)
        self.assertEqual(self.person_a.payslips.get().net, Decimal("30000.00"))
        late = self.ask(date(2026, 10, 30), date(2026, 11, 2), UNPAID)
        self.refused("payslip for this month already exists", services.decide_leave, late, self.hr, True)
        services.decide_leave(late, self.hr, approve=False)

    def test_the_month_must_be_over_and_leave_decided(self):
        self.refused("after the month ends", services.create_payslips, self.a, date(2026, 12, 1))
        self.ask(date(2026, 11, 30), date(2026, 12, 1), UNPAID)
        self.refused("Decide the pending", services.create_payslips, self.a, NOV)
        self.assertEqual(services.create_payslips(self.b, NOV), 1)

    def test_people_who_left_or_joined_later_are_skipped(self):
        self.person(self.a, "A-3", None, joined=date(2026, 12, 1))
        self.hr_person.active, self.hr_person.left = False, date(2026, 10, 31)
        self.hr_person.save()
        self.assertEqual(services.create_payslips(self.a, NOV), 1)
