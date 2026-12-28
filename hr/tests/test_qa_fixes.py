"""One test or more for each bug from the two QA reports of 26 December 2026."""
import os
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from reportlab.pdfbase import pdfmetrics
from rest_framework.test import APIClient

from hr import services
from hr.extra_fields import clean_extra
from hr.forms import AttendanceForm
from hr.management.commands.seed_demo import PASSWORD
from hr.models import Attendance, CustomField, Employee, Leave, Payslip, User
from hr.pdf import join_letters, noto, payslip_pdf, runs, text_width, wrap

from .base import HrTestCase

PAID, UNPAID = Leave.Kind.PAID, Leave.Kind.UNPAID
NOV = date(2026, 11, 1)
TODAY = date(2026, 12, 25)


def at(*moment):
    return patch("django.utils.timezone.now", return_value=timezone.make_aware(datetime(*moment)))


class QaTestCase(HrTestCase):
    def setUp(self):
        clock = at(2026, 12, 25, 10, 0)
        clock.start()
        self.addCleanup(clock.stop)
        cache.clear()
        self.addCleanup(cache.clear)
        self.api = APIClient()

    def ask(self, start, end=None, kind=PAID, person=None):
        return services.request_leave(person or self.person_a, start, end or start, kind, "Reason")

    def refused(self, words, action, *args):
        with self.assertRaisesRegex(ValidationError, words):
            action(*args)

    def form(self, **changes):
        return {"name": "Person A-2", "code": "A-2", "joined": "2024-01-01", "salary": "30000", "active": "on", **changes}

    def save_person(self, **changes):
        self.client.force_login(self.hr)
        return self.client.post(reverse("employee-edit", args=[self.person_a.pk]), self.form(**changes))


class LeaveDecisionTests(QaTestCase):
    def test_people_withdraw_only_their_own_pending_request(self):
        leave = self.ask(date(2027, 1, 5))
        url = reverse("leave-withdraw", args=[leave.pk])
        self.client.force_login(self.hr)
        self.client.post(url)
        self.assertTrue(Leave.objects.filter(pk=leave.pk).exists())
        self.client.force_login(self.worker)
        self.assertContains(self.client.get(reverse("leave")), url)
        self.client.post(url)
        self.assertFalse(Leave.objects.exists())
        decided = services.decide_leave(self.ask(date(2027, 1, 5)), self.hr, True)
        self.refused("already been decided", services.withdraw_leave, decided, self.worker)
        self.refused("withdrawn", services.decide_leave, leave, self.hr, True)

    def test_withdraw_by_api(self):
        leave = self.ask(date(2027, 1, 5))
        self.api.force_authenticate(self.other_hr)
        self.assertEqual(self.api.post(f"/api/leave/{leave.pk}/withdraw/").status_code, 404)
        self.api.force_authenticate(self.worker)
        self.assertEqual(self.api.post(f"/api/leave/{leave.pk}/withdraw/").status_code, 204)

    def test_the_only_hr_login_decides_its_own_request(self):
        boss = self.person(self.b, "B-0", self.other_hr)
        leave = self.ask(date(2026, 11, 3), kind=UNPAID, person=boss)
        self.refused(r"Person B-0 from 3 November 2026", services.create_payslips, self.b, NOV)
        self.client.force_login(self.other_hr)
        url = reverse("leave-decide", args=[leave.pk, "approve"])
        self.assertContains(self.client.get(reverse("home")), url)
        self.client.post(url)
        self.assertEqual(services.create_payslips(self.b, NOV), 2)

    def test_a_worked_day_cannot_become_leave(self):
        with at(2026, 11, 10, 9, 0):
            leave = self.ask(date(2026, 11, 10), kind=UNPAID)
            services.check_in(self.person_a)
        self.refused("checked in on 10 November 2026", services.decide_leave, leave, self.hr, True)
        services.decide_leave(leave, self.hr, False)
        self.refused("checked in on 10 November 2026", self.ask, date(2026, 11, 9), date(2026, 11, 11))
        services.create_payslips(self.a, NOV)
        self.assertEqual(self.person_a.payslips.get().net, 30000)

    def test_messages_are_where_people_look(self):
        self.client.force_login(self.worker)
        url = reverse("leave")
        data = {"start": "2027-02-10", "end": "2027-02-09", "kind": "paid", "reason": "x"}
        page = self.client.post(url, data)
        self.assertContains(page, "The last day can&#x27;t be before the first day.")
        self.assertNotContains(page, "leave_ends_after_it_starts")
        page = self.client.post(url, {**data, "start": "2027-03-01", "end": "2027-04-20"}).content.decode()
        self.assertGreater(page.index("paid leave days are left"), page.index('id="ask"'))
        self.assertRedirects(self.client.post(url, {**data, "end": "2027-02-10"}), f"{url}#top")


