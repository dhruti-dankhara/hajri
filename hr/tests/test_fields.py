from django.urls import reverse

from hr.extra_fields import clean_extra, make_key
from hr.models import CustomField, Employee

from .base import HrTestCase


class CustomFieldTests(HrTestCase):
    def add(self, name, kind="text", choices="", required=False, company=None):
        company = company or self.a
        return CustomField.objects.create(company=company, key=make_key(company, name), name=name, kind=kind, choices=choices, required=required)

    def form(self, **extra):
        return {"name": "New", "code": "A-9", "joined": "2026-01-01", "salary": "20000", "active": "on", **extra}

    def test_a_field_appears_only_on_its_own_companys_form(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("fields"), {"name": "Blood group", "kind": "choice", "choices": "A+, B+"})
        self.assertContains(self.client.get(reverse("employee-new")), "Blood group")
        self.client.force_login(self.other_hr)
        self.assertNotContains(self.client.get(reverse("employee-new")), "Blood group")

    def test_values_are_saved_and_shown_again(self):
        self.add("Machine number", required=True)
        self.client.force_login(self.hr)
        self.assertContains(self.client.post(reverse("employee-new"), self.form()), "This field is required.")
        self.client.post(reverse("employee-new"), self.form(**{"extra_machine-number": "M-14"}))
        person = Employee.objects.get(code="A-9")
        self.assertEqual((person.company, person.extra), (self.a, {"machine-number": "M-14"}))
        self.assertContains(self.client.get(reverse("employee-edit", args=[person.pk])), "M-14")

    def test_wrong_values_are_refused(self):
        fields = [self.add("Height", "number"), self.add("Ends on", "date"), self.add("Size", "choice", "S, M")]
        clean, errors = clean_extra(fields, {"height": "tall", "ends-on": "31/12/2026", "size": "XL", "typo": 1})
        self.assertEqual((clean, set(errors)), ({}, {"height", "ends-on", "size", "typo"}))
        self.assertEqual(clean_extra(fields, {"height": "NaN"})[1].keys(), {"height"})
        clean, errors = clean_extra(fields, {"height": 170.5, "ends-on": "2026-12-31", "size": "M"})
        self.assertEqual((clean, errors), ({"height": "170.5", "ends-on": "2026-12-31", "size": "M"}, {}))

    def test_removing_a_field_keeps_saved_values(self):
        field = self.add("Locker")
        Employee.objects.filter(pk=self.person_a.pk).update(extra={"locker": "12"})
        self.client.force_login(self.admin)
        self.client.post(reverse("field-delete", args=[field.pk]))
        self.client.post(reverse("employee-edit", args=[self.person_a.pk]), self.form(code="A-2"))
        self.person_a.refresh_from_db()
        self.assertEqual((self.person_a.name, self.person_a.extra), ("New", {"locker": "12"}))

    def test_keys_never_repeat(self):
        self.add("Blood group")
        self.assertEqual(make_key(self.a, "Blood  Group!"), "blood-group-2")
        self.assertEqual(make_key(self.b, "Blood group"), "blood-group")
        self.assertEqual(make_key(self.a, "રક્ત"), "field")

    def test_a_list_needs_choices(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.post(reverse("fields"), {"name": "Size", "kind": "choice", "choices": " , "}), "Add at least one choice.")

    def test_codes_are_unique_inside_a_company_only(self):
        self.client.force_login(self.hr)
        self.assertContains(self.client.post(reverse("employee-new"), self.form(code="A-2")), "already has this code")
        self.client.post(reverse("employee-new"), self.form(code="B-1"))
        self.assertEqual(Employee.objects.filter(code="B-1").count(), 2)
