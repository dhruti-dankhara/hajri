from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase

from hr.pay import month_pay

NOV = date(2026, 11, 1)
LONG_AGO = date(2020, 1, 1)


class MonthPayTests(SimpleTestCase):
    def pay(self, joined=LONG_AGO, leave=(), month=NOV):
        return month_pay(Decimal("30000"), month, joined, leave)

    def test_full_month_is_the_full_salary(self):
        self.assertEqual(self.pay().net, Decimal("30000.00"))
        self.assertEqual(self.pay(month=date(2028, 2, 1)).days_in_month, 29)

    def test_unpaid_leave_is_taken_off_by_day(self):
        pay = self.pay(leave=[(date(2026, 11, 10), date(2026, 11, 12))])
        self.assertEqual((pay.unpaid_days, pay.paid_days, pay.net), (3, 27, Decimal("27000.00")))

    def test_only_the_days_inside_the_month_count(self):
        pay = self.pay(leave=[(date(2026, 10, 25), date(2026, 11, 2)), (date(2026, 11, 30), date(2026, 12, 5))])
        self.assertEqual(pay.unpaid_days, 3)

    def test_pay_starts_on_the_joining_date(self):
        self.assertEqual(self.pay(joined=date(2026, 11, 16)).paid_days, 15)
        self.assertEqual(self.pay(joined=date(2026, 11, 30)).net, Decimal("1000.00"))
        self.assertIsNone(self.pay(joined=date(2026, 12, 1)))

    def test_a_whole_month_of_unpaid_leave_pays_nothing(self):
        self.assertEqual(self.pay(leave=[(date(2026, 10, 1), date(2026, 12, 31))]).net, 0)

    def test_paise_are_rounded(self):
        pay = month_pay(Decimal("10000"), date(2026, 12, 1), LONG_AGO, [(date(2026, 12, 1), date(2026, 12, 1))])
        self.assertEqual(pay.net, Decimal("9677.42"))