class HrPayTests(QaTestCase):
    def edit(self, user, person, **changes):
        self.client.force_login(user)
        data = {"name": "New name", "code": person.code, "joined": "2024-01-01", "salary": "90000", "active": "on", **changes}
        self.client.post(reverse("employee-edit", args=[person.pk]), data)
        person.refresh_from_db()
        return person.name, person.salary

    def test_only_an_admin_changes_the_pay_of_hr(self):
        self.assertEqual(self.edit(self.hr, self.hr_person), ("New name", 30000))
        self.assertContains(self.client.get(reverse("employee-edit", args=[self.hr_person.pk])), "Only an admin can change this.")
        self.api.force_authenticate(self.hr)
        url = f"/api/employees/{self.hr_person.pk}/"
        self.assertEqual(self.api.patch(url, {"salary": "90000"}, format="json").status_code, 400)
        self.assertEqual(self.api.patch(url, {"salary": "30000", "name": "Same pay"}, format="json").status_code, 200)
        self.assertEqual(self.edit(self.hr, self.person_a), ("New name", 90000))
        self.assertEqual(self.edit(self.admin, self.hr_person), ("New name", 90000))

    def test_an_admin_creates_the_payslips_of_hr(self):
        def create(user):
            self.client.force_login(user)
            page = self.client.post(reverse("payslips"), {"month": "2026-11"}, follow=True)
            return " ".join(str(message) for message in page.context["messages"])

        self.assertRegex(create(self.hr), "1 payslip created.*An admin has to create them")
        self.assertFalse(self.hr_person.payslips.exists())
        self.assertEqual(create(self.admin), "1 payslip created.")
        self.assertTrue(self.hr_person.payslips.exists())
        self.assertIn("Nothing to create", create(self.hr))

    def test_hr_does_it_when_there_is_no_admin_login(self):
        boss = self.person(self.b, "B-0", self.other_hr)
        self.assertEqual(self.edit(self.other_hr, boss), ("New name", 90000))
        self.assertEqual(services.create_payslips(self.b, NOV, self.other_hr), 2)


