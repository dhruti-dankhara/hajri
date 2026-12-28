"""The monthly attendance register: one row for each person, one box for each day."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from .models import Attendance, Leave
from .pay import last_day

LABELS = {
    "in": ("P", "Present"),
    "away": ("L", "On leave"),
    "ask": ("?", "Leave to decide"),
    "sun": ("", "Sunday"),
    "none": ("", "Not checked in"),
    "next": ("", ""),
}


@dataclass(frozen=True)
class Box:
    day: date
    kind: str
    text: str
    label: str
    today: bool
    near: bool  # One of the five days before today. A phone shows only these and today.


def kind_of(day, today, person, present, leaves):
    if day in present:
        return "in"
    if day.weekday() == 6:
        return "sun"
    for start, end, status in leaves:
        if start <= day <= end:
            return "away" if status == Leave.Status.APPROVED else "ask"
    return "none" if person.joined <= day <= min(today, person.left or today) else "next"


def month_register(people, today):
    """Rows of (person, boxes) for the month of today. Needs three queries, however many people there are."""
    people = list(people)
    first, last = today.replace(day=1), last_day(today)
    days = [first + timedelta(days=number) for number in range(last.day)]

    present, leaves = defaultdict(set), defaultdict(list)
    for record in Attendance.objects.filter(employee__in=people, date__range=(first, last)):
        present[record.employee_id].add(record.date)
    asked = Leave.objects.filter(employee__in=people, start__lte=last, end__gte=first)
    for leave in asked.exclude(status=Leave.Status.REJECTED):
        leaves[leave.employee_id].append((leave.start, leave.end, leave.status))

    def box(person, day):
        kind = kind_of(day, today, person, present[person.pk], leaves[person.pk])
        text, label = LABELS[kind]
        return Box(day, kind, text, label, day == today, 0 < (today - day).days <= 5)

    return days, [(person, [box(person, day) for day in days]) for person in people]
