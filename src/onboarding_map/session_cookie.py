"""Login cookie: keeps a user logged in across page reloads without putting the token in the URL.

Streamlit can read cookies (``st.context.cookies``) but has no API to set them, so the page writes the
cookie with a one-line script. Only the token's hash is stored on the server (see ``Store.create_session``).
"""

from __future__ import annotations

import re

import streamlit as st

from onboarding_map.store import SESSION_DAYS

COOKIE_NAME = "onboarding_session"
_TOKEN = re.compile(r"[A-Za-z0-9_-]+")  # secrets.token_urlsafe alphabet: safe inside the script string


def read_token() -> str | None:
    """The token the browser sent with this page load, if any."""
    token = st.context.cookies.get(COOKIE_NAME)
    return token if isinstance(token, str) and token else None  # AppTest's stand-in client returns a mock


def set_cookie_html(token: str) -> str:
    if not _TOKEN.fullmatch(token):
        raise ValueError("unexpected characters in session token")
    max_age = int(SESSION_DAYS * 24 * 60 * 60)
    return f"<script>document.cookie = '{COOKIE_NAME}={token}; Max-Age={max_age}; Path=/; SameSite=Strict';</script>"


def clear_cookie_html() -> str:
    return f"<script>document.cookie = '{COOKIE_NAME}=; Max-Age=0; Path=/; SameSite=Strict';</script>"
