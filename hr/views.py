import csv
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.views.decorators.http import require_POST

from . import services
from .access import admin_page, company_locked, company_page, employees_for, hr_page, records_for
from .extra_fields import saved_values
from .forms import AttendanceForm, CompanyForm, CustomFieldForm, EmployeeForm, LeaveForm, MonthForm
from .leave_balance import balance_for
from .models import Attendance, CustomField, Employee, Leave, Payslip
from .pdf import payslip_pdf
from .register import month_register


def attempt(request, done, action, *args):
    """Runs an action from services.py and shows the visitor what happened."""
    try:
        result = action(*args)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
        return None
    messages.success(request, done(result) if callable(done) else done)
    return result


def own_record(request):
    return Employee.objects.working().filter(user=request.user).first()


def decidable(user, leaves):
    """Requests this user may decide. Their own are left out, unless nobody else can."""
    if not user.is_hr:
        return leaves.none()
    return leaves if services.decides_own_leave(user) else leaves.exclude(employee__user=user)


@company_page()
def home(request):
    today = timezone.localdate()
    person = own_record(request)
    working = employees_for(request.user).working()
    days, rows = month_register(working, today)
    # Someone on a night shift is still in after midnight, on yesterday's record.
    # They may have left by then, so this looks for any record of theirs, not only for people who work today.
    own = Attendance.objects.filter(employee__user=request.user)
    still_in = services.open_records(own).order_by("-check_in").first()
    record = own.filter(date=today).first() or still_in
    waiting = records_for(request.user, Leave).filter(status=Leave.Status.PENDING)
    attendance_now = records_for(request.user, Attendance).filter(employee__in=working)
    in_now = services.open_records(attendance_now)
    return render(request, "hr/home.html", {
        "today": today,
        "person": person,
        "record": record,
        "can_check_out": bool(still_in),
        "on_leave": person and services.on_leave(person, today),
        "can_check_in": person and person.joined <= today and not (record and record.date == today) and not services.on_leave(person, today),
        "balance": person and balance_for(person, today.year),
        "days": days,
        "rows": rows,
        "total": len(rows),
        "present": attendance_now.filter(Q(date=today) | Q(pk__in=in_now.values("pk"))).order_by("check_in"),
        "in_now": in_now.values("employee").distinct().count(),
        "waiting": decidable(request.user, waiting),
    })


@hr_page
def employee_list(request):
    return render(request, "hr/employees.html", {"people": employees_for(request.user)})


@hr_page
def employee_edit(request, pk=None):
    person = get_object_or_404(employees_for(request.user), pk=pk) if pk else None
    form = EmployeeForm(request.POST or None, instance=person, company=request.user.company, user=request.user)
    if request.method == "POST":
        with company_locked(request.user):
            saved = form.is_valid() and form.save()
        if saved:
            messages.success(request, f"{saved.name} saved.")
            return redirect("employees")
    return render(request, "hr/employee_form.html", {"form": form, "person": person})


@admin_page
def field_list(request):
    company = request.user.company
    form = CustomFieldForm(request.POST or None, company=company)
    if request.method == "POST":
        with company_locked(request.user):
            saved = form.is_valid() and form.save()
        if saved:
            back = " The values saved earlier are back." if saved_values(company, saved.key) else ""
            messages.success(request, f"{saved.name} is now on the employee form.{back}")
            return redirect("fields")
    return render(request, "hr/fields.html", {"form": form, "fields": company.custom_fields.all(), "company_form": CompanyForm(instance=company)})


@admin_page
@require_POST
def company_save(request):
    form = CompanyForm(request.POST, instance=request.user.company)
    if form.is_valid():
        form.save()
        messages.success(request, "Paid leave saved.")
    else:
        messages.error(request, "Enter a number of days from 0 to 366.")
    return redirect("fields")


@admin_page
@require_POST
def field_delete(request, pk):
    field = get_object_or_404(CustomField, pk=pk, company=request.user.company)
    field.delete()
    messages.success(request, f"{field.name} removed from the form. Saved values are kept.")
    return redirect("fields")


@company_page()
def attendance(request):
    since = timezone.localdate() - timedelta(days=30)
    month = MonthForm(initial={"month": timezone.localdate()})
    records = records_for(request.user, Attendance).filter(date__gt=since)
    return render(request, "hr/attendance.html", {"records": records, "form": month})


@hr_page
def attendance_edit(request, pk):
    """HR corrects a forgotten or wrong time."""
    record = get_object_or_404(records_for(request.user, Attendance), pk=pk)
    version = AttendanceForm.version(record)
    form = AttendanceForm(request.POST or None, instance=record)
    if request.method == "POST":
        with transaction.atomic():
            # Same lock as check-out, so a check-out can't slip in between the check and the save.
            Employee.objects.select_for_update().get(pk=record.employee_id)
            now = Attendance.objects.filter(pk=pk).first()
            if now is None or request.POST.get("version") != AttendanceForm.version(now):
                messages.error(request, "This record changed while you had it open. Check the times and save again.")
                return redirect("attendance-edit", pk) if now else redirect("attendance")
            saved = form.is_valid() and form.save()
        if saved:
            messages.success(request, f"Attendance of {record.employee.name} saved.")
            return redirect("attendance")
    return render(request, "hr/attendance_form.html", {"form": form, "record": record, "version": version})


