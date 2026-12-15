"""Open the public Tugboat feedback forms."""

from __future__ import annotations

import webbrowser

NEW_ISSUE = "https://github.com/selcukyucel/tugboat/issues/new"
FEEDBACK_URL = f"{NEW_ISSUE}/choose"
FORMS = {
    "bug": f"{NEW_ISSUE}?template=bug_report.yml",
    "improvement": f"{NEW_ISSUE}?template=improvement_request.yml",
    "general": f"{NEW_ISSUE}?template=general_feedback.yml",
}


def open_feedback(form: str | None = None) -> str:
    """Open a fixed public form or the chooser. No draft text goes to the browser."""
    url = FEEDBACK_URL if form is None else FORMS[form]
    label = "Tugboat feedback forms" if form is None else "Tugboat feedback form"
    try:
        opened = webbrowser.open(url)
    except webbrowser.Error:
        opened = False
    action = f"Opened the {label}" if opened else f"Open the {label} in a browser"
    return f"{action}: {url}\nReview and submit the public issue in GitHub. Tugboat has not submitted it."
