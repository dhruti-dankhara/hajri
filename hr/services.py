"""Actions that change records. The pages and the API both use these, so the rules can't differ.

Each one raises ValidationError with a message for the user when it isn't allowed.
"""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.formats import date_format

from .access import admin_pay_only
from .leave_balance import balance_for, days_in_year
from .models import Attendance, Employee, Leave, Payslip, User
from .pay import last_day, month_pay

LONGEST_LEAVE = 60
LONGEST_SHIFT = timedelta(hours=16)  # A night shift ends on the next day, so check-out can't look only at today.


def open_records(records):
    """Check-ins from the last hours that still wait for a check-out."""
    return records.filter(check_out=None, check_in__gte=timezone.now() - LONGEST_SHIFT)


def on_leave(employee, day):
    return employee.leaves.filter(status=Leave.Status.APPROVED, start__lte=day, end__gte=day).exists()


def refuse_worked_days(employee, start, end):
    worked = employee.attendance.filter(date__range=(start, end)).order_by("date").first()
    if worked:
        raise ValidationError(
            f"{employee.name} checked in on {date_format(worked.date, 'j F Y')}, so that day can't be leave."
        )


@transaction.atomic
def check_in(employee):
    # Same lock as leave: nobody can check in while their leave for today is being approved.
    employee = Employee.objects.select_for_update().get(pk=employee.pk)
    today = timezone.localdate()
    if today < employee.joined:
        raise ValidationError("You can check in from your joining date.")
    if not employee.is_working:
        raise ValidationError("Your last working day is over.")
    if on_leave(employee, today):
        raise ValidationError("You are on approved leave today.")
    # The database allows one record a day, so two quick clicks can't create two.
    record, created = Attendance.objects.get_or_create(
        employee=employee, date=today, defaults={"check_in": timezone.now()}
    )
    if not created:
        raise ValidationError("You have already checked in today.")
    return record


@transaction.atomic
def check_out(employee):
    Employee.objects.select_for_update().get(pk=employee.pk)
    record = open_records(employee.attendance).order_by("-check_in").first()
    if record is None:
        raise ValidationError("There is no open check-in.")
    record.check_out = timezone.now()
    record.save(update_fields=["check_out"])
    return record


@transaction.atomic
def remove_check_in(record):
    """HR takes away a check-in made by mistake, so the day can become leave."""
    Employee.objects.select_for_update().get(pk=record.employee_id)
    Attendance.objects.filter(pk=record.pk).delete()


@transaction.atomic
def request_leave(employee, start, end, kind, reason):
    # Lock the employee, so two requests at the same moment are checked one after the other.
    employee = Employee.objects.select_for_update().get(pk=employee.pk)
    if end < start:
        raise ValidationError("The last day can't be before the first day.")
    if (end - start).days + 1 > LONGEST_LEAVE:
        raise ValidationError(f"One request can cover up to {LONGEST_LEAVE} days.")
    if start < employee.joined:
        raise ValidationError("Leave can't start before the joining date.")
    if employee.left and end > employee.left:
        raise ValidationError("Leave can't go past the last working day.")
    if employee.leaves.exclude(status=Leave.Status.REJECTED).filter(start__lte=end, end__gte=start).exists():
        raise ValidationError("There is already a leave request for some of these days.")
    refuse_worked_days(employee, start, end)
    if kind == Leave.Kind.PAID:
        for year in range(start.year, end.year + 1):
            left = balance_for(employee, year).left
            if days_in_year(start, end, year) > left:
                raise ValidationError(f"Only {left} paid leave days are left in {year}. Ask for unpaid leave for the rest.")
    return Leave.objects.create(employee=employee, start=start, end=end, kind=kind, reason=reason)


