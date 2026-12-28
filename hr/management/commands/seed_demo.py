from datetime import datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from hr import services
from hr.models import Attendance, Company, CustomField, Employee, Leave, User

PASSWORD = "demo-only-1234"
LOGINS = [
    ("textiles-admin", "Demo Textiles, admin"),
    ("textiles-hr", "Demo Textiles, HR"),
    ("textiles-amit", "Demo Textiles, employee"),
    ("clinic-admin", "Demo Clinic, admin"),
    ("clinic-neha", "Demo Clinic, employee"),
]
COMPANIES = {
    "Demo Textiles": {
        "fields": [("Machine number", "text", "", True), ("Uniform size", "choice", "S, M, L, XL", False)],
        "people": [
            ("T-01", "Kavita Rao", 62000, "textiles-admin", ["Office", "M"]),
            ("T-02", "Riya Mehta", 41000, "textiles-hr", ["Office", "S"]),
            ("T-03", "Amit Shah", 28000, "textiles-amit", ["M-14", "L"]),
            ("T-04", "Karan Desai", 26500, None, ["M-09", "XL"]),
            ("T-05", "Pooja Iyer", 27000, None, ["M-11", "M"]),
        ],
    },
    "Demo Clinic": {
        "fields": [("Registration number", "text", "", True), ("Registration ends on", "date", "", False)],
        "people": [
            ("C-01", "Rohan Gupta", 90000, "clinic-admin", ["REG-101", "2028-03-31"]),
            ("C-02", "Neha Patel", 38000, "clinic-neha", ["REG-207", "2027-09-30"]),
            ("C-03", "Vikram Joshi", 32000, None, ["REG-215", ""]),
        ],
    },
}


class Command(BaseCommand):
    help = "Creates two invented companies to try the app with. Use --reset to start them again."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete the two demo companies first.")
        parser.add_argument("--daily", action="store_true", help="Start them again, unless that was already done today.")

    @transaction.atomic
    def handle(self, *args, reset, daily, **options):
        if not settings.DEMO:
            raise CommandError("Demo accounts have a public password. Set DEMO=1 if you really want them here.")
        existing = Company.objects.filter(name__in=COMPANIES)
        if daily:
            # The demo shows the current month, so an online demo is made new when it starts on a new day.
            made = User.objects.filter(username=LOGINS[0][0]).values_list("date_joined", flat=True).first()
            if made and timezone.localdate(made) == timezone.localdate():
                return
        elif existing.exists() and not reset:
            raise CommandError("The demo companies already exist. Use --reset to start them again.")
        existing.delete()
        for name, data in COMPANIES.items():
            self.add_company(name, data)
        self.stdout.write(self.style.SUCCESS(f"Ready. Every demo login uses the password {PASSWORD}"))

    def add_company(self, name, data):
        company = Company.objects.create(name=name)
        keys = []
        for order, (label, kind, choices, required) in enumerate(data["fields"]):
            key = label.lower().replace(" ", "-")
            CustomField.objects.create(company=company, key=key, name=label, kind=kind, choices=choices, required=required, order=order)
            keys.append(key)

        today = timezone.localdate()
        month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        people = []
        for code, person, salary, username, values in data["people"]:
            user = None
            if username:
                role = {"admin": User.Role.ADMIN, "hr": User.Role.HR}.get(username.split("-")[1], User.Role.EMPLOYEE)
                user = User.objects.create_user(username, password=PASSWORD, company=company, role=role)
            people.append(Employee.objects.create(
                company=company, user=user, code=code, name=person, salary=Decimal(salary),
                joined=today - timedelta(days=400), extra=dict(zip(keys, values)),
            ))

        admin, worker = people[0], people[-1]

        def leave(person, start, end, kind, reason):
            services.decide_leave(services.request_leave(person, start, end, kind, reason), admin.user, approve=True)

        leave(worker, month + timedelta(days=9), month + timedelta(days=10), Leave.Kind.UNPAID, "Family function")
        leave(worker, today, today, Leave.Kind.PAID, "Doctor visit")
        leave(people[1], today - timedelta(days=12), today - timedelta(days=11), Leave.Kind.PAID, "Wedding in the family")
        services.create_payslips(company, month)
        services.request_leave(people[-2], today + timedelta(days=5), today + timedelta(days=6), Leave.Kind.PAID, "Going home for two days")
        self.add_attendance(people, today)

    def add_attendance(self, people, today):
        """The last 40 days, and today for people a visitor doesn't sign in as, and HR."""
        records = []
        for number, person in enumerate(people):
            away = list(person.leaves.filter(status=Leave.Status.APPROVED).values_list("start", "end"))
            for back in range(41):
                day = today - timedelta(days=back)
                if day.weekday() == 6 or any(start <= day <= end for start, end in away):
                    continue
                start = timezone.make_aware(datetime.combine(day, time(9, (number * 7 + back * 3) % 30)))
                end = start + timedelta(hours=8, minutes=back % 9 * 5)
                if back == 0:
                    if person.user and person.user.role != User.Role.HR:
                        continue
                    start, end = min(start, timezone.now()), None
                records.append(Attendance(employee=person, date=day, check_in=start, check_out=end))
        Attendance.objects.bulk_create(records)
