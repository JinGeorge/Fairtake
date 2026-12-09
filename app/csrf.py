"""CSRF protection for forms: a double-submit cookie (app spec §10).

The form page sets a random token in a cookie and in a hidden field; a POST
is accepted only if both are present and equal. The cookie is ``HttpOnly`` and
``SameSite=Strict``. In production it is ``Secure`` and uses the ``__Host-``
prefix, so a sibling subdomain can't plant its own value.

This is the only cookie a member gets (app spec §3.4). It carries nothing
about the member or the poll.
"""

from __future__ import annotations

import hmac

from app.tokens import looks_like_token, new_token

FIELD = "csrf_token"
_DEV_COOKIE = "fairtake_csrf"
_PROD_COOKIE = "__Host-fairtake_csrf"


def cookie_name(secure: bool) -> str:
    return _PROD_COOKIE if secure else _DEV_COOKIE


def token_for(cookies, secure: bool) -> str:
    """Reuse the visitor's valid token, or make a new one."""
    current = cookies.get(cookie_name(secure), "")
    return current if looks_like_token(current) else new_token()


def set_cookie(response, token: str, secure: bool) -> None:
    response.set_cookie(cookie_name(secure), token, httponly=True, samesite="strict",
                        secure=secure, path="/")


def is_valid(cookies, submitted: str | None, secure: bool) -> bool:
    cookie = cookies.get(cookie_name(secure), "")
    if not submitted or not looks_like_token(cookie):
        return False
    return hmac.compare_digest(cookie.encode(), submitted.encode())
