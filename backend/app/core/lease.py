import secrets
import time

from .errors import Error
from .models import Lease


def issue(ttl=60):
    return Lease(lease_token=secrets.token_urlsafe(), expires_at=time.time() + ttl)


def validate(lease, token):
    if lease.expires_at <= time.time() or not secrets.compare_digest(
        lease.lease_token.encode(), token.encode()
    ):
        raise Error("lease_expired")


def heartbeat(lease, token, ttl=60):
    validate(lease, token)
    return Lease(lease_token=token, expires_at=time.time() + ttl)


def check_version(actual, expected):
    if actual != expected:
        raise Error("stale_version", current_version=actual)
