"""The most important rule: nobody sees another company's records, or more than their role allows."""
from datetime import date, datetime, timezone

from django.urls import reverse

from hr.models import Attendance, CustomField, Leave, Payslip

from .base import HrTestCase


class AccessTests(HrTestCase):
    def setUp(self):
        self.leave = Leave.objects.create(employee=self.person_a, start=date(2026, 1, 5), end=date(2026, 1, 6), reason="Trip")
        self.slip = Payslip.objects.create(employee=self.person_a, month=date(2026, 1, 1), salary=1, days_in_month=31, unpaid_days=0, paid_days=31, net=1)

    def test_every_page_needs_a_login(self):
        for name in ["home", "employees", "employee-new", "fields", "attendance", "attendance-csv", "leave", "payslips"]:
            self.assertRedirects(self.client.get(reverse(name)), f"{reverse('login')}?next={reverse(name)}")

    def test_hr_cannot_reach_another_company(self):
        self.client.force_login(self.other_hr)
        self.assertNotContains(self.client.get(reverse("employees")), "Person A-2")
        self.assertNotContains(self.client.get(reverse("leave")), "Trip")
        self.assertEqual(self.client.get(reverse("employee-edit", args=[self.person_a.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("payslip-pdf", args=[self.slip.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("leave-decide", args=[self.leave.pk, "approve"])).status_code, 404)
        self.leave.refresh_from_db()
        self.assertEqual(self.leave.status, Leave.Status.PENDING)

    def test_an_employee_sees_only_their_own_records(self):
        Leave.objects.create(employee=self.hr_person, start=date(2026, 2, 5), end=date(2026, 2, 6), reason="Private reason")
        self.client.force_login(self.worker)
        self.assertNotContains(self.client.get(reverse("leave")), "Private reason")
        self.assertEqual(self.client.get(reverse("payslip-pdf", args=[self.slip.pk])).status_code, 200)
        for name in ["employees", "employee-new", "fields"]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)
        self.assertEqual(self.client.post(reverse("leave-decide", args=[self.leave.pk, "approve"])).status_code, 403)

    def test_an_employee_cannot_create_payslips(self):
        self.client.force_login(self.worker)
        self.client.post(reverse("payslips"), {"month": "2026-02"})
        self.assertEqual(Payslip.objects.count(), 1)

    def test_only_admins_change_custom_fields(self):
        field = CustomField.objects.create(company=self.b, key="k", name="K")
        self.client.force_login(self.hr)
        self.assertEqual(self.client.get(reverse("fields")).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("fields")).status_code, 200)
        self.assertEqual(self.client.post(reverse("field-delete", args=[field.pk])).status_code, 404)

    def test_only_admins_set_paid_leave_and_only_for_their_company(self):
        url = reverse("company-save")
        self.client.force_login(self.hr)
        self.assertEqual(self.client.post(url, {"paid_leave_days": "30"}).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(url, {"paid_leave_days": "30"})
        self.client.post(url, {"paid_leave_days": "-1"})
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.assertEqual((self.a.paid_leave_days, self.b.paid_leave_days), (30, 18))

    def test_the_attendance_file_has_only_rows_you_may_see(self):
        self.hr_person.name = "=1+1"
        self.hr_person.save()
        morning = datetime(2026, 1, 5, 4, 0, tzinfo=timezone.utc)
        for person in [self.person_a, self.hr_person, self.person_b]:
            Attendance.objects.create(employee=person, date=date(2026, 1, 5), check_in=morning)
        self.client.force_login(self.hr)
        text = self.client.get(reverse("attendance-csv"), {"month": "2026-01"}).content.decode("utf-8-sig")
        self.assertIn("2026-01-05,A-2,Person A-2,09:30,,", text)
        self.assertIn(",'=1+1,", text)
        self.assertNotIn("B-1", text)
        self.assertEqual(len(self.client.get(reverse("attendance-csv"), {"month": "2026-02"}).content.splitlines()), 1)
        self.assertRedirects(self.client.get(reverse("attendance-csv"), {"month": "x"}), reverse("attendance"))
        self.client.force_login(self.worker)
        self.assertNotIn("A-1", self.client.get(reverse("attendance-csv"), {"month": "2026-01"}).content.decode())