class LeavingTests(QaTestCase):
    def test_pay_stops_on_the_last_working_day(self):
        self.save_person(active="", left="2026-12-20")
        self.person_a.refresh_from_db()
        services.create_payslips(self.a, NOV)
        self.assertEqual(self.person_a.payslips.get().net, 30000)
        with at(2027, 1, 5, 10, 0):
            services.create_payslips(self.a, date(2026, 12, 1))
            slip = self.person_a.payslips.get(month=date(2026, 12, 1))
            self.assertEqual((slip.paid_days, slip.unpaid_days, slip.days_not_employed), (20, 0, 11))
        with at(2027, 2, 5, 10, 0):
            self.assertEqual(services.create_payslips(self.a, date(2027, 1, 1)), 1)  # Only HR is left.

    def test_the_form_asks_for_the_date_and_the_api_uses_today(self):
        self.assertContains(self.save_person(active=""), "Enter the last working day")
        self.assertContains(self.save_person(left="2023-12-31"), "before the joining date")
        self.api.force_authenticate(self.hr)
        answer = self.api.patch(f"/api/employees/{self.person_a.pk}/", {"active": False}, format="json")
        self.assertEqual(answer.data["left"], "2026-12-25")

    def test_a_planned_last_day(self):
        self.person_a.left = date(2026, 12, 25)
        self.person_a.save()
        self.refused("past the last working day", self.ask, date(2026, 12, 25), date(2026, 12, 26))
        with at(2026, 12, 26, 10, 0):
            self.refused("last working day is over", services.check_in, self.person_a)
            self.client.force_login(self.hr)
            self.assertContains(self.client.get(reverse("home")), "of 1 is in")
        services.check_in(self.person_a)
        self.assertContains(self.save_person(left="2026-12-24"), "checked in after this date")

    def test_the_joining_date_cannot_pass_existing_records(self):
        services.create_payslips(self.a, NOV)
        self.assertContains(self.save_person(joined="2026-11-02"), "from before this date")
        self.assertRedirects(self.save_person(joined="2026-11-01"), reverse("employees"))


    def test_the_last_day_cannot_be_before_the_end_of_a_paid_month(self):
        services.create_payslips(self.a, NOV)
        for day in ["2026-10-15", "2026-11-29"]:
            self.assertContains(self.save_person(active="", left=day), "already a payslip for November 2026")
        self.assertRedirects(self.save_person(left="9999-12-31"), reverse("employees"))
        self.assertRedirects(self.save_person(active="", left="2026-11-30"), reverse("employees"))

    def test_someone_who_comes_back(self):
        self.save_person(active="", left="2026-06-01")
        self.assertContains(self.save_person(left="2026-06-01"), "Clear this date")
        self.api.force_authenticate(self.hr)
        url = f"/api/employees/{self.person_a.pk}/"
        self.assertEqual(self.api.patch(url, {"active": True}, format="json").status_code, 400)
        self.assertEqual(self.api.patch(url, {"active": True, "left": None}, format="json").status_code, 200)
        self.assertNotContains(self.client.get(reverse("employees")), ">Left<")

    def leave_job(self, person):
        Employee.objects.filter(pk=person.pk).update(active=False, left=date(2026, 12, 24))

    def test_hr_rights_end_with_the_job(self):
        services.create_payslips(self.a, NOV)
        self.leave_job(self.hr_person)
        self.client.force_login(self.hr)
        self.api.force_authenticate(User.objects.get(pk=self.hr.pk))
        self.assertEqual(self.client.get(reverse("employees")).status_code, 403)
        self.assertEqual(self.client.post(reverse("payslips"), {"month": "2026-10"}).status_code, 200)
        self.assertFalse(Payslip.objects.filter(month=date(2026, 10, 1)).exists())
        self.assertEqual(self.api.get("/api/custom-fields/").status_code, 403)
        page = self.client.get(reverse("payslips"))
        self.assertContains(page, "Person A-1")
        self.assertNotContains(page, "Person A-2")

    def test_hr_who_left_does_not_count_as_someone_who_can_decide(self):
        boss = self.person(self.a, "A-0", self.admin)
        leave = self.ask(date(2027, 1, 5), person=boss)
        self.refused("Someone else", services.decide_leave, leave, self.admin, True)
        self.leave_job(self.hr_person)
        self.assertEqual(services.decide_leave(leave, self.admin, True).status, "approved")
        # Without an admin, HR handles the pay of everyone again.
        Employee.objects.filter(pk=self.hr_person.pk).update(active=True, left=None)
        self.leave_job(boss)
        self.assertEqual(services.create_payslips(self.a, NOV, self.hr), 3)

    def test_nobody_ends_their_own_hr_rights(self):
        boss = self.person(self.a, "A-0", self.admin)
        self.client.force_login(self.admin)
        url = reverse("employee-edit", args=[boss.pk])
        data = self.form(code="A-0", active="", left="2026-12-24")
        self.assertContains(self.client.post(url, data), "end your own job")
        self.api.force_authenticate(self.admin)
        answer = self.api.patch(f"/api/employees/{boss.pk}/", {"left": "2026-12-24"}, format="json")
        self.assertEqual(answer.status_code, 400)
        self.assertRedirects(self.client.post(url, self.form(code="A-0", left="2026-12-31")), reverse("employees"))


