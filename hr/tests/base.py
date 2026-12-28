from datetime import date

from django.test import TestCase

from hr.models import Company, Employee, User


class HrTestCase(TestCase):
    """Two companies. Company A has an admin, HR and one employee. Company B has an HR user."""

    @classmethod
    def setUpTestData(cls):
        cls.a, cls.b = Company.objects.create(name="A"), Company.objects.create(name="B")
        cls.admin = cls.login("admin", cls.a, User.Role.ADMIN)
        cls.hr = cls.login("hr", cls.a, User.Role.HR)
        cls.worker = cls.login("worker", cls.a, User.Role.EMPLOYEE)
        cls.other_hr = cls.login("other", cls.b, User.Role.HR)
        cls.hr_person = cls.person(cls.a, "A-1", cls.hr)
        cls.person_a = cls.person(cls.a, "A-2", cls.worker)
        cls.person_b = cls.person(cls.b, "B-1", None)

    @staticmethod
    def login(name, company, role):
        return User.objects.create_user(name, password="x", company=company, role=role)

    @staticmethod
    def person(company, code, user, salary=30000, joined=date(2024, 1, 1)):
        return Employee.objects.create(company=company, code=code, name=f"Person {code}", user=user, salary=salary, joined=joined)
