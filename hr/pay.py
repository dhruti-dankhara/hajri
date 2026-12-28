"""Pay for one month. Plain Python with no database, so the rule is easy to read and test."""
from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal


@dataclass(frozen=True)
class MonthPay:
    days_in_month: int
    unpaid_days: int
    paid_days: int
    net: Decimal


def last_day(month):
    return date(month.year, month.month, monthrange(month.year, month.month)[1])


def month_pay(salary, month, joined, unpaid_leave, left=None):
    """
    Net pay = salary x paid days / days in the month.

    Days before joining, after leaving and on approved unpaid leave are not paid. Weekends are paid.
    month: the first day of the month. unpaid_leave: (first day, last day) pairs that don't overlap.
    left: the last working day, or None.
    Returns None for someone who joined after the month ended or left before it began.
    """
    days = last_day(month).day
    start = max(month, joined)
    end = min(last_day(month), left or date.max)
    if start > end:
        return None
    unpaid = sum(max(0, (min(last, end) - max(first, start)).days + 1) for first, last in unpaid_leave)
    paid = (end - start).days + 1 - unpaid
    net = (salary * paid / days).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return MonthPay(days, unpaid, paid, net)
