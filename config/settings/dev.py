"""Development settings: same environment contract as production, with DEBUG on."""

from .base import *

DEBUG = True

# Readable logs while developing; an explicit LOG_FORMAT (process or .env) still wins.
LOG_FORMAT = env("LOG_FORMAT", default="text")
LOGGING["handlers"]["stdout"]["formatter"] = LOG_FORMAT  # type: ignore[index]