@transaction.atomic
def withdraw_leave(leave, by):
    """People can take back their own request until it is decided."""
    Employee.objects.select_for_update().get(pk=leave.employee_id)
    leave = Leave.objects.select_related("employee").filter(pk=leave.pk).first()
    if leave is None:
        raise ValidationError("This request was already withdrawn.")
    if leave.employee.user_id != by.pk:
        raise ValidationError("You can only withdraw your own request.")
    if leave.status != Leave.Status.PENDING:
        raise ValidationError("This request has already been decided.")
    leave.delete()


def decides_own_leave(user):
    """Normally someone else decides. A company with one HR or admin login has nobody else."""
    return user.is_hr and not User.hr_of(user.company_id).exclude(pk=user.pk).exists()


@transaction.atomic
def decide_leave(leave, by, approve):
    # Same lock as payslips: a payslip can't be created halfway through an approval.
    Employee.objects.select_for_update().get(pk=leave.employee_id)
    leave = Leave.objects.select_related("employee").filter(pk=leave.pk).first()
    if leave is None:
        raise ValidationError("This request was withdrawn.")
    if leave.status != Leave.Status.PENDING:
        raise ValidationError("This request has already been decided.")
    if leave.employee.user_id == by.pk and not decides_own_leave(by):
        raise ValidationError("Someone else has to decide your own request.")
    if approve:
        refuse_worked_days(leave.employee, leave.start, leave.end)
    if approve and leave.kind == Leave.Kind.UNPAID:
        months = Payslip.objects.filter(
            employee=leave.employee, month__gte=leave.start.replace(day=1), month__lte=leave.end
        )
        if months.exists():
            raise ValidationError("A payslip for this month already exists, so unpaid leave can't be added to it.")
    leave.status = Leave.Status.APPROVED if approve else Leave.Status.REJECTED
    leave.decided_by = by
    leave.save(update_fields=["status", "decided_by"])
    return leave


def payslips_left_for_admin(user, month):
    """True when someone still needs a payslip for this month that only an admin may create."""
    month = month.replace(day=1)
    people = admin_pay_only(user).filter(Q(active=True) | Q(left__gte=month), joined__lte=last_day(month))
    return people.exclude(left__lt=month).exclude(payslips__month=month).exists()


@transaction.atomic
def create_payslips(company, month, by=None):
    """Creates the missing payslips for a finished month and returns how many. Existing ones never change.

    by: the user who creates them. HR skips the payslips that only an admin may create.
    """
    month = month.replace(day=1)
    if last_day(month) >= timezone.localdate():
        raise ValidationError("Payslips can be created after the month ends.")
    # Lock first, then look for payslips. A second click waits here and then sees what the first one created.
    here = company.employees.filter(Q(active=True) | Q(left__gte=month)).order_by("pk")
    if by:
        here = here.exclude(pk__in=admin_pay_only(by).values("pk"))
    people = list(here.select_for_update())
    done = set(Payslip.objects.filter(employee__in=people, month=month).values_list("employee_id", flat=True))
    people = [person for person in people if person.pk not in done]
    pending = Leave.objects.filter(
        employee__in=people, kind=Leave.Kind.UNPAID, status=Leave.Status.PENDING,
        start__lte=last_day(month), end__gte=month,
    ).select_related("employee")
    for leave in pending:
        if leave.employee.left is None or leave.start <= leave.employee.left:
            raise ValidationError(
                f"Decide the pending unpaid leave of {leave.employee.name} from {date_format(leave.start, 'j F Y')} first."
            )
    created = 0
    for person in people:
        unpaid = person.leaves.filter(kind=Leave.Kind.UNPAID, status=Leave.Status.APPROVED)
        pay = month_pay(person.salary, month, person.joined, list(unpaid.values_list("start", "end")), person.left)
        if pay is None:
            continue
        Payslip.objects.create(
            employee=person, month=month, salary=person.salary, days_in_month=pay.days_in_month,
            unpaid_days=pay.unpaid_days, paid_days=pay.paid_days, net=pay.net,
        )
        created += 1
    return created