class AttendanceFixTests(QaTestCase):
    def test_the_last_night_shift_ends_after_the_last_day(self):
        self.person_a.left = date(2026, 12, 24)
        self.person_a.save()
        for close in [
            lambda: self.client.post(reverse("punch", args=["out"])),
            lambda: self.api.post("/api/attendance/check-out/"),
        ]:
            with at(2026, 12, 24, 20, 0):
                record = services.check_in(self.person_a)
            with at(2026, 12, 25, 2, 0):
                self.client.force_login(self.worker)
                self.api.force_authenticate(self.worker)
                page = self.client.get(reverse("home"))
                self.assertContains(page, "<button>Check out</button>")
                self.assertNotContains(page, "<button>Check in</button>")
                close()
            record.refresh_from_db()
            self.assertEqual(record.hours, "6h 00m")
            record.delete()

    def test_hr_removes_a_wrong_check_in(self):
        record = services.check_in(self.person_a)
        url = reverse("attendance-remove", args=[record.pk])
        for user, code in [(self.worker, 403), (self.other_hr, 404)]:
            self.client.force_login(user)
            self.assertEqual(self.client.post(url).status_code, code)
        self.client.force_login(self.hr)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertContains(self.client.get(reverse("attendance-edit", args=[record.pk])), url)
        self.assertRedirects(self.client.post(url), reverse("attendance"))
        self.ask(TODAY)

    def test_a_correction_does_not_erase_a_new_check_out(self):
        with at(2026, 12, 25, 9, 0):
            record = services.check_in(self.person_a)
        self.client.force_login(self.hr)
        url = reverse("attendance-edit", args=[record.pk])
        old = self.client.get(url).context["version"]
        services.check_out(self.person_a)
        answer = self.client.post(url, {"check_in": "2026-12-25T08:55", "check_out": "", "version": old}, follow=True)
        self.assertContains(answer, "changed while you had it open")
        self.assertContains(answer, 'value="2026-12-25T10:00"')
        record.refresh_from_db()
        self.assertIsNotNone(record.check_out)

    def test_night_shifts_are_listed_after_midnight(self):
        with at(2026, 12, 24, 22, 0):
            services.check_in(self.person_a)
        self.client.force_login(self.hr)
        with at(2026, 12, 25, 1, 0):
            page = self.client.get(reverse("home"))
        self.assertContains(page, "1 of 2 are in")
        self.assertContains(page, "24 Dec, 22:00")

    def test_a_night_shift_ends_after_midnight(self):
        with at(2026, 12, 24, 20, 0):
            services.check_in(self.person_a)
        with at(2026, 12, 25, 2, 0):
            self.client.force_login(self.worker)
            page = self.client.get(reverse("home"))
            self.assertContains(page, "<button>Check out</button>")
            self.assertContains(page, "on 24 December")
            self.assertEqual(services.check_out(self.person_a).hours, "6h 00m")

    def test_a_forgotten_check_out_does_not_run_for_days(self):
        with at(2026, 12, 24, 9, 0):
            services.check_in(self.person_a)
        with at(2026, 12, 25, 9, 0):
            self.refused("no open check-in", services.check_out, self.person_a)
            services.check_in(self.person_a)

    def test_hr_corrects_times(self):
        with at(2026, 12, 24, 9, 0):
            record = services.check_in(self.person_a)
        url = reverse("attendance-edit", args=[record.pk])
        times = {"check_in": "2026-12-24T09:00", "check_out": "2026-12-24T18:30", "version": AttendanceForm.version(record)}
        self.client.force_login(self.worker)
        self.assertEqual(self.client.post(url, times).status_code, 403)
        self.client.force_login(self.other_hr)
        self.assertEqual(self.client.post(url, times).status_code, 404)
        self.client.force_login(self.hr)
        self.assertContains(self.client.get(url), 'value="2026-12-24T09:00"')
        for wrong in ["2026-12-24T08:00", "2026-12-25T09:30", "2026-12-26T09:00"]:
            self.assertEqual(self.client.post(url, {**times, "check_out": wrong}).status_code, 200)
        self.assertContains(self.client.post(url, {**times, "check_in": "2026-12-23T09:00"}), "has to be on 24 December")
        self.assertRedirects(self.client.post(url, times), reverse("attendance"))
        record.refresh_from_db()
        self.assertEqual(record.hours, "9h 30m")

    def test_no_check_in_before_joining(self):
        person = self.person(self.a, "F", None, joined=date(2027, 3, 1))
        self.refused("from your joining date", services.check_in, person)

    def test_today_page_on_leave_and_after_check_out(self):
        services.decide_leave(self.ask(TODAY), self.hr, True)
        services.check_in(self.hr_person)
        self.client.force_login(self.hr)
        page = self.client.get(reverse("home"))
        self.assertContains(page, "1 of 2 are in")
        self.assertContains(page, '<i class="none"></i> Not checked in')
        services.check_out(self.hr_person)
        self.assertContains(self.client.get(reverse("home")), "0 of 2 are in")
        self.client.force_login(self.worker)
        page = self.client.get(reverse("home"))
        self.assertContains(page, "You are on leave today")
        self.assertNotContains(page, "<button>Check in</button>")

    def test_nothing_to_create_is_not_a_success(self):
        self.client.force_login(self.admin)
        for tag in ["success", "info"]:
            page = self.client.post(reverse("payslips"), {"month": "2026-11"}, follow=True)
            self.assertEqual([message.level_tag for message in page.context["messages"]], [tag])


