"""Stops password guessing: after 10 wrong passwords from one address, that address has to wait.

It counts by username and address, so a stranger can't lock someone else out. A guesser who keeps changing
address meets the second, higher limit. The sign-in page, the API and Django admin all pass here.
"""
from hashlib import sha256

from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.core.cache import cache
from rest_framework.throttling import BaseThrottle

TRIES = 10
TRIES_FROM_ALL_ADDRESSES = 100
WAIT = 15 * 60  # seconds


def limits(request, username):
    """(cache key, allowed wrong passwords) for this try. Demo passwords are public, so they have no limit."""
    from .management.commands.seed_demo import LOGINS

    name = str(username).lower()
    if settings.DEMO and name in dict(LOGINS):
        return []
    # get_ident knows how many proxies to trust, so a made-up address in the header doesn't count.
    address = BaseThrottle().get_ident(request) if request else ""
    return [
        (cache_key(name, address), TRIES),
        (cache_key(name), TRIES_FROM_ALL_ADDRESSES),
    ]


def cache_key(*parts):
    return "wrong-password-" + sha256(repr(parts).encode(errors="replace")).hexdigest()


def is_locked(request, username):
    return bool(username) and any(cache.get(key, 0) >= allowed for key, allowed in limits(request, username))


class LimitedBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if not username or password is None:
            return None
        if is_locked(request, username):
            return None
        user = super().authenticate(request, username=username, password=password, **kwargs)
        for key, _ in limits(request, username):
            if user:
                cache.delete(key)
            else:
                cache.add(key, 0, WAIT)
                cache.incr(key)
        return user
