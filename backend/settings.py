"""Reading settings from the environment without letting a typo stop the backend."""

import logging
import os

logger = logging.getLogger("founders_radar.pipeline")


def env_int(name: str, default: int) -> int:
    """A whole number >= 0 from the environment. Unset or blank gives the default; anything else
    that isn't a whole number (e.g. "40/h") also gives the default, with a warning, instead of
    crashing at import time and taking the whole service down."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        logger.warning("Setting %s=%r isn't a whole number; using %d instead.", name, raw, default)
        return default
    return value


def env_url(name: str, default: str) -> str:
    """The address of an outside service: env var `name` if set, else `default`. The end-to-end
    tests set these to point Groq, Tavily, Yahoo and HN at a local fake."""
    return os.environ.get(name) or default