class LoginTests(QaTestCase):
    def test_wrong_passwords_are_limited_by_username(self):
        url, wrong = reverse("login"), {"username": "worker", "password": "bad"}
        codes = [self.client.post(url, wrong).status_code for _ in range(11)]
        self.assertEqual((codes[0], codes[-1]), (200, 429))
        right = {"username": "worker", "password": "x"}
        self.assertContains(self.client.post(url, right), "Too many wrong passwords", status_code=429)
        self.assertEqual(self.api.post("/api/token/", right).status_code, 429)
        self.assertEqual(Client().post("/admin/login/", right).status_code, 200)  # Not signed in.
        self.assertRedirects(self.client.post(url, {"username": "hr", "password": "x"}), reverse("home"))

    def test_a_stranger_cannot_lock_someone_out(self):
        url = reverse("login")
        for _ in range(11):
            self.client.post(url, {"username": "worker", "password": "bad"}, REMOTE_ADDR="6.6.6.6")
        right = {"username": "worker", "password": "x"}
        self.assertEqual(self.client.post(url, right, REMOTE_ADDR="6.6.6.6").status_code, 429)
        self.assertRedirects(self.client.post(url, right, REMOTE_ADDR="7.7.7.7"), reverse("home"))

    def test_a_guesser_with_many_addresses_is_stopped_later(self):
        codes = [
            self.client.post(reverse("login"), {"username": "worker", "password": "bad"}, REMOTE_ADDR=f"6.6.6.{number}").status_code
            for number in range(101)
        ]
        self.assertEqual((codes[50], codes[-1]), (200, 429))

    def test_demo_logins_are_never_locked(self):
        user = self.login("textiles-admin", self.a, User.Role.ADMIN)
        user.set_password(PASSWORD)
        user.save()
        right = {"username": "textiles-admin", "password": PASSWORD}
        for demo, code in [(True, 302), (False, 429)]:
            with override_settings(DEMO=demo):
                for _ in range(11):
                    Client().post(reverse("login"), {**right, "password": "bad"})
                self.assertEqual(Client().post(reverse("login"), right).status_code, code)

    def test_a_right_password_starts_the_count_again(self):
        url = reverse("login")
        for _ in range(2):
            for _ in range(9):
                self.client.post(url, {"username": "worker", "password": "bad"})
            self.assertRedirects(self.client.post(url, {"username": "worker", "password": "x"}), reverse("home"))
            self.client.post(reverse("logout"))

    def test_a_made_up_address_does_not_avoid_the_token_limit(self):
        codes = [
            self.api.post("/api/token/", {"username": f"u{n}", "password": "bad"}, HTTP_X_FORWARDED_FOR=f"10.0.0.{n}").status_code
            for n in range(12)
        ]
        self.assertEqual(codes[-1], 429)

    @override_settings(DEMO=False)
    def test_a_new_password_ends_old_tokens(self):
        token = self.api.post("/api/token/", {"username": "worker", "password": "x"}).data["token"]
        self.api.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        self.assertEqual(self.api.get("/api/leave/").status_code, 200)
        self.client.force_login(self.worker)
        new = "Long-enough-77"
        self.assertContains(self.client.get(reverse("password")), "Change password")
        data = {"old_password": "x", "new_password1": new, "new_password2": new}
        self.assertRedirects(self.client.post(reverse("password"), data), reverse("home"))
        self.assertEqual(self.api.get("/api/leave/").status_code, 401)

    @override_settings(DEMO=True)
    def test_shared_demo_passwords_cannot_be_changed(self):
        user = self.login("clinic-neha", self.a, User.Role.EMPLOYEE)
        self.client.force_login(user)
        self.assertRedirects(self.client.get(reverse("password")), reverse("home"))

    def test_a_moved_login_lets_go_of_its_old_employee(self):
        self.worker.company = self.b
        self.worker.save()
        self.person_a.refresh_from_db()
        self.assertIsNone(self.person_a.user)

    def test_a_login_without_a_company_gets_an_explanation(self):
        self.client.force_login(User.objects.create_user("lost", password="x"))
        self.assertContains(self.client.get(reverse("home")), "linked to a company yet", status_code=403)


