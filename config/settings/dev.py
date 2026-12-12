"""Development settings: same environment contract as production, with DEBUG on."""

import sys

from .base import *
from .env import development_email_warning

DEBUG = True

# USR-04: /admin/ without a second factor while developing (the application still asks it).
ADMIN_REQUIRE_OTP = False

# Readable logs while developing; an explicit LOG_FORMAT (process or .env) still wins.
LOG_FORMAT = env("LOG_FORMAT", default="text")
LOGGING["handlers"]["stdout"]["formatter"] = LOG_FORMAT  # type: ignore[index]

# Without SMTP (Mailpit) the emails are not delivered; with the console backend they are written
# whole, activation links included, to the process output. Say so at startup (web, worker, beat).
_email_warning = development_email_warning(EMAIL_BACKEND)
if _email_warning:
    sys.stderr.write(_email_warning + "\n")
