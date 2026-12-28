from io import StringIO

from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from hr.management.commands.seed_demo import LOGINS, PASSWORD
from hr.models import CustomField, Employee, Leave, Payslip

from .base import HrTestCase


class ApiTests(HrTestCase):
    client_class = APIClient

    def as_user(self, user):
        self.client.force_authenticate(user)

    def test_a_token_is_needed(self):
        cache.clear()
        self.assertEqual(self.client.get("/api/employees/").status_code, 401)
        token = self.client.post("/api/token/", {"username": "worker", "password": "x"}).data["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        self.assertEqual([row["code"] for row in self.client.get("/api/employees/").data["results"]], ["A-2"])

    def test_token_tries_are_limited(self):
        cache.clear()
        codes = [self.client.post("/api/token/", {"username": "worker", "password": "bad"}).status_code for _ in range(11)]
        self.assertEqual((codes[0], codes[-1]), (400, 429))
        cache.clear()

    def test_hr_adds_an_employee_with_custom_fields(self):
        CustomField.objects.create(company=self.a, key="size", name="Size", kind="choice", choices="S, M", required=True)
        self.as_user(self.hr)
        data = {"code": "A-9", "name": "New", "joined": "2026-01-01", "salary": "20000"}
        self.assertEqual(self.client.post("/api/employees/", data, format="json").status_code, 400)
        answer = self.client.post("/api/employees/", {**data, "company": self.b.pk, "extra": {"size": "M"}}, format="json")
        self.assertEqual(answer.status_code, 201)
        person = Employee.objects.get(code="A-9")
        self.assertEqual((person.company, person.extra), (self.a, {"size": "M"}))
        url = f"/api/employees/{person.pk}/"
        self.assertEqual(self.client.patch(url, {"salary": "0"}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(url, {"code": "A-2"}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(url, {"extra": {"size": "XXL"}}, format="json").status_code, 400)
        self.assertEqual(self.client.delete(url).status_code, 405)

    def test_roles_and_companies_are_kept_apart(self):
        self.as_user(self.worker)
        self.assertEqual(self.client.patch(f"/api/employees/{self.person_a.pk}/", {"salary": "99999"}, format="json").status_code, 403)
        self.assertEqual(self.client.get("/api/custom-fields/").status_code, 403)
        leave = self.client.post("/api/leave/", {"start": "2027-01-05", "end": "2027-01-06", "reason": "Trip"}, format="json")
        self.assertEqual((leave.status_code, leave.data["status"], leave.data["days"]), (201, "pending", 2))
        self.assertEqual(self.client.get("/api/leave/balance/").data["allowed"], 18)
        approve = f"/api/leave/{leave.data['id']}/approve/"
        self.assertEqual(self.client.post(approve).status_code, 403)
        self.as_user(self.other_hr)
        self.assertEqual(self.client.post(approve).status_code, 404)
        self.assertEqual(self.client.get(f"/api/employees/{self.person_a.pk}/").status_code, 404)
        self.as_user(self.hr)
        self.assertEqual(self.client.post(approve).data["status"], "approved")
        self.assertEqual(self.client.post(approve).status_code, 400)

    def test_check_in_and_out(self):
        self.as_user(self.worker)
        self.assertEqual(self.client.post("/api/attendance/check-in/").status_code, 201)
        self.assertEqual(self.client.post("/api/attendance/check-in/").status_code, 400)
        self.assertEqual(self.client.post("/api/attendance/check-out/").status_code, 200)
        self.as_user(self.admin)
        self.assertEqual(self.client.post("/api/attendance/check-in/").status_code, 400)


@override_settings(DEMO=True)
class DemoTests(TestCase):
    def test_every_demo_login_can_open_its_pages(self):
        call_command("seed_demo", stdout=StringIO())
        call_command("seed_demo", daily=True, stdout=StringIO())
        self.assertContains(self.client.get(reverse("login")), "Try the demo")
        for username, _ in LOGINS:
            self.assertRedirects(self.client.post(reverse("login"), {"username": username, "password": PASSWORD}), reverse("home"))
            for name in ["home", "attendance", "leave", "payslips"]:
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)
            self.client.post(reverse("logout"))
        self.assertTrue(Leave.objects.filter(status="pending").exists())
        slip = Payslip.objects.filter(employee__company__name="Demo Textiles").first()
        self.client.login(username="textiles-hr", password=PASSWORD)
        answer = self.client.get(reverse("payslip-pdf", args=[slip.pk]))
        self.assertEqual(answer["Content-Type"], "application/pdf")
        self.assertTrue(answer.content.startswith(b"%PDF"))

    @override_settings(DEMO=False)
    def test_demo_is_refused_when_switched_off(self):
        with self.assertRaises(CommandError):
            call_command("seed_demo")
        self.assertNotContains(self.client.get(reverse("login")), "Try the demo")
