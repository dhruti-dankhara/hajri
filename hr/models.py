from datetime import timedelta

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone
from django.utils.formats import date_format

from .pay import last_day


class Company(models.Model):
    name = models.CharField(max_length=100, unique=True)
    paid_leave_days = models.PositiveSmallIntegerField(
        "paid leave days a year", default=18, validators=[MaxValueValidator(366)]
    )

    class Meta:
        verbose_name_plural = "companies"

    def __str__(self):
        return self.name


class User(AbstractUser):
    """Someone who can sign in. Each user belongs to one company, except the site owner."""

    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        HR = "hr", "HR"
        EMPLOYEE = "employee", "Employee"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, null=True, blank=True)
    role = models.CharField(max_length=10, choices=Role, default=Role.EMPLOYEE)

    @classmethod
    def hr_of(cls, company_id, roles=(Role.ADMIN, Role.HR)):
        """Logins that can do HR work in this company now. People who left don't count."""
        users = cls.objects.filter(company_id=company_id, role__in=roles, is_active=True)
        return users.exclude(employee__active=False).exclude(employee__left__lt=timezone.localdate())

    @property
    def has_left(self):
        """Someone who left can still see their own records, but has no HR or admin rights."""
        person = getattr(self, "employee", None)
        return person is not None and not person.is_working

    @property
    def is_company_admin(self):
        return self.company_id is not None and self.role == self.Role.ADMIN and not self.has_left

    @property
    def is_hr(self):
        """Admins can do everything HR can."""
        return self.company_id is not None and self.role in (self.Role.ADMIN, self.Role.HR) and not self.has_left

    def save(self, *args, **kwargs):
        # Django keeps the new password here between set_password() and save().
        new_password = self._password is not None
        super().save(*args, **kwargs)
        if new_password:
            from rest_framework.authtoken.models import Token

            Token.objects.filter(user=self).delete()
        # A login that moves to another company must not act for its old employee record.
        changed = kwargs.get("update_fields")
        if changed is None or "company" in changed:
            Employee.objects.filter(user=self).exclude(company_id=self.company_id).update(user=None)


class CustomField(models.Model):
    """An extra field on the employee form. Each company adds its own."""

    class Kind(models.TextChoices):
        TEXT = "text", "Text"
        NUMBER = "number", "Number"
        DATE = "date", "Date"
        CHOICE = "choice", "List of choices"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="custom_fields")
    # The key is what gets saved in Employee.extra. It never changes, so a field can be renamed safely.
    key = models.SlugField(max_length=50, editable=False)
    name = models.CharField(max_length=50)
    kind = models.CharField(max_length=10, choices=Kind, default=Kind.TEXT)
    choices = models.CharField(max_length=300, blank=True, help_text="For a list: separate the choices with commas.")
    required = models.BooleanField(default=False)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [models.UniqueConstraint(fields=["company", "key"], name="one_key_per_company")]

    def __str__(self):
        return self.name

    @property
    def choice_list(self):
        return [choice.strip() for choice in self.choices.split(",") if choice.strip()]


class EmployeeQuerySet(models.QuerySet):
    def working(self):
        """People who work here today. Someone can already have a last working day in the future."""
        return self.filter(Q(left=None) | Q(left__gte=timezone.localdate()), active=True)


