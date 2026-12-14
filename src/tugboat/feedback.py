"""Open the public Tugboat feedback forms."""

from __future__ import annotations

import webbrowser

FEEDBACK_URL = "https://github.com/selcukyucel/tugboat/issues/new/choose"


def open_feedback() -> str:
    """Open the issue chooser, or return a link when no browser is available."""
    try:
        opened = webbrowser.open(FEEDBACK_URL)
    except webbrowser.Error:
        opened = False
    if opened:
        return f"Opened the Tugboat feedback forms: {FEEDBACK_URL}"
    return f"Open the Tugboat feedback forms in a browser: {FEEDBACK_URL}"
