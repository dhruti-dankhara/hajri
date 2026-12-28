"""REST API. It uses the same access rules and actions as the pages."""
from copy import copy

from django.core.exceptions import ValidationError as RuleError
from django.http import HttpResponse
from django.urls import include, path
from django.utils import timezone
from rest_framework import mixins, serializers, viewsets
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.decorators import action
from rest_framework.exceptions import Throttled, ValidationError
from rest_framework.response import Response
from rest_framework.routers import DefaultRouter
from rest_framework.throttling import ScopedRateThrottle

from . import services
from .access import PAY_FIELDS, HasCompany, HrOnly, admin_pay_only, company_locked, employees_for, records_for, refuse_own_exit
from .extra_fields import clean_extra
from .leave_balance import balance_for
from .login_limit import is_locked
from .models import Attendance, CustomField, Employee, Leave, Payslip
from .pdf import payslip_pdf


def run(service, *args):
    """Runs an action and turns a broken rule into a 400 answer."""
    try:
        return service(*args)
    except RuleError as error:
        raise ValidationError({"detail": error.messages}) from error


class EmployeeSerializer(serializers.ModelSerializer):
    extra = serializers.DictField(required=False)

    class Meta:
        model = Employee
        fields = ["id", "code", "name", "joined", "salary", "active", "left", "extra"]

    def validate(self, data):
        user = self.context["request"].user
        changed = [name for name in PAY_FIELDS if self.instance and name in data and data[name] != getattr(self.instance, name)]
        if changed and admin_pay_only(user).filter(pk=self.instance.pk).exists():
            raise serializers.ValidationError({name: "Only an admin can change this." for name in changed})
        # The same rules as on the form. They run on a copy, so a refused change touches nothing.
        person = copy(self.instance) if self.instance else Employee(company=user.company)
        for name in data.keys() - {"extra"}:
            setattr(person, name, data[name])
        try:
            person.clean()
            refuse_own_exit(user, person)
        except RuleError as error:
            raise serializers.ValidationError(error.message_dict) from error
        if "extra" in data or self.instance is None:
            fields = list(self.context["request"].user.company.custom_fields.all())
            saved = self.instance.extra if self.instance else {}
            known = {field.key: saved[field.key] for field in fields if field.key in saved}
            clean, errors = clean_extra(fields, {**known, **data.get("extra", {})})
            if errors:
                raise serializers.ValidationError({"extra": errors})
            data["extra"] = {**saved, **clean}
        return data


class CustomFieldSerializer(serializers.ModelSerializer):
    choices = serializers.ListField(source="choice_list", read_only=True)

    class Meta:
        model = CustomField
        fields = ["key", "name", "kind", "choices", "required"]


class AttendanceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Attendance
        fields = ["id", "employee", "date", "check_in", "check_out"]


class LeaveSerializer(serializers.ModelSerializer):
    class Meta:
        model = Leave
        fields = ["id", "employee", "start", "end", "kind", "reason", "status", "days"]
        read_only_fields = ["employee", "status"]


class PayslipSerializer(serializers.ModelSerializer):
    class Meta:
        model = Payslip
        fields = ["id", "employee", "month", "salary", "days_in_month", "unpaid_days", "paid_days", "net"]


def own_employee(request, people=None):
    people = Employee.objects.working() if people is None else people
    person = people.filter(user=request.user).first()
    if person is None:
        raise ValidationError({"detail": ["Your login isn't linked to an active employee."]})
    return person


class EmployeeViewSet(mixins.CreateModelMixin, mixins.UpdateModelMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class = EmployeeSerializer

    def get_queryset(self):
        return employees_for(self.request.user)

    def get_permissions(self):
        return [HasCompany() if self.action in ("list", "retrieve") else HrOnly()]

    def create(self, request, *args, **kwargs):
        with company_locked(request.user):
            return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        with company_locked(request.user):
            return super().update(request, *args, **kwargs)

    def perform_create(self, serializer):
        serializer.save(company=self.request.user.company)


class CustomFieldViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = CustomFieldSerializer
    permission_classes = [HrOnly]

    def get_queryset(self):
        return self.request.user.company.custom_fields.all()


class AttendanceViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = AttendanceSerializer

    def get_queryset(self):
        return records_for(self.request.user, Attendance)

    @action(detail=False, methods=["post"], url_path="check-in")
    def check_in(self, request):
        return Response(self.get_serializer(run(services.check_in, own_employee(request))).data, status=201)

    @action(detail=False, methods=["post"], url_path="check-out")
    def check_out(self, request):
        # Everyone, not only people who work today: the last night shift ends after the last working day.
        return Response(self.get_serializer(run(services.check_out, own_employee(request, Employee.objects.all()))).data)


class LeaveViewSet(mixins.CreateModelMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class = LeaveSerializer

    def get_queryset(self):
        return records_for(self.request.user, Leave)

    def perform_create(self, serializer):
        data = serializer.validated_data
        serializer.instance = run(
            services.request_leave, own_employee(self.request),
            data["start"], data["end"], data.get("kind", Leave.Kind.PAID), data["reason"],
        )

    @action(detail=False)
    def balance(self, request):
        now = balance_for(own_employee(request), timezone.localdate().year)
        return Response({"year": now.year, "allowed": now.allowed, "used": now.used, "left": now.left})

    def decide(self, approve):
        return Response(self.get_serializer(run(services.decide_leave, self.get_object(), self.request.user, approve)).data)

    @action(detail=True, methods=["post"], permission_classes=[HrOnly])
    def approve(self, request, pk=None):
        return self.decide(True)

    @action(detail=True, methods=["post"], permission_classes=[HrOnly])
    def reject(self, request, pk=None):
        return self.decide(False)

    @action(detail=True, methods=["post"])
    def withdraw(self, request, pk=None):
        run(services.withdraw_leave, self.get_object(), request.user)
        return Response(status=204)


class PayslipViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PayslipSerializer

    def get_queryset(self):
        return records_for(self.request.user, Payslip).select_related("employee__company")

    @action(detail=True)
    def pdf(self, request, pk=None):
        return HttpResponse(payslip_pdf(self.get_object()), content_type="application/pdf")


class TokenView(ObtainAuthToken):
    """Send username and password, get a token. Limited to 10 tries a minute."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "token"

    def post(self, request, *args, **kwargs):
        if is_locked(request, request.data.get("username") if isinstance(request.data, dict) else None):
            raise Throttled(detail="Too many wrong passwords. Try again in 15 minutes.")
        return super().post(request, *args, **kwargs)


router = DefaultRouter()
router.register("employees", EmployeeViewSet, basename="api-employee")
router.register("custom-fields", CustomFieldViewSet, basename="api-field")
router.register("attendance", AttendanceViewSet, basename="api-attendance")
router.register("leave", LeaveViewSet, basename="api-leave")
router.register("payslips", PayslipViewSet, basename="api-payslip")

urlpatterns = [path("token/", TokenView.as_view(), name="api-token"), path("", include(router.urls))]
