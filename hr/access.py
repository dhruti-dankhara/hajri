"""Who can see what. Every page and API call gets its records from here.

Asking for another company's record gives "not found", the same as a record that doesn't exist.
"""
from contextlib import contextmanager
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import redirect
from rest_framework.permissions import BasePermission

from .models import Company, Employee, User

PAY_FIELDS = ["salary", "joined", "active", "left"]


def employees_for(user):
    """HR sees everyone in their own company. An employee sees only their own record."""
    if user.company_id is None:
        return Employee.objects.none()
    people = Employee.objects.filter(company_id=user.company_id)
    return people if user.is_hr else people.filter(user=user)


def admin_pay_only(user):
    """Employees whose pay this user may not touch: only an admin sets the pay of HR and admins.

    In a company without an admin login HR does it, because nobody else can.
    """
    admins = User.hr_of(user.company_id, [User.Role.ADMIN])
    if user.is_company_admin or not admins.exists():
        return Employee.objects.none()
    return Employee.objects.filter(company_id=user.company_id, user__role__in=[User.Role.ADMIN, User.Role.HR])


def refuse_own_exit(user, person):
    """HR rights end with the job. Without this, the only admin could shut the company out with one click."""
    if person.pk and person.user_id == user.pk and user.is_hr and not person.is_working:
        raise ValidationError({"left": "You can't end your own job here. Ask another admin or the site owner."})


def records_for(user, model):
    """Attendance, leave or payslips of the people this user can see."""
    return model.objects.filter(employee__in=employees_for(user)).select_related("employee")


@contextmanager
def company_locked(user):
    """Check and save under one lock, so two requests at the same moment can't both use the same code or name."""
    with transaction.atomic():
        Company.objects.select_for_update().get(pk=user.company_id)
        yield


def company_page(allowed=lambda user: True):
    """For pages: sign in first, belong to a company, and have the right role."""

    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.user.company_id is None:
                if request.user.is_staff:
                    return redirect("admin:index")
                raise PermissionDenied  # 403.html explains that the login has no company.
            if not allowed(request.user):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


hr_page = company_page(lambda user: user.is_hr)
admin_page = company_page(lambda user: user.is_company_admin)


class HasCompany(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.company_id is not None


class HrOnly(HasCompany):
    def has_permission(self, request, view):
        return super().has_permission(request, view) and request.user.is_hr