class FieldFixTests(QaTestCase):
    def test_a_new_field_never_shows_the_values_of_a_removed_one(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("fields"), {"name": "Size", "kind": "text"})
        Employee.objects.filter(pk=self.person_a.pk).update(extra={"size": "Large"})
        self.client.post(reverse("field-delete", args=[self.a.custom_fields.get().pk]))
        self.client.post(reverse("fields"), {"name": "Size", "kind": "choice", "choices": "S, M"})
        self.assertEqual(self.a.custom_fields.get().key, "size-2")

    def test_the_same_field_added_again_brings_its_values_back(self):
        self.client.force_login(self.admin)
        for name, value, key in [("Locker", "12", "locker"), ("રક્ત", "A+", "field-2")]:
            self.client.post(reverse("fields"), {"name": name, "kind": "text"})
            field = self.a.custom_fields.get()
            Employee.objects.filter(pk=self.person_a.pk).update(extra={field.key: value})
            self.client.post(reverse("field-delete", args=[field.pk]))
            page = self.client.post(reverse("fields"), {"name": name, "kind": "text"}, follow=True)
            self.assertEqual("saved earlier are back" in page.content.decode(), key == "locker")
            self.assertEqual(self.a.custom_fields.get().key, key)
            self.a.custom_fields.all().delete()

    def test_only_plain_values_are_saved(self):
        number, text = (CustomField(company=self.a, key=kind, name=kind, kind=kind) for kind in ["number", "text"])
        for wrong in ["1_000", "१२", "1e999999", "NaN", "", "-", True, [1]]:
            if wrong != "":
                self.assertTrue(clean_extra([number], {"number": wrong})[1], wrong)
        for right, saved in {"-1.5": "-1.5", 0.0000001: "0.0000001", 12: "12", ".5": ".5"}.items():
            self.assertEqual(clean_extra([number], {"number": right}), ({"number": saved}, {}))
        for wrong in [{"a": 1}, [1, 2], "a\0b", "\ud800"]:
            self.assertTrue(clean_extra([text], {"text": wrong})[1], wrong)

    def test_a_long_choice_can_be_chosen(self):
        field = CustomField(company=self.a, key="c", name="C", kind="choice", choices="x" * 250)
        self.assertEqual(clean_extra([field], {"c": "x" * 250})[1], {})

    def test_codes_ignore_capital_letters(self):
        self.client.force_login(self.hr)
        self.assertContains(self.client.post(reverse("employee-new"), self.form(code="a-2")), "already has this code")
        self.api.force_authenticate(self.hr)
        answer = self.api.post("/api/employees/", {"code": "a-2", "name": "N", "joined": "2026-01-01", "salary": "5"}, format="json")
        self.assertEqual((answer.status_code, list(answer.data)), (400, ["code"]))


