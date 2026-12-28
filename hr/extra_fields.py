"""Custom fields: checks the values once, for both the form and the API."""
import re
from datetime import date
from decimal import Decimal

from django.utils.text import slugify

from .models import CustomField

PLAIN_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)", re.ASCII)


def saved_values(company, key):
    rows = company.employees.filter(extra__has_key=key).values_list("extra", flat=True)
    return [extra[key] for extra in rows if extra[key] != ""]


def fits(field, values):
    try:
        for value in values:
            clean_value(field, value)
    except ValueError:
        return False
    return True


def make_key(company, name, field=None):
    """A key that this company doesn't use yet, such as "blood-group" or "blood-group-2".

    Values of removed fields stay saved. Adding the same field again brings them back, but only when every
    one of them fits it. Names in other scripts all give the key "field", so those never get old values.
    """
    base = slugify(name)[:40] or "field"
    used = set(company.custom_fields.values_list("key", flat=True))
    key, number = base, 2
    while key in used or (
        (old := saved_values(company, key)) and not (field and name.isascii() and fits(field, old))
    ):
        key, number = f"{base}-{number}", number + 1
    return key


def clean_value(field, value):
    """Returns the value to save, or raises ValueError with a message for the user."""
    if isinstance(value, float):
        value = format(Decimal(str(value)), "f")  # 1e-07 becomes 0.0000001.
    if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int))):
        raise ValueError("Enter text or a number.")
    text = "" if value is None else str(value).strip()
    if "\0" in text or any("\ud800" <= letter <= "\udfff" for letter in text):
        raise ValueError("This text has a character that can't be saved.")
    if not text:
        if field.required:
            raise ValueError("This field is required.")
        return ""
    if field.kind == CustomField.Kind.CHOICE:
        if text not in field.choice_list:
            raise ValueError("Choose one from the list.")
        return text
    if len(text) > 200:
        raise ValueError("Use 200 characters or fewer.")
    if field.kind == CustomField.Kind.NUMBER:
        if not PLAIN_NUMBER.fullmatch(text):
            raise ValueError("Enter a number, such as 12 or 12.5.")
        return text
    if field.kind == CustomField.Kind.DATE:
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            raise ValueError("Enter a date as YYYY-MM-DD.") from None
    return text


def clean_extra(fields, values):
    """Checks all values. Returns (clean values, errors), both by field key."""
    clean, errors = {}, {}
    for field in fields:
        try:
            clean[field.key] = clean_value(field, values.get(field.key))
        except ValueError as error:
            errors[field.key] = str(error)
    for key in values.keys() - {field.key for field in fields}:
        errors[key] = "There is no field with this key."
    return clean, errors
