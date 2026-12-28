from django.conf import settings
from django.contrib import messages
from django.contrib.auth.views import LoginView, LogoutView, PasswordChangeView
from django.shortcuts import redirect
from django.urls import path, re_path, reverse_lazy

from . import views
from .login_limit import is_locked


class SignIn(LoginView):
    template_name = "hr/login.html"
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs) | views.demo_logins()

    def form_invalid(self, form):
        locked = is_locked(self.request, form.data.get("username"))
        if locked:
            form.errors.clear()
            form.add_error(None, "Too many wrong passwords. Try again in 15 minutes.")
        return self.render_to_response(self.get_context_data(form=form), status=429 if locked else 200)


class ChangePassword(PasswordChangeView):
    template_name = "hr/password.html"
    success_url = reverse_lazy("home")

    def dispatch(self, request, *args, **kwargs):
        # Everyone shares the demo logins, so one visitor must not lock the others out.
        if settings.DEMO and request.user.username in dict(views.demo_logins()["demo_logins"]):
            messages.error(request, "The password of a demo login can't be changed.")
            return redirect("home")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        messages.success(self.request, "Password changed. API tokens you had no longer work.")
        return super().form_valid(form)


urlpatterns = [
    path("", views.home, name="home"),
    path("login/", SignIn.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("password/", ChangePassword.as_view(), name="password"),
    path("employees/", views.employee_list, name="employees"),
    path("employees/new/", views.employee_edit, name="employee-new"),
    path("employees/<int:pk>/", views.employee_edit, name="employee-edit"),
    path("fields/", views.field_list, name="fields"),
    path("fields/paid-leave/", views.company_save, name="company-save"),
    path("fields/<int:pk>/delete/", views.field_delete, name="field-delete"),
    path("attendance/", views.attendance, name="attendance"),
    path("attendance/download/", views.attendance_csv, name="attendance-csv"),
    path("attendance/<int:pk>/", views.attendance_edit, name="attendance-edit"),
    path("attendance/<int:pk>/remove/", views.attendance_remove, name="attendance-remove"),
    re_path(r"^attendance/(?P<way>in|out)/$", views.punch, name="punch"),
    path("leave/", views.leave_list, name="leave"),
    re_path(r"^leave/(?P<pk>\d+)/(?P<answer>approve|reject)/$", views.leave_decide, name="leave-decide"),
    path("leave/<int:pk>/withdraw/", views.leave_withdraw, name="leave-withdraw"),
    path("payslips/", views.payslip_list, name="payslips"),
    path("payslips/<int:pk>/pdf/", views.payslip_download, name="payslip-pdf"),
]
