"""Django admin is for the site owner: adding companies and logins, and linking a login to an employee."""
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import Company, Employee, User

admin.site.register(Company)


@admin.register(User)
class PersonAdmin(UserAdmin):
    list_display = ["username", "company", "role", "is_active"]
    list_filter = ["company", "role"]
    fieldsets = [*UserAdmin.fieldsets, ("Company", {"fields": ["company", "role"]})]
    add_fieldsets = [*UserAdmin.add_fieldsets, ("Company", {"fields": ["company", "role"]})]


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "company", "active"]
    list_filter = ["company"]
