"""A local planning report about ways the agreed story outcome could fail."""

from __future__ import annotations

import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import NamedTuple

from tugboat import apprepo, recordstore, reportpage, secretscan, stories
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git
from tugboat.validate import require_choice, require_exact_fields, require_list, require_object, require_text, validate_relative_path


class Assessment(NamedTuple):
    priority: str
    basis: str
    evidence: str
    impact: str
    likelihood: str
    detectability: str
    reversibility: str
    mitigation: str
    reason: str


PRIORITIES = ("urgent", "important", "routine")


def _basis(condition: str, scope: str) -> str:
    # A scope reference alone does not establish that the story mentions this trigger.
    # Require a verbatim condition with word boundaries to claim direct support.
    trigger = " ".join(condition.split()).rstrip(".")
    source = " ".join(scope.split())
    explicit = trigger and re.search(r"(?<!\w)" + re.escape(trigger) + r"(?!\w)", source, re.IGNORECASE)
    return "supported" if explicit else "hypothetical"


def _assessment(value: object, label: str, condition: str, scope: str) -> Assessment:
    fields = require_object(value, label)
    required = frozenset(Assessment._fields) - {"basis", "likelihood"}
    require_exact_fields(fields, required=required, optional=frozenset({"likelihood", "likelihood_source"}), label=label)
    likelihood = require_choice(fields.get("likelihood", "unknown"), f"{label} likelihood",
                                frozenset({"rare", "occasional", "frequent", "unknown"}))
    if likelihood != "unknown" and "likelihood_source" not in fields:
        raise DataError(f"{label} needs a likelihood source or unknown likelihood")
    if "likelihood_source" in fields:
        likelihood += " — " + _text(fields["likelihood_source"], f"{label} likelihood source")
    return Assessment(
        require_choice(fields["priority"], "priority", frozenset(PRIORITIES)), _basis(condition, scope),
        _text(fields["evidence"], f"{label} evidence"), _text(fields["impact"], f"{label} impact"),
        likelihood, _text(fields["detectability"], f"{label} detectability"),
        _text(fields["reversibility"], f"{label} reversibility"),
        _text(fields["mitigation"], f"{label} mitigation"), _text(fields["reason"], f"{label} reason"),
    )


class Risk(NamedTuple):
    criterion: int | None
    condition: str
    failure: str
    check: str
    assessment: Assessment | None = None


class Report(NamedTuple):
    outcome: str
    criteria: tuple[str, ...]
    risks: tuple[Risk, ...]


def _text(value: object, label: str) -> str:
    text = require_text(value, label, 2000)
    if not reportpage.clean(text).strip():
        raise DataError(f"{label} must contain visible text")
    secrets = secretscan.find(text)
    if secrets:
        raise DataError(f"{label} holds what looks like a secret ({secretscan.describe(secrets)})")
    return text


def validate(given: object) -> Report:
    data = require_object(given, "the inversion report")
    require_exact_fields(data, required=frozenset({"outcome", "criteria", "risks"}), label="the inversion report")
    outcome = _text(data["outcome"], "the agreed outcome")
    criteria = tuple(_text(text, f"criterion {number}") for number, text in enumerate(require_list(data["criteria"], "criteria", maximum=50), 1))
    risks = []
    for number, value in enumerate(require_list(data["risks"], "risks", minimum=1, maximum=20), 1):
        label = f"risk {number}"
        item = require_object(value, label)
        require_exact_fields(item, required=frozenset({"criterion", "condition", "failure", "check"}),
                             optional=frozenset({"assessment"}), label=label)
        criterion = item["criterion"]
        if criterion is not None and (type(criterion) is not int or not 1 <= criterion <= len(criteria)):
            raise DataError(f"{label} criterion must be a listed criterion number or null for the agreed outcome")
        condition = _text(item["condition"], f"{label} condition")
        scope = outcome if criterion is None else criteria[criterion - 1]
        risks.append(Risk(
            criterion, condition,
            _text(item["failure"], f"{label} failure"),
            _text(item["check"], f"{label} check"),
            _assessment(item["assessment"], f"{label} assessment", condition, scope) if "assessment" in item else None,
        ))
    if any(r.assessment for r in risks) and not all(r.assessment for r in risks):
        raise DataError("Assess every scenario when prioritising risks")
    return Report(outcome, criteria, tuple(risks))


def _html(story: stories.Story, report: Report) -> str:
    title = f"Inversion report: {_text(story.story['title'], 'the story title')}"
    facts: list[tuple[str, str | reportpage.Link]] = [("Story", story.task["key"])]
    if story.story["url"]:
        facts.append(("Story link", reportpage.Link(_text(story.story["url"], "the story link"))))
    blocks: list[reportpage.Block] = [
        reportpage.Heading(1, title),
        reportpage.Facts(tuple(facts)),
        reportpage.Text("Planning report. These scenarios describe possible failures of the agreed outcome."),
        reportpage.Heading(2, "Agreed outcome"),
        reportpage.Text(report.outcome),
    ]
    if report.criteria:
        blocks += [reportpage.Heading(2, "Acceptance criteria"), reportpage.Bullets(tuple(f"{number}. {text}" for number, text in enumerate(report.criteria, 1)))]
    blocks.append(reportpage.Heading(2, "Failure scenarios"))
    # Keep input numbers stable for tug assumption add --scenario.
    scenarios = list(enumerate(report.risks, 1))
    if report.risks[0].assessment:
        scenarios.sort(key=lambda pair: PRIORITIES.index(pair[1].assessment.priority))
        blocks.append(reportpage.Table(
            ("Scenario", "Priority", "Basis", "Failure", "Impact", "Likelihood", "Detectability", "Reversibility"),
            tuple((str(n), a.priority, a.basis, risk.failure, a.impact, a.likelihood, a.detectability, a.reversibility)
                  for n, risk in scenarios if (a := risk.assessment)),
        ))
    for number, risk in scenarios:
        scope = f"Criterion {risk.criterion}" if risk.criterion is not None else "Agreed outcome"
        blocks += [
            reportpage.Heading(3, f"Scenario {number}"),
            reportpage.Facts((("Applies to", scope), ("Condition", risk.condition), ("Observable failure", risk.failure), ("Check", risk.check))),
        ]
        if risk.assessment:
            blocks.append(reportpage.Facts(tuple((key.capitalize(), text) for key, text in risk.assessment._asdict().items())))
        else:
            text = report.outcome if risk.criterion is None else report.criteria[risk.criterion - 1]
            blocks.append(reportpage.Facts((("Basis", _basis(risk.condition, text)), ("Likelihood", "unknown"))))
    return reportpage.to_html(blocks, title)


def write(repo: Path, story: stories.Story, given: object) -> Path:
    """Validate a draft and replace only this story's local HTML page."""
    page = _html(story, validate(given))
    story_path = validate_relative_path(recordstore.task_path(story.task), "story report path")
    repo = repo.resolve()
    target = apprepo.local_folder(repo) / "reports" / "inversion" / story_path / "report.html"
    relative = target.relative_to(repo).as_posix()
    try:
        if target.resolve() != target:
            raise TugError(f"cannot write the inversion report through a symbolic link at {relative}")
        if git("ls-files", "--", relative, cwd=repo):
            raise TugError(f"cannot write the inversion report over tracked files at {relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(page)
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    except (OSError, RuntimeError) as error:
        raise TugError(f"the inversion report could not be written to {relative}: {error}") from error
    return target
