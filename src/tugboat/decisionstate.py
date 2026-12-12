"""Replay published, separately confirmed responses for one question and repository."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from tugboat import confirmation, decisionpolicy, paths, reassessment, records, recordverify, risks, signing, teamcopy, waiting
from tugboat.address import TeamRepoAddress
from tugboat.confirmation import digest
from tugboat.errors import TugError
from tugboat.gitrun import git
from tugboat.questionstate import Question
from tugboat.recordstore import Stored, record_path

Record = dict[str, Any]


def related(item: Question, kept: Iterable[Stored]) -> list[Record]:
    task = item.events[0]["task"]
    return [s.record for s in kept if s.record.get("report") == records.DECISION and s.record["task"] == task
            and s.record["decision"]["proposal"]["question_id"] == item.identifier]


def action_text(d: Record) -> str:
    action = d["action"]
    if action == "delegate":
        return f"delegate to {d['to']}"
    if action == "escalate":
        return f"escalate to {d['to']}"
    if action == "defer":
        return f"defer until {d['until']} UTC" if "until" in d else f"defer until event: {d['event']}"
    if action == "withdraw":
        return f"withdraw {d['response']}"
    if action == "evidence":
        return f"condition {d['condition']} via {d['report_id']} / {d['check']}"
    return f"{action} {d['choice']}" + (f" via {d['via']}" if "via" in d else "")


def describe(record: Record) -> str:
    d = record["decision"]
    p = d["proposal"]
    detail = action_text(d)
    if "exception" in p:
        detail += " " + risks.details(p["exception"])
    if d["action"] == "resolve":
        detail += " after reviewing " + ", ".join(sorted(d["seen"]))
    return (f"{record['id']} {record['author']} ({d['role']}): {detail}. Reason: {d['reason']}\n"
            f"  {p['type']} proposal {digest(p)[:12]}: {p['terms']}")


class Review:
    def __init__(self, address: TeamRepoAddress, item: Question, repo: str, commit: str | None,
                 kept: list[Stored], checked: recordverify.Checked, partial: bool, checkout: Path | None = None):
        self.item, self.repo, self.commit = item, repo.casefold(), commit
        self.clone = paths.team_repo_clone(address)
        self.revision = teamcopy.approved_revision(self.clone)
        self.policy = decisionpolicy._approved(self.clone, self.revision)
        if not self.policy or self.policy["confirmation"] != "ssh":
            raise TugError("personal confirmations are disabled in the fetched team policy")
        self.signers = signing.parse_signers(git("show", f"{self.revision}:signers", cwd=self.clone))
        openings = [r for r in item.events if r["question"]["action"] == "open"]
        if partial or not item.details or len(openings) != 1 or item.status == "unverified":
            raise TugError("incomplete question history. Run `tug sync` before deciding")
        self.opening = openings[0]
        self.inputs = reassessment.Inputs(address, checkout, self.opening["task"], repo, commit, kept, checked, partial, self.revision)
        self.scope = [r.casefold() for r in item.details["repos"]]
        self.answers = [r for r in item.events if r["question"]["action"] == "respond"]
        if any(record_path(r) not in checked.published for r in [self.opening, *self.answers]):
            raise TugError("publish the question and its answers, then sync before deciding")
        self.checks = [s.record for s in kept if s.record.get("report") == records.CHECKS
                       and s.record["task"] == self.opening["task"] and s.record["repo"].casefold() == self.repo]
        self.published = checked.published
        self.history: list[Record] = []
        self.notes: list[str] = []
        self.decided_proposal: str | None = None
        self.deferrals: list[Record] = []
        self.prior = related(item, kept)
        for r in self.prior:
            if r["repo"].casefold() != self.repo:
                self.notes.append(f"{r['repo']}: review separately in that repository ({r['id']}).")
                continue
            if r["team_repo_revision"] != self.revision:
                self.notes.append(f"Earlier team revision. Review again. {describe(r)}")
                continue
            if record_path(r) not in self.published:
                raise TugError("a decision is unpublished. Publish and sync before relying on it")
            confirmation.verify(address, r, self.signers)
            self.history.append(r)
            self.notes.append(describe(r))
        history = self.answers + self.history
        self.seen = {r["id"]: digest(r) for r in history}
        if len(self.seen) != len(history):
            raise TugError("duplicate response ID in this question")
        self.by_id = {r["id"]: r for r in self.history}
        self.withdrawn = {r["decision"]["response"] for r in self.history if r["decision"]["action"] == "withdraw"}
        for r in self.history:
            if not r["decision"]["seen"].items() <= self.seen.items():
                raise TugError("an earlier response is missing or changed. Review the shared history")
            self.authorize(r)
        inactive = self._inactive()
        active = [r for r in self.history if r["id"] not in inactive]
        self.votes = [r for r in active if r["decision"]["action"] in ("confirm", "resolve")]
        self.evidence = [r for r in active if r["decision"]["action"] == "evidence"]
        self.actions = [r for r in active if r["decision"]["action"] in ("delegate", "escalate", "defer", "withdraw")]
        self.addresses = {r["id"] for r in self.answers + self.votes}
        if self.addresses:
            self.notes.append("IDs for resolution: " + ", ".join(sorted(self.addresses)))
        if item.status == "conflict" and len({r["question"]["answer"] for r in self.answers}) < 2:
            raise TugError("the original conflicting responses are unavailable")

    def _inactive(self) -> set[str]:
        # Follow explicit references, independent of delivery order and wall clocks.
        inactive = self.withdrawn.copy()
        for withdrawal in self.history:
            if withdrawal["decision"]["action"] != "withdraw":
                continue
            target = withdrawal["decision"]["response"]
            affected = {r["id"] for r in self.history if r["decision"].get("via") == target}
            inactive.update(affected)
            if self.by_id[target]["decision"]["action"] in ("confirm", "resolve"):
                affected.add(target)
            for r in self.history:
                d = r["decision"]
                if (d["action"] in ("resolve", "evidence") and withdrawal["id"] not in d["seen"]
                        and affected.intersection(d["seen"])):
                    inactive.add(r["id"])
        return inactive

    def authorize(self, record: Record) -> Record:
        d, author = record["decision"], record["author"].casefold()
        p = d["proposal"]
        if d["opening"] != digest(self.opening) or not set(p["repos"]).issubset(self.scope):
            raise TugError("the decision does not match the opening question and scope")
        rule = self.policy["rules"].get((p["type"], self.repo))
        if not rule:
            raise TugError("no assigned authority for this decision type and repository")
        risks.authorize(rule, p)
        roles = self.policy["roles"]
        if d["action"] == "withdraw":
            original = self.by_id.get(d["response"])
            if (not original or original["author"].casefold() != author or original["decision"]["role"] != d["role"]
                    or original["decision"]["proposal"] != p or original["decision"]["action"] == "withdraw"):
                raise TugError("withdraw only your own response for this role and proposal")
            if record["id"] not in self.by_id and d["response"] in self.withdrawn:
                raise TugError("that response has already been withdrawn")
            return rule
        if d["action"] == "evidence":
            eligible = [p["conditions"][d["condition"] - 1]["role"]]
        elif d["action"] == "resolve" and rule["mode"] == "final":
            eligible = [rule["final"]]
        else:
            eligible = rule["roles"]
        role = roles.get(d["role"], {})
        accounts = role.get("accounts", [])
        if "via" in d:
            route = self.by_id.get(d["via"])
            if not route or (record["id"] not in self.by_id and d["via"] in self.withdrawn):
                raise TugError("the delegation or escalation is unavailable or withdrawn")
            grant = route["decision"]
            if (grant["action"] not in ("delegate", "escalate") or grant["proposal"] != p
                    or grant["role"] != d["role"] or self.seen[route["id"]] != d["seen"][route["id"]]):
                raise TugError("the referral must match the exact proposal and role")
            accounts = [grant["to"]] if grant["action"] == "delegate" else roles.get(grant["to"], {}).get("accounts", [])
        if d["role"] not in eligible or author not in accounts:
            raise TugError("the signing account cannot take this action for the specified role")
        if d["action"] == "delegate" and d["to"] not in role["substitutes"]:
            raise TugError("the recipient must be a listed substitute for this role")
        if d["action"] == "escalate" and d["to"] != role["escalate_to"]:
            raise TugError("the referral must follow the configured escalation route")
        if any(c["role"] not in roles for c in p["conditions"]):
            raise TugError("an evidence role is missing from the team policy")
        if any("check" not in c for c in p["conditions"]):
            raise TugError("name the required check in each condition before signing")
        return rule

    def check_report(self, d: Record) -> Record:
        condition = d["proposal"]["conditions"][d["condition"] - 1]
        if self.commit != condition["commit"]:
            raise TugError("the checked-out commit differs from the candidate build")
        matches = [(r, c) for r in self.checks if r["commit"] == self.commit and r["team_repo_revision"] == self.revision
                   for c in r["checks"] if c["name"] == d["check"]]
        selected = [(r, c) for r, c in matches if r["id"] == d["report_id"]]
        if len(selected) != 1 or record_path(selected[0][0]) not in self.published:
            raise TugError("a matching published check report is required for this story, repository, revision and commit")
        report, check = selected[0]
        if check["status"] != records.PASSED or d["report_hash"] != digest(report):
            raise TugError("the referenced check did not pass or the report changed")
        if any(r["id"] != report["id"] and datetime.fromisoformat(r["at"]) >= datetime.fromisoformat(report["at"]) and c["status"] != records.PASSED for r, c in matches):
            raise TugError("a subsequent or simultaneous check did not pass")
        return report

    def require_reviews(self, proposal: Record, rule: Record, seen: dict[str, str]) -> None:
        reviewed = {r["decision"]["role"] for r in self.votes if r["id"] in seen
                    and r["decision"]["action"] == "confirm" and r["decision"]["proposal"] == proposal}
        missing = set(rule["roles"]) - reviewed
        if rule["mode"] == "final" and missing:
            raise TugError("waiting for review by " + ", ".join(sorted(missing)))
        if not reviewed and not any(r["id"] in seen for r in self.answers):
            raise TugError("the exact proposal needs a review before resolution")

    def outcome(self) -> tuple[str, str]:
        self.needs_reassessment = False
        self.deferrals.clear()
        status, message = self._outcome()
        pending = []
        for r in self.actions:
            d = r["decision"]
            if any(r["id"] in v["decision"]["seen"] and
                   (v["decision"]["role"] == d["role"] or v["decision"]["action"] == "resolve")
                   for v in self.votes):
                continue
            if d["action"] == "defer" and any(
                other["decision"]["action"] == "defer" and other["decision"]["role"] == d["role"]
                and other["decision"]["proposal"] == d["proposal"] and r["id"] in other["decision"]["seen"]
                for other in self.actions
            ):
                continue
            if d["action"] == "withdraw":
                target = self.by_id[d["response"]]["decision"]
                if target["action"] == "evidence" and status != "pending":
                    continue  # Check the remaining evidence independently.
                pending.append(f"Withdrawn {d['response']}. Review affected work in {self.repo}: {self.item.details['scope']} ({d['proposal']['terms']}).")
            elif d["action"] == "defer":
                self.deferrals.append(d)
                pending.append(f"{d['role']} chose to {action_text(d)}. Review remains open.")
            elif status == "pending":
                pending.append(f"{d['role']}: {action_text(d)} ({r['id']}).")
        if pending:
            if status in ("approved", "rejected", "risk-accepted"):
                self.decided_proposal = None
                return "pending", "\n".join(pending)
            message = "\n".join([*pending, message])
        return status, message

    def _outcome(self) -> tuple[str, str]:
        if not self.votes:
            if not self.history and any("exception" in r["decision"]["proposal"] and r["repo"].casefold() == self.repo
                                        for r in self.prior):
                return "pending", "Earlier team revision. The exception needs a new decision."
            return ("conflict" if self.item.status == "conflict" else "pending", "Waiting for an authorised response.")
        kinds = {r["decision"]["proposal"]["type"] for r in self.votes}
        if len(kinds) != 1:
            return "conflict", "Decision types disagree. The team must clarify authority."
        rule = self.authorize(self.votes[0])
        reviews = [r for r in self.votes if r["decision"]["action"] == "confirm"]
        resolutions = [r for r in self.votes if r["decision"]["action"] == "resolve"]
        required = {r["id"] for r in reviews + self.answers}
        if resolutions:
            # A later resolution supersedes only events it explicitly names. Concurrent dissent stays visible.
            for r in resolutions:
                d = r["decision"]
                self.require_reviews(d["proposal"], rule, d["seen"])
            candidates = [r for r in resolutions if required.issubset(r["decision"]["seen"])]
            active = [r for r in candidates if all(
                other["id"] in r["decision"]["seen"] or
                (other["decision"]["proposal"], other["decision"]["choice"]) ==
                (r["decision"]["proposal"], r["decision"]["choice"]) for other in resolutions)]
            if not active:
                return "conflict", "A resolution must address all conflicting responses."
        else:
            active = reviews
            if self.item.status == "conflict" or any(not {a["id"] for a in self.answers}.issubset(r["decision"]["seen"]) for r in reviews):
                return "conflict", "Review the reported answers and explicitly resolve them."
        choices = {(digest(r["decision"]["proposal"]), r["decision"]["choice"]) for r in active}
        if len(choices) != 1 or any(choice == "object" for _, choice in choices):
            return "conflict", "Objection or competing terms. Explicit resolution required."
        selected = active[0]["decision"]
        p = selected["proposal"]
        if rule["mode"] == "all" or (rule["mode"] == "final" and not resolutions):
            missing = set(rule["roles"]) - {r["decision"]["role"] for r in active}
            if missing:
                return "pending", "Waiting for " + ", ".join(sorted(missing)) + "."
        if rule["mode"] == "final" and not resolutions:
            return "pending", f"Waiting for a final decision by {rule['final']}."
        self.decided_proposal = digest(p)
        if "watch" in p:
            for r in active:
                # A later resolution explicitly names and replaces prior resolutions.
                if any(r["id"] in other["decision"]["seen"] and other["decision"]["action"] == "resolve"
                       and (rule["mode"] != "all" or other["decision"]["role"] == r["decision"]["role"])
                       for other in active):
                    continue
                before = r["decision"]["basis"]
                changed, missing = reassessment.changes(before, self.inputs.snapshot(p["watch"], before))
                if changed or missing:
                    self.needs_reassessment = True
                    self.decided_proposal = None
                    if missing:
                        changed.append("unverified inputs: " + ", ".join(missing))
                    return ("pending" if not missing else "unverified",
                            f"Review required for {self.item.details['scope']}. " + ". ".join(changed) +
                            f". Earlier reason: {r['decision']['reason']} Proposal: {p['reason']}")
        if selected["choice"] == "reject":
            return "rejected", f"Rejected proposal {digest(p)[:12]}. Choose another approach."
        exception = p.get("exception")
        if exception:
            try:
                fingerprint, finding = risks.evidence(self.inputs, exception)
                if any(r["decision"]["failure_hash"] != fingerprint for r in active):
                    raise TugError("failure evidence changed")
            except (TugError, OSError) as error:
                self.decided_proposal = None
                self.needs_reassessment = True
                return "pending", f"Exception inactive: {error}. Review {self.item.details['scope']}."
        waiting = []
        for number, condition in enumerate(p["conditions"], 1):
            if condition["repo"] != self.repo:
                continue
            reason = "no confirmed report"
            for r in self.evidence:
                d = r["decision"]
                reviewed = any(v["id"] in d["seen"] and v["decision"]["proposal"] == p
                               and v["decision"]["choice"] == "approve" for v in self.votes)
                if reviewed and d["proposal"] == p and d["condition"] == number and r["commit"] == condition["commit"]:
                    try:
                        self.check_report(d)
                    except TugError as error:
                        reason = str(error)
                    else:
                        break
            else:
                waiting.append(f"Condition {number} pending for {condition['role']} on {condition['commit']}: {condition['evidence']} ({reason})")
        if waiting:
            self.needs_reassessment = True
            return "pending", "\n".join(waiting)
        if exception:
            authors = ", ".join(sorted({r["author"] + " (" + r["decision"]["role"] + ")" for r in active}))
            due = "Review due" if exception["review_on"] <= risks.today() else "Review"
            return ("risk-accepted", f"Risk accepted by {authors}. {due} {exception['review_on']}. "
                    f"Expires {exception['expires']} UTC. Owner: {exception['owner']}. "
                    f"Scope: {self.item.details['scope']}. Failure: {finding}. "
                    f"Reason: {p['reason']} Mitigation: {exception['mitigation']} Corrective action: {exception['corrective_action']}")
        return "approved", f"Approved proposal {digest(p)[:12]} for {self.repo} only. {p['terms']}"


def apply(address: TeamRepoAddress, items: list[Question], kept: list[Stored], checked: recordverify.Checked,
          repo: str, commit: str | None, checkout: Path | None = None) -> list[Question]:
    """Use the same result for show, list, the session brief and handovers."""
    from tugboat import questionstate, recordstore

    affected = {(s.record["task"]["key"], s.record["decision"]["proposal"]["question_id"])
                for s in kept if s.record.get("report") == records.DECISION}
    gaps = questionstate.gaps(checked)
    result = []
    for q in items:
        if (q.key, q.identifier) not in affected:
            result.append(q)
            continue
        partial = checked.listing.cut_short or recordstore.task_path(q.events[0]["task"]).casefold() in gaps
        try:
            review = Review(address, q, repo, commit, kept, checked, partial, checkout)
            status, message = review.outcome()
            lines = [message, *review.notes]
            reference = review.decided_proposal
            dates = [date.fromisoformat(d["until"]) for d in review.deferrals if "until" in d]
            q = q._replace(deferred=bool(review.deferrals), review_on=min(dates, default=None),
                           needs_reassessment=review.needs_reassessment)
        except (TugError, OSError) as error:
            reference = None
            status, lines = "unverified", [f"Decision unavailable: {error}"]
        result.append(q._replace(status=status, decision_lines=tuple(lines), decided_proposal=reference))
    return waiting.schedule(address, result)