@hr_page
@require_POST
def attendance_remove(request, pk):
    record = get_object_or_404(records_for(request.user, Attendance), pk=pk)
    services.remove_check_in(record)
    messages.success(request, f"Check-in of {record.employee.name} on {date_format(record.date, 'j F Y')} removed.")
    return redirect("attendance")


def safe_cell(text):
    """Excel runs a cell that starts with one of these as a formula. A leading quote keeps it as text."""
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


@company_page()
def attendance_csv(request):
    """One month of attendance as a file for Excel. An employee gets only their own rows."""
    form = MonthForm(request.GET)
    if not form.is_valid():
        messages.error(request, "Choose a month to download.")
        return redirect("attendance")
    month = form.cleaned_data["month"]
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="attendance-{month:%Y-%m}.csv"'
    response.write("\ufeff")  # Tells Excel the file is UTF-8, so Gujarati and Hindi names are readable.
    sheet = csv.writer(response)
    sheet.writerow(["Date", "Code", "Name", "In", "Out", "Hours"])
    records = records_for(request.user, Attendance).filter(date__year=month.year, date__month=month.month)
    for item in records.order_by("date", "employee__name"):
        times = [timezone.localtime(at).strftime("%H:%M") if at else "" for at in (item.check_in, item.check_out)]
        sheet.writerow([item.date.isoformat(), safe_cell(item.employee.code), safe_cell(item.employee.name), *times, item.hours or ""])
    return response


@company_page()
@require_POST
def punch(request, way):
    # The services check the dates. Someone who left can still check out of their last night shift.
    person = get_object_or_404(Employee, user=request.user)
    if way == "in":
        attempt(request, "Checked in. Have a good day.", services.check_in, person)
    else:
        attempt(request, "Checked out.", services.check_out, person)
    return redirect("home")


@company_page()
def leave_list(request):
    person = own_record(request)
    form = LeaveForm(request.POST or None)
    if request.method == "POST" and person and form.is_valid():
        data = form.cleaned_data
        try:
            services.request_leave(person, data["start"], data["end"], data["kind"], data["reason"])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "Leave requested.")
            # Without #top the browser would stay at the form, below the message and the new request.
            return redirect(f"{reverse('leave')}#top")
    leaves = records_for(request.user, Leave)
    return render(request, "hr/leave.html", {
        "form": form, "person": person, "leaves": leaves,
        "can_decide": set(decidable(request.user, leaves).filter(status=Leave.Status.PENDING).values_list("pk", flat=True)),
        "balance": person and balance_for(person, timezone.localdate().year),
    })


@hr_page
@require_POST
def leave_decide(request, pk, answer):
    leave = get_object_or_404(records_for(request.user, Leave), pk=pk)
    attempt(request, lambda done: f"{done.employee.name}: leave {done.get_status_display().lower()}.",
            services.decide_leave, leave, request.user, answer == "approve")
    return redirect("home" if request.POST.get("from") == "home" else "leave")


@company_page()
@require_POST
def leave_withdraw(request, pk):
    leave = get_object_or_404(records_for(request.user, Leave), pk=pk)
    attempt(request, "Request withdrawn.", services.withdraw_leave, leave, request.user)
    return redirect("leave")


@company_page()
def payslip_list(request):
    # Suggest last month, which is the newest one that can have payslips.
    last_month = timezone.localdate().replace(day=1) - timedelta(days=1)
    form = MonthForm(request.POST or None, initial={"month": last_month})
    if request.method == "POST" and request.user.is_hr and form.is_valid():
        try:
            count = services.create_payslips(request.user.company, form.cleaned_data["month"], request.user)
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
        else:
            waiting = services.payslips_left_for_admin(request.user, form.cleaned_data["month"])
            if count:
                messages.success(request, f"{count} payslip{'' if count == 1 else 's'} created.")
            if waiting:
                messages.info(request, "The payslips of HR and admins are still missing. An admin has to create them.")
            elif not count:
                messages.info(request, "Nothing to create. Everyone who worked that month already has a payslip.")
        return redirect("payslips")
    return render(request, "hr/payslips.html", {"form": form, "slips": records_for(request.user, Payslip)})


@company_page()
def payslip_download(request, pk):
    slip = get_object_or_404(records_for(request.user, Payslip).select_related("employee__company"), pk=pk)
    response = HttpResponse(payslip_pdf(slip), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="payslip-{slip.pk}-{slip.month:%Y-%m}.pdf"'
    return response


def demo_logins():
    """Only for the sign-in page: the invented accounts anyone may use."""
    from .management.commands.seed_demo import LOGINS, PASSWORD

    return {"demo_logins": LOGINS, "demo_password": PASSWORD} if settings.DEMO else {}
