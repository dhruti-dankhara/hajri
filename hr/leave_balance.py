"""How much paid leave someone has left in a calendar year (January to December)."""
from dataclasses import dataclass
from datetime import date

from .models import Leave


@dataclass(frozen=True)
class Balance:
    year: int
    allowed: int
    used: int

    @property
    def left(self):
        # An admin can lower the limit after leave was taken, so never go below zero.
        return max(0, self.allowed - self.used)


def days_in_year(start, end, year):
    """Days of a leave that fall in this year. A leave can run over New Year."""
    return max(0, (min(end, date(year, 12, 31)) - max(start, date(year, 1, 1))).days + 1)


def balance_for(employee, year):
    """Pending requests count as used, so nobody can ask for more days than they have."""
    taken = employee.leaves.filter(
        kind=Leave.Kind.PAID, start__lte=date(year, 12, 31), end__gte=date(year, 1, 1)
    ).exclude(status=Leave.Status.REJECTED)
    used = sum(days_in_year(start, end, year) for start, end in taken.values_list("start", "end"))
    return Balance(year, employee.company.paid_leave_days, used)