class Employee(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="employees")
    user = models.OneToOneField(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="employee")
    code = models.CharField("employee code", max_length=20)
    name = models.CharField(max_length=100)
    joined = models.DateField("joining date")
    left = models.DateField("last working day", null=True, blank=True, help_text="Pay stops after this day. Leave it empty while they work here.")
    salary = models.DecimalField("monthly salary", max_digits=10, decimal_places=2, validators=[MinValueValidator(1)])
    active = models.BooleanField(default=True)
    extra = models.JSONField(default=dict, blank=True, editable=False)

    objects = EmployeeQuerySet.as_manager()

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["company", "code"], name="one_code_per_company"),
            models.CheckConstraint(condition=Q(salary__gt=0), name="salary_above_zero"),
            models.CheckConstraint(
                condition=Q(left=None) | Q(left__gte=F("joined")), name="left_after_joining",
                violation_error_message="The last working day can't be before the joining date.",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.code})"

    @property
    def is_working(self):
        return self.active and (self.left is None or self.left >= timezone.localdate())

    def save(self, *args, **kwargs):
        # The form asks for this date. This is for the API and the site owner's pages.
        if not self.active and self.left is None:
            self.left = max(self.joined, timezone.localdate())
        super().save(*args, **kwargs)

    def clean(self):
        """The rules for the form, the API and the site owner's pages."""
        if self.user and self.user.company_id != self.company_id:
            raise ValidationError({"user": "This login belongs to another company."})
        same_code = Employee.objects.filter(company_id=self.company_id, code__iexact=self.code or "")
        if self.code and same_code.exclude(pk=self.pk).exists():
            raise ValidationError({"code": "Another employee already has this code."})
        if self.left and self.joined and self.left < self.joined:
            raise ValidationError({"left": "The last working day can't be before the joining date."})
        saved = Employee.objects.filter(pk=self.pk).first() if self.pk else None
        if saved is None:
            return
        if self.joined and self.joined > saved.joined and (
            self.attendance.filter(date__lt=self.joined).exists()
            or self.payslips.filter(month__lt=self.joined).exists()
            or self.leaves.exclude(status=Leave.Status.REJECTED).filter(start__lt=self.joined).exists()
        ):
            raise ValidationError({"joined": "There is attendance, leave or a payslip from before this date."})
        if self.left and self.left != saved.left and self.attendance.filter(date__gt=self.left).exists():
            raise ValidationError({"left": "This person checked in after this date."})
        if self.left and self.left != saved.left:
            paid = self.payslips.filter(month__gte=self.left.replace(day=1)).first()  # The newest one.
            if paid and self.left < last_day(paid.month):
                month = date_format(paid.month, "F Y")
                raise ValidationError({"left": f"There is already a payslip for {month}. Use the last day of that month or a later day."})
        if self.active and not saved.active and self.left and self.left < timezone.localdate():
            raise ValidationError({"left": "Clear this date if the person works here again."})


class Attendance(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="attendance")
    date = models.DateField()
    check_in = models.DateTimeField()
    check_out = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date", "employee__name"]
        constraints = [models.UniqueConstraint(fields=["employee", "date"], name="one_record_per_day")]

    def clean(self):
        if self.check_in and self.date and timezone.localdate(self.check_in) != self.date:
            raise ValidationError({"check_in": f"The check-in has to be on {self.date:%d %B %Y}."})
        if self.check_in and self.check_in > timezone.now():
            raise ValidationError({"check_in": "This time is in the future."})
        if self.check_in and self.check_out:
            if self.check_out < self.check_in:
                raise ValidationError({"check_out": "The check-out can't be before the check-in."})
            if self.check_out > timezone.now():
                raise ValidationError({"check_out": "This time is in the future."})
            if self.check_out - self.check_in > timedelta(hours=24):
                raise ValidationError({"check_out": "One day of work can't be longer than 24 hours."})

    @property
    def hours(self):
        if self.check_out is None:
            return None
        minutes = int((self.check_out - self.check_in).total_seconds() // 60)
        return f"{minutes // 60}h {minutes % 60:02d}m"


class Leave(models.Model):
    class Kind(models.TextChoices):
        PAID = "paid", "Paid"
        UNPAID = "unpaid", "Unpaid"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="leaves")
    start = models.DateField("first day")
    end = models.DateField("last day")
    kind = models.CharField(max_length=10, choices=Kind, default=Kind.PAID)
    reason = models.CharField(max_length=200)
    status = models.CharField(max_length=10, choices=Status, default=Status.PENDING, editable=False)
    decided_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, editable=False, related_name="+")

    class Meta:
        ordering = ["-start", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(end__gte=F("start")), name="leave_ends_after_it_starts",
                violation_error_message="The last day can't be before the first day.",
            ),
        ]

    @property
    def days(self):
        return (self.end - self.start).days + 1


class Payslip(models.Model):
    """The numbers are copied here when it is created, so a later salary change can't alter an old payslip."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="payslips")
    month = models.DateField(help_text="First day of the month")
    salary = models.DecimalField(max_digits=10, decimal_places=2)
    days_in_month = models.PositiveSmallIntegerField()
    unpaid_days = models.PositiveSmallIntegerField()
    paid_days = models.PositiveSmallIntegerField()
    net = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        ordering = ["-month", "employee__name"]
        constraints = [models.UniqueConstraint(fields=["employee", "month"], name="one_payslip_per_month")]

    @property
    def cut(self):
        return self.salary - self.net

    @property
    def days_not_employed(self):
        """Days of the month before joining or after leaving."""
        return self.days_in_month - self.paid_days - self.unpaid_days
