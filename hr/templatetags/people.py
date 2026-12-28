from django import template
from django.utils.html import format_html

from hr.money import rupees

register = template.Library()
register.filter("rupees", rupees)


@register.filter
def avatar(person):
    """A small coloured tile with the person's initials. The name is always next to it."""
    words = person.name.split()
    initials = "".join(word[0] for word in (words[0], words[-1])[: len(words)]).upper()
    return format_html('<span class="av av{}" aria-hidden="true">{}</span>', person.pk % 5, initials)