class PdfTests(SimpleTestCase):
    def test_every_script_gets_a_font_that_has_its_letters(self):
        fonts = [font for font, _ in runs("Raj રાજ પટેલ राज Śrī", "Helvetica-Bold")]
        self.assertEqual(fonts, ["Helvetica-Bold", "NotoSansGujarati-Bold", "NotoSansDevanagari-Bold", "NotoSans-Bold", "Helvetica-Bold", "NotoSans-Bold"])

    def test_every_indian_script_has_its_font(self):
        for letter in "अঅਅઅଅஅఅಅഅ":
            [(font, _)] = runs(letter, "Helvetica")
            self.assertIn(ord(letter), pdfmetrics.getFont(font).face.charToGlyph)

    def test_letters_of_indian_scripts_are_joined(self):
        # These are three or four letters each, but one joined sign on paper.
        for font, text in [
            ("NotoSansGujarati-Bold", "ક્ષ"), ("NotoSansDevanagari-Bold", "क्ष"), ("NotoSansBengali-Bold", "ক্ষ"),
            ("NotoSansTamil-Bold", "க்ஷ"), ("NotoSansKannada-Bold", "ಕಿ"),
        ]:
            self.assertEqual(len(join_letters(noto(font), text, 12)[0]), 1)

    def test_long_names_still_make_a_payslip(self):
        for name in ["W" * 100, "Long " * 20, "રાજ " * 25]:
            company = SimpleNamespace(name=name)
            person = SimpleNamespace(company=company, name=name, code="A-1")
            slip = SimpleNamespace(
                employee=person, month=NOV, salary=Decimal(30000), days_in_month=30, unpaid_days=0,
                paid_days=15, days_not_employed=15, net=Decimal(15000), cut=Decimal(15000),
            )
            self.assertTrue(payslip_pdf(slip).startswith(b"%PDF"))
        for line in wrap("Long " * 20, "Helvetica-Bold", 9, 370):
            self.assertLessEqual(text_width(line, "Helvetica-Bold", 9), 370)


class SettingsTests(SimpleTestCase):
    def test_spaces_in_allowed_hosts(self):
        code = "from config import settings; print(settings.ALLOWED_HOSTS)"
        env = {**os.environ, "SECRET_KEY": "k", "ALLOWED_HOSTS": "a.com, b.com", "RENDER_EXTERNAL_HOSTNAME": ""}
        out = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "['a.com', 'b.com']")
