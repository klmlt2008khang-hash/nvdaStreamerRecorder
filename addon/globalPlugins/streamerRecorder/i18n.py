# -*- coding: utf-8 -*-
"""Shared localization helper for NVDA Streamer Video Recorder.

Initializes NVDA's gettext translation once from this add-on's ``locale/``
directory and exposes ``_``, ``ngettext``, and the static marker ``N_``.
Falls back cleanly to identity functions when imported outside NVDA (e.g., tests).
"""

from typing import Callable, Optional

try:
    import addonHandler
    addonHandler.initTranslation()
except Exception:
    pass

_nvda_gettext: Optional[Callable[[str], str]] = globals().get("_")  # type: ignore[assignment]
_nvda_ngettext: Optional[Callable[[str, str, int], str]] = globals().get("ngettext")  # type: ignore[assignment]


def _(message: str) -> str:
    """Translate ``message`` using the active NVDA translation catalog."""
    if callable(_nvda_gettext):
        return _nvda_gettext(message)
    return message


def ngettext(singular: str, plural: str, count: int) -> str:
    """Translate a pluralized string using the active NVDA translation catalog."""
    if callable(_nvda_ngettext):
        return _nvda_ngettext(singular, plural, count)
    return singular if count == 1 else plural


def N_(message: str) -> str:
    """No-op gettext extraction marker for module-level static dictionaries."""
    return message
