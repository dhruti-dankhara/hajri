from django import forms

from .access import PAY_FIELDS, admin_pay_only, refuse_own_exit
from .extra_fields import clean_extra, make_key
from .models import Attendance, Company, CustomField, Employee, Leave


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self):
        super().__init__(format="%Y-%m-%d")


def form_field(field):
    """The input for one custom field. The value itself is checked in clean_extra."""
    options = {"label": field.name, "required": field.required}
    if field.kind == CustomField.Kind.CHOICE:
        choices = [("", "Choose one"), *((choice, choice) for choice in field.choice_list)]
        return forms.ChoiceField(choices=choices, **options)
    if field.kind == CustomField.Kind.DATE:
        return forms.CharField(widget=DateInput(), **options)
    if field.kind == CustomField.Kind.NUMBER:
        return forms.CharField(widget=forms.NumberInput(attrs={"step": "any"}), **options)
    return forms.CharField(max_length=200, **options)


class EmployeeForm(forms.ModelForm):
    class Meta:
        model = Employee
        fields = ["name", "code", "joined", "salary", "active", "left"]
        widgets = {"joined": DateInput(), "left": DateInput()}

    def __init__(self, *args, company, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.company = company
        self.user = user
        if self.instance.pk and admin_pay_only(user).filter(pk=self.instance.pk).exists():
            for name in PAY_FIELDS:
                self.fields[name].disabled = True  # Django then ignores what the browser sends.
                self.fields[name].help_text = "Only an admin can change this."
        self.custom_fields = list(company.custom_fields.all())
        for field in self.custom_fields:
            self.fields[f"extra_{field.key}"] = form_field(field)
            self.initial[f"extra_{field.key}"] = self.instance.extra.get(field.key, "")

    def clean(self):
        if not self.cleaned_data.get("active") and not self.cleaned_data.get("left") and "left" not in self.errors:
            self.add_error("left", "Enter the last working day, so the last payslip is right.")
        values = {field.key: self.cleaned_data.get(f"extra_{field.key}") for field in self.custom_fields}
        clean, errors = clean_extra(self.custom_fields, values)
        for key, message in errors.items():
            if f"extra_{key}" not in self.errors:
                self.add_error(f"extra_{key}", message)
        # Values of fields that were removed stay saved.
        self.instance.extra = {**self.instance.extra, **clean}
        return self.cleaned_data

    def _post_clean(self):
        super()._post_clean()  # Puts the new values on the employee and runs Employee.clean.
        if not self.errors:
            try:
                refuse_own_exit(self.user, self.instance)
            except forms.ValidationError as error:
                self.add_error(None, error)


class CustomFieldForm(forms.ModelForm):
    class Meta:
        model = CustomField
        fields = ["name", "kind", "choices", "required"]

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.company = company

    def clean_name(self):
        name = self.cleaned_data["name"]
        if self.instance.company.custom_fields.filter(name__iexact=name).exists():
            raise forms.ValidationError("There is already a field with this name.")
        return name

    def clean(self):
        data = super().clean()
        if data.get("kind") == CustomField.Kind.CHOICE and not CustomField(choices=data.get("choices", "")).choice_list:
            self.add_error("choices", "Add at least one choice.")
        return data

    def save(self, commit=True):
        company = self.instance.company
        self.instance.key = make_key(company, self.instance.name, self.instance)
        self.instance.order = company.custom_fields.count()
        return super().save(commit)


class CompanyForm(forms.ModelForm):
    class Meta:
        model = Company
        fields = ["paid_leave_days"]


class LeaveForm(forms.ModelForm):
    class Meta:
        model = Leave
        fields = ["start", "end", "kind", "reason"]
        widgets = {"start": DateInput(), "end": DateInput()}


class TimeInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self):
        super().__init__(format="%Y-%m-%dT%H:%M")


class AttendanceForm(forms.ModelForm):
    class Meta:
        model = Attendance
        fields = ["check_in", "check_out"]
        widgets = {"check_in": TimeInput(), "check_out": TimeInput()}

    @staticmethod
    def version(record):
        """Sent along with the form, to notice a check-out that was made while HR had it open."""
        return f"{record.check_in.timestamp()} {record.check_out and record.check_out.timestamp()}"


class MonthForm(forms.Form):
    month = forms.DateField(input_formats=["%Y-%m"], widget=forms.DateInput(format="%Y-%m", attrs={"type": "month"}))
