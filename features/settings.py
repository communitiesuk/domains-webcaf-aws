"""Settings for custom error pages and HTTP cookies in disposable Compose browser tests only."""

from webcaf.settings import *  # noqa: F403

DEBUG = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
# Exercise the registration forms with a simulator session in the disposable browser-test stack.
# Automatic landing remains specific to Internal Access.
COUNCIL_REGISTRATION_ENABLED = True
