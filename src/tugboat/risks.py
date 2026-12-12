"""Bind a time-limited risk decision to one published failure. Never change a result."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tugboat import acceptance, confirmation, decisionpolicy, formats, records, recordverify, taskstate
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.reassessment import Inputs
from tugboat.recordstore import record_path
from tugboat.validate import require_exact_fields, require_list, require_object, require_text, validate_date, validate_slug

Record = dict[str, Any]


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _source(value: object, *, policy: bool) -> str:
    name = require_text(value, "exception source", 70)
    if name.startswith("check:"):
        check = validate_slug(name[6:], "check name", 60)
        if re.search(r"secret|credential|permission|protected-path", check, re.I):
            raise DataError("secret and permission checks cannot have exceptions")
    elif policy:
        if name not in ("analysis", "acceptance"):
            raise DataError("name a specific check:NAME, analysis or acceptance")
    elif not re.fullmatch(r"(finding|criterion):[1-9][0-9]{0,2}", name):
        raise DataError("name one check:NAME, finding:N or criterion:N")
    return name


def eligible(rule: Record) -> bool:
    return (rule["status"] == "adopted" and not rule["forbidden_added_paths"] and not rule["feature_flag_paths"]
            and not re.search(r"secret|credential|permission|protected path", rule["title"], re.I))


def allowed(raw: object, platform: str) -> set[tuple[str, str]]:
    result = set()
    for value in require_list(raw, "exceptions", minimum=1, maximum=100):
        item = require_object(value, "permitted exception")
        require_exact_fields(item, required=frozenset({"rule", "source"}), label="permitted exception")
        rule = formats.validate_rule_id(item["rule"], "exception rule")
        if formats.rule_scope(rule) not in ("company", platform):
            raise DataError("the exception rule is outside this repository's platform")
        pair = (rule, _source(item["source"], policy=True))
        if pair in result:
            raise DataError("duplicate permitted exception")
        result.add(pair)
    return result


def validate(raw: object) -> Record:
    item = require_object(raw, "exception")
    text = ("impact", "mitigation", "corrective_action", "owner")
    fields = {"rule", "source", "report_id", "commit", "review_on", "expires", *text}
    require_exact_fields(item, required=frozenset(fields), label="exception")
    result = {name: decisionpolicy.line(item[name], name) for name in text}
    result.update(rule=formats.validate_rule_id(item["rule"], "exception rule"),
                  source=_source(item["source"], policy=False),
                  report_id=records._record_id(item["report_id"], "failure report ID"),
                  commit=records._revision(item["commit"], "exception commit"),
                  review_on=validate_date(item["review_on"], "review date"),
                  expires=validate_date(item["expires"], "expiry date"))
    if result["review_on"] >= result["expires"]:
        raise DataError("review the risk before its expiry date")
    return result


def source_kind(source: str) -> str:
    return {"finding": "analysis", "criterion": "acceptance"}.get(source.partition(":")[0], source)


def authorize(rule: Record, proposal: Record) -> None:
    permitted = rule.get("exceptions", set())
    item = proposal.get("exception")
    if item and (item["rule"], source_kind(item["source"])) not in permitted:
        raise TugError("the team policy does not permit this exception for this decision type and repository")
    if permitted and not item:
        raise TugError("this decision type requires a specific exception")


def _applicable(r: Record, source: str) -> bool:
    if source.startswith("check:"):
        return r.get("report") == records.CHECKS and any(c["name"] == source[6:] for c in r["checks"])
    return r.get("report") == source


def _latest(history: list[Record], source: str, commit: str) -> Record:
    candidates = [r for r in history if r.get("commit") == commit and _applicable(r, source)]
    if not candidates:
        raise TugError("no matching failure report for this commit")
    newest = max(datetime.fromisoformat(r["at"]) for r in candidates)
    matches = [r for r in candidates if datetime.fromisoformat(r["at"]) == newest]
    if len(matches) != 1:
        raise TugError("simultaneous reports leave the failure unverified")
    return matches[0]


def latest(inputs: Inputs, source: str) -> Record:
    if inputs.partial or not inputs.commit:
        raise TugError("incomplete history or missing candidate commit")
    report = _latest(inputs.records, source, inputs.commit)
    if record_path(report) not in inputs.published or report["team_repo_revision"] != inputs.revision:
        raise TugError("the latest report must be published and match the current team revision")
    return report


def failures(report: Record, rule: str, source: str) -> dict[str, str]:
    """Return only observed failures. Missing, blocked and untested results are ineligible."""
    if source == "analysis":
        return {f"finding:{i}": f["title"] for i, f in enumerate(report["findings"], 1)
                if report["status"] == records.FAILED and f["rule"] == rule}
    if source == "acceptance":
        return {f"criterion:{i}": c["text"] for i, c in enumerate(report["criteria"], 1)
                if c["status"] == records.NOT_MET and c["evidence"]}
    return {source: c["summary"] or c["name"] for c in report["checks"]
            if c["name"] == source[6:] and c["status"] == records.FAILED}


def evidence(inputs: Inputs, item: Record) -> tuple[str, str]:
    if item["expires"] <= today():
        raise TugError("exception expired. An extension needs a new decision")
    if item["commit"] != inputs.commit:
        raise TugError("exception is for another commit")
    source = source_kind(item["source"])
    report = latest(inputs, source)
    if report["id"] != item["report_id"]:
        raise TugError("failure evidence changed. Review the latest report")
    finding = failures(report, item["rule"], source).get(item["source"])
    if not finding:
        raise TugError("the report does not show the specified failure for this rule")
    if source == "acceptance" and inputs.checkout:
        observed = acceptance.observation(inputs.checkout, inputs.task)
        if observed and observed.digest != taskstate.criteria_digest(c["text"] for c in report["criteria"]):
            raise TugError("the acceptance criteria changed")
        if observed and inputs.snapshot(["criteria"])["criteria"] == "unknown":
            raise TugError("the acceptance criteria are unverified")
    if source in ("analysis", "acceptance"):
        index = int(item["source"].split(":")[1]) - 1
        detail = report["findings"][index]["detail"] if source == "analysis" else report["criteria"][index]["evidence"]
        finding += " — " + detail
    from tugboat.brief import one_line

    return confirmation.digest(report), one_line(finding, 5000)


def details(item: Record) -> str:
    return (f"{item['rule']} {item['source']} at {item['commit'][:12]}, report {item['report_id']}. "
            f"Impact: {item['impact']} Mitigation: {item['mitigation']} "
            f"Corrective action: {item['corrective_action']} Owner: {item['owner']}. "
            f"Review {item['review_on']}. Expires {item['expires']} UTC.")


def preview(rule: Record, proposal: Record | None, inputs: Inputs) -> list[str]:
    lines = []
    if proposal:
        try:
            authorize(rule, proposal)
            if item := proposal.get("exception"):
                lines.append(details(item))
                _, finding = evidence(inputs, item)
                lines.append("Failed result: " + finding)
                if item["review_on"] < today():
                    raise TugError("select a current or future review date")
        except TugError as error:
            lines.append(f"Exception ineligible: {error}.")
        return lines
    for rule_id, source in sorted(rule.get("exceptions", ())):
        lines.append(f"Permitted source for {rule_id}: {source}.")
        try:
            report = latest(inputs, source)
        except TugError as error:
            lines.append(f"  Unavailable: {error}.")
            continue
        for name, title in failures(report, rule_id, source).items():
            lines.append(f"  {name} failed: {' '.join(title.split())} Report {report['id']} at {report['commit']}.")
    return lines


def lines(address: TeamRepoAddress, task: Record, repo: str, commit: str | None, *,
          checkout: Path | None = None, checked: recordverify.Checked | None = None,
          gaps: list[str] | None = None) -> list[str]:
    """Pair the historical failure with the current decision for the specified candidate."""
    from tugboat import decisionstate, detect, questionstate, recordstore

    if checked is None:
        listing = recordstore.read_all(address, task)
        if not any("exception" in s.record["decision"]["proposal"] for s in listing.records if s.record.get("report") == records.DECISION):
            return []
        checked = recordverify.load(address, task, listing=listing)
    scoped = [s for s in checked.listing.records if s.record["task"]["tracker"] == task["tracker"]
              and s.record["task"]["key"].casefold() == task["key"].casefold()]
    kept, _ = taskstate.within_window(scoped)
    related = [s.record for s in kept if s.record.get("report") == records.DECISION
               and s.record["repo"].casefold() == repo.casefold()
               and "exception" in s.record["decision"]["proposal"]]
    if not related:
        return []
    if checkout:
        remote = detect.remote_address(checkout)
        if not remote or remote.slug.casefold() != repo.casefold():
            checkout = None
    questions = questionstate.compute(kept, repo, task=task, partial=checked.listing.cut_short,
                                      incomplete=questionstate.gaps(checked))
    ids = {r["decision"]["proposal"]["question_id"] for r in related}
    selected = [q for q in questions if q.identifier in ids]
    outcomes = {q.identifier: q for q in decisionstate.apply(address, selected, kept, checked, repo, commit, checkout)}
    history = [s.record for s in kept if s.record["repo"].casefold() == repo.casefold()]
    result = []
    shown = set()
    for r in related:
        p = r["decision"]["proposal"]
        identifier = p["question_id"]
        q = outcomes.get(identifier)
        if q and q.decided_proposal and q.decided_proposal != confirmation.digest(p):
            continue
        item = p["exception"]
        key = (identifier, item["report_id"], item["source"], item["expires"])
        if key in shown:
            continue
        shown.add(key)
        label = f"{item['rule']} {item['source']} at {item['commit'][:12]}"
        dates = f"Review {item['review_on']}. Expires {item['expires']} UTC."
        if commit != item["commit"]:
            result.append(f"{label}: exception inactive for this candidate. {dates}")
            continue
        source = source_kind(item["source"])
        try:
            current = _latest(history, source, commit)
        except TugError:
            status = "unverified"
        else:
            if source == "analysis":
                status = current["status"]
            elif source == "acceptance":
                status = acceptance.overall(acceptance.Judged(current["criteria"], current["blocked_reason"], ()))
            else:
                status = next(c["status"] for c in current["checks"] if c["name"] == source[6:])
            if current["id"] != item["report_id"]:
                label += " (superseded report)"
                label += f". Latest {source}"
        label += f" {status}"
        if status != records.PASSED and gaps is not None:
            gap = f"{repo} {source} {status}"
            if gap not in gaps:
                gaps.append(gap)
        if not q or q.status == "unverified" or not q.decision_lines:
            result.append(f"{label}: exception unverified. {dates}")
            continue
        summary = q.decision_lines[0].replace("\n", " ")
        if q.status == "risk-accepted":
            result.append(f"{label}. {summary}")
        else:
            result.append(f"{label}: no active exception. {dates} {summary}")
    return result
