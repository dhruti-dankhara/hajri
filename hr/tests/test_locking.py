"""Two requests at the same moment. SQLite can't show this, so the test runs only on PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client, TransactionTestCase, skipUnlessDBFeature

from hr import services
from hr.models import Company, CustomField, Employee, Leave, Payslip, User


@skipUnlessDBFeature("has_select_for_update")
class LockingTests(TransactionTestCase):
    def test_two_requests_cannot_both_use_the_last_paid_days(self):
        company = Company.objects.create(name="A", paid_leave_days=3)
        person = Employee.objects.create(company=company, code="1", name="P", salary=1, joined=date(2024, 1, 1))
        together = Barrier(6)

        def ask(month):
            try:
                together.wait(timeout=10)
                services.request_leave(person, date(2027, month, 1), date(2027, month, 3), Leave.Kind.PAID, "Trip")
                return True
            except ValidationError:
                return False
            finally:
                connection.close()

        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(ask, range(1, 7)))
        self.assertEqual((results.count(True), Leave.objects.count()), (1, 1))

    def test_a_double_click_makes_one_record_and_no_error_page(self):
        company = Company.objects.create(name="A")
        user = User.objects.create_user("admin", company=company, role=User.Role.ADMIN)
        for number in range(20):
            Employee.objects.create(company=company, code=number, name="P", salary=1, joined=date(2020, 1, 1))
        together = Barrier(2)

        def post(job):
            url, data = job
            client = Client(raise_request_exception=False)
            client.force_login(user)
            try:
                together.wait(timeout=10)
                return client.post(url, data).status_code
            finally:
                connection.close()

        jobs = [
            ("/payslips/", {"month": "2026-10"}),
            ("/employees/new/", {"name": "N", "code": "Z", "joined": "2020-01-01", "salary": "5", "active": "on"}),
            ("/fields/", {"name": "Blood", "kind": "text"}),
        ]
        for job in jobs:
            with ThreadPoolExecutor(2) as pool:
                self.assertNotIn(500, list(pool.map(post, [job, job])), job)
        counts = Payslip.objects.count(), Employee.objects.filter(code="Z").count(), CustomField.objects.count()
        self.assertEqual(counts, (20, 1, 1))
