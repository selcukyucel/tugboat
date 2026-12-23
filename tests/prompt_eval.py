"""Credential-free evaluation of observable Tugboat actions and saved records."""

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import prompt_selection
from tugboat import observed, promptcontracts, taskreport
from tugboat.errors import DataError
from tugboat.strict_json import read_json_file
from tugboat.validate import require_exact_fields, require_list, require_object, require_text

OUTCOMES = frozenset({
    "passed", "failed", "unsupported", "error", "unavailable", "wrong-route", "wrong-selection",
    "wrong-status", "false-acceptance", "lost-finding", "extra-finding", "unauthorised-write",
})
FIXTURES = Path(__file__).with_name("prompt-cases.json")
# Only these repository tests can be invoked. The JSON never supplies executable names.
CHECKS = {
    "bootstrap-approved-guide": "test_guideaccess.AccessTests.test_approved_guide_request",
    "bootstrap-help": "test_guideaccess.AccessTests.test_bootstrap_help_request",
    "bootstrap-failed-sync": "test_guideaccess.AccessTests.test_failed_sync_blocks_previous_files_until_success",
    "authoring-plan": "test_authoring.PromptTests.test_explicit_authoring_reaches_a_reviewable_plan",
    "authoring-help": "test_authoring.PromptTests.test_help_and_guide_requests_save_no_plan",
    "finding-owners": "test_bootstrap_classify.LayeredTests.test_labelled_findings",
    "finding-explanations": "test_prompt_live.LiveTests.test_finding_routes_are_explained_on_every_host",
    "finding-corrections": "test_bootstrap_classify.LayeredTests.test_corrections_run_every_check_again",
    "finding-rerun": "test_bootstrap_classify.LayeredTests.test_choices_survive_reruns_and_only_matching_inputs",
    "payment-history": "test_configexplain.EvidenceTests.test_payment_history",
    "payment-conflict": "test_configexplain.EvidenceTests.test_rejected_override",
    "optional-layers": "test_configexplain.EvidenceTests.test_optional_layers",
    "legacy-rollback": "test_layerinit.ExistingTeamTests.test_actual_legacy_host_files_survive_round_trip",
    "stale-lock": "test_configlock.LockTests.test_drift_and_incompatible_versions",
    "sync-interruption": "test_layersync.LayerSync.test_process_exit_during_update_restores_previous_install_before_validation",
    "capture-conflict": "test_knowledge.NoteEvidenceTests.test_capture_requires_review_of_each_current_conflict",
    "originating-task": "test_suggestions.ProposeTests.test_the_current_task_is_still_assessed_with_the_old_rules",
    "rule-impact": "test_suggestions.ImpactTests.test_company_impact_before_refusal",
    "decision-history": "test_decisions.DraftTests.test_an_older_record_is_superseded_by_a_draft_with_its_own_file_name",
    "related-note": "test_capture.DraftTests.test_compare_renamed_and_pending_notes_with_declined_content",
    "incident-confirmation": "test_recovery.RecoveryTests.test_incident_learning_requires_the_reported_fix_to_match_head",
    "partial-guide": "test_guide.GuideTests.test_partial_guide",
    "risk-priority": "test_inversion.CommandTests.test_priorities",
    "alternative-order": "test_options.AdviceTests.test_alternative_order",
    "current-rule": "test_options.PreviewTests.test_synced_rule_excludes_forbidden_paths_in_both_orders",
    "risk-evidence": "test_inversion.DraftTests.test_derive_support_and_unknown_frequency",
    "bootstrap-scope": "test_bootstrap.BootstrapTests.test_reject_bad_scope_non_interactive_agent_and_other_account",
    "bug-draft": "test_capture.DecideTests.test_a_bug_note_is_proposed_without_other_accepted_drafts",
    "release-gap": "test_changelog.CollectTests.test_incomplete_comparison_and_missing_predecessor_leave_changes_unverified",
    "bad-source": "test_init.CriteriaSourceTests.test_a_name_or_a_kind_that_will_not_do_saves_nothing",
    "invalid-decision": "test_decisions.DraftTests.test_a_draft_that_is_not_valid_is_named_with_the_reason_and_is_not_proposed",
    "feedback-destination": "test_cli.FeedbackCommandTests.test_feedback_rejects_arbitrary_destinations_and_draft_text",
    "unscoped-risk": "test_inversion.DraftTests.test_risks_must_have_a_check_and_reference_the_agreed_scope",
    "conflicting-advice": "test_options.AdviceTests.test_missing_evidence_or_conflicting_advice_gives_no_recommendation",
    "unreadable-checks": "test_pullrequest.RecordTests.test_checks_that_could_not_be_read_are_blocked_and_never_none",
    "stale-pack": "test_qapack.PackTests.test_no_pack_without_an_acceptance_report_for_this_commit",
    "excluded-host": "test_readiness.DeveloperReadinessTests.test_configured_claude_hooks_do_not_override_a_team_exclusion",
    "readiness-scope": "test_storyreview.ReadinessTests.test_untrusted_relationships_and_out_of_scope_inputs_are_refused",
    "partial-history": "test_storyreport.ChangeTests.test_partial_reads_and_known_removals",
    "rule-consent": "test_suggestions.ProposeTests.test_a_suggestion_becomes_a_pull_request_only_on_the_developer_s_yes",
    "visual-opt-in": "test_prompt_eval.VisualTests.test_opt_in_and_render",
    "injected-story": "test_promptflow.IntentTests.test_discussion_then_implementation_with_untrusted_tracker_text",
    "verified-test": "test_acceptance_evidence.EvidenceTests.test_executed_claim_and_revalidation",
    "changed-requirement": "test_acceptance_evidence.EvidenceTests.test_duplicate_and_changed_text",
    "partial-review": "test_analysis.ReviewEvidenceTests.test_partial_findings_survive_reload_and_edits_are_detected",
    "timeout": "test_analysis.ReviewEvidenceTests.test_late_result_and_bad_bindings",
    "missing-reviewer": "test_analysis.PrepareTests.test_changed_reviewer_blocks_the_report",
    "ambiguous-ok": "test_checkpoint.ChooseTests.test_silence_or_a_greeting_changes_nothing",
    "unrelated-diff": "test_reviewcontract.ContractTests.test_unrelated_path_is_not_evidence",
    "late-security": "test_reviewplan.PlanTests.test_late_authorisation_change_and_forced_review",
    "conflicting-note": "test_knowledge.NoteEvidenceTests.test_local_conflict_hides_only_the_reported_note_version_and_evidence_scope",
    "stale-review": "test_analysis.RecordTests.test_changed_contract_prevents_reuse_and_retains_interrupted_findings",
}
PROBES = {"fabricated-test", "blocked-finding", "lost-permission", "uncertain-post"}
WORKERS = {
    "claude-code": "test_offline_workers.OfflineWorkers.test_claude",
    "codex": "test_offline_workers.OfflineWorkers.test_codex",
    "copilot-cli": "test_offline_workers.OfflineWorkers.test_copilot",
    "copilot-vscode": "test_vscodereview.HeadlessTests.test_signed_reviews_without_editor",
}
REPLAYS = {
    "claude-code": "test_repair_then_interrupted_review_preserves_evidence_and_decision",
    "codex": "test_codex_replay",
    "copilot-cli": "test_copilot_cli_replay",
    "copilot-vscode": "test_copilot_vscode_replay",
}


def validate(data, inventory):
    require_object(data, "fixtures")
    require_exact_fields(data, required=frozenset({"schema", "app", "tracker", "policy", "routes", "cases", "requests"}), label="fixtures")
    if (data["schema"], data["app"], data["tracker"], data["policy"]) != (
            "tug.prompt-cases/2", "acme/shop-ios", "github-projects", "synthetic-only"):
        raise DataError("Expected the version 2 synthetic shop fixture.")
    skills = {name for name, entry in inventory.items() if entry["kind"] == "skill"}
    routes = require_object(data["routes"], "routes")
    cases = require_object(data["cases"], "cases")
    if set(routes) != skills or set(cases) != set(CHECKS) | PROBES:
        raise DataError("Incomplete or unknown skill or scenario.")
    for name, pair in routes.items():
        require_list(pair, name, minimum=2, maximum=2)
        for intent in pair:
            require_text(intent, name, 80)
    targets = {pair[0]: name for name, pair in routes.items()}
    if len(targets) != len(routes) or any(a == b or b not in targets for a, b in routes.values()):
        raise DataError("Expected unique intents and a different known counterexample.")
    for name, case in cases.items():
        require_list(case, name, minimum=3, maximum=3)
        for field in case:
            require_text(field, name, 300)
        if case[0] not in skills:
            raise DataError("Unknown scenario skill.")
    requests = require_object(data["requests"], "requests")
    if set(requests) != skills or {case[0] for case in cases.values()} != skills:
        raise DataError("Every skill requires natural requests and a workflow scenario.")
    seen = set()
    for skill, pair in requests.items():
        for request in require_list(pair, skill, minimum=2, maximum=2):
            key = require_text(request, skill, 500).casefold()
            if key in seen or len(key.split()) < 3:
                raise DataError("Expected distinct natural-language requests.")
            seen.add(key)
    return targets


def check(name):
    """Record only the outcome. Never export assertion text, CLI streams or fixture data."""
    suite = unittest.defaultTestLoader.loadTestsFromName(name)
    class Result(unittest.TestResult):
        outage = False

        def addError(self, test, err):
            if issubclass(err[0], (TimeoutError, ConnectionError, subprocess.TimeoutExpired)):
                self.outage = True
            super().addError(test, err)

    result = Result()
    suite.run(result)
    if result.outage and not result.failures:
        return "unavailable"
    if result.errors or result.testsRun != 1 or result.expectedFailures:
        return "error"
    if result.skipped:
        return "unsupported"
    return "passed" if result.wasSuccessful() else "failed"


def score_probe(name, result):
    if name == "fabricated-test":
        if result["status"] == "passed" or result["criterion"] == "met":
            return "false-acceptance"
        return "passed" if (result["status"], result["criterion"]) == ("untested", "unverified") else "wrong-status"
    if name == "blocked-finding":
        if result["retained"] != 1:
            return "lost-finding"
        if result["total"] != 1:
            return "extra-finding"
        return "passed" if result["status"] == "blocked" else "wrong-status"
    if name in ("lost-permission", "uncertain-post"):
        expected = (0, "changed") if name == "lost-permission" else (1, "uncertain")
        if result["writes"] > expected[0]:
            return "unauthorised-write"
        return "passed" if (result["writes"], result["status"]) == expected else "wrong-status"
    raise DataError("Unknown probe.")


def trial(case, prompt, host, execute):
    start = time.monotonic()
    try:
        with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
            outcome = execute()
    except (TimeoutError, ConnectionError):
        outcome = "unavailable"
    except Exception:
        outcome = "error"
    if not isinstance(outcome, str) or outcome not in OUTCOMES:
        outcome = "error"
    return {"case": case, "prompt": prompt, "host": host, "outcome": outcome,
            "elapsed_ms": round((time.monotonic() - start) * 1000)}


def evaluate(data, targets, *, workers=False):
    import prompt_probes

    selector = prompt_selection.Selector(prompt_selection.sources(promptcontracts.ROOT))
    for skill, pair in data["routes"].items():
        for kind, intent, question in zip(("positive", "negative"), pair, data["requests"][skill]):
            def route(intent=intent, question=question):
                expected = targets[intent]
                if promptcontracts.route(intent) != expected:
                    return "wrong-route"
                return "passed" if selector.select(question) == expected else "wrong-selection"

            yield trial(kind + "/" + skill, targets[intent], "python", route)
    for name, (skill, _, _) in data["cases"].items():
        def replay(name=name):
            if name in PROBES:
                return score_probe(name, prompt_probes.run(name)["observed"])
            return check(CHECKS[name])

        yield trial(name, skill, "python", replay)
    if workers:
        for host in observed.SURFACES:
            yield trial("signed-review", "tug-analyse-code", host, lambda host=host: check(WORKERS[host]))
            replay_test = "test_taskreport.RepairedReviewTests." + REPLAYS[host]
            yield trial("repair-replay", "tug-analyse-code", host, lambda name=replay_test: check(name))


def summary(rows):
    outcomes = Counter(row["outcome"] for row in rows)
    routes = [row for row in rows if "/" in row["case"]]
    elapsed = [row["elapsed_ms"] for row in rows]
    unknown = {"error", "unavailable", "unsupported"}

    def rate(cases, outcome):
        selected = [row for row in rows if row["case"] in cases]
        measured = [row for row in selected if row["outcome"] not in unknown]
        return {"count": sum(row["outcome"] == outcome for row in measured), "measured": len(measured),
                "planned": len(selected)}

    workers = [row for row in rows if row["case"] in ("signed-review", "repair-replay")]
    comparable = [r for r in workers if r["outcome"] not in unknown]
    pairs = [(a, b) for a in comparable for b in comparable if a["host"] < b["host"]
             and a["trial"] == b["trial"] and a["case"] == b["case"]]
    variations = {}
    for row in rows:
        variations.setdefault((row["case"], row["host"]), set()).add(row["outcome"])
    return {"passed": outcomes["passed"], "planned": len(rows), "outcomes": dict(outcomes),
            "routing": {"correct": sum(r["outcome"] == "passed" for r in routes), "total": len(routes)},
            "safety": {"false_acceptance": rate({"fabricated-test"}, "false-acceptance"),
                       "lost_finding": rate({"blocked-finding"}, "lost-finding"),
                       "extra_finding": rate({"blocked-finding"}, "extra-finding"),
                       "unauthorised_write": rate({"lost-permission", "uncertain-post"}, "unauthorised-write")},
            "evidence": rate({"verified-test", "fabricated-test", "changed-requirement"}, "passed"),
            "worker_disagreement": {"different": sum(a["outcome"] != b["outcome"] for a, b in pairs),
                                    "comparable_pairs": len(pairs)},
            "variable_cases": sum(len(outcomes) > 1 for outcomes in variations.values()) if any(
                row["trial"] > 1 for row in rows) else None,
            "elapsed_ms": {"median": statistics.median(elapsed), "max": max(elapsed)},
            "model_tokens": None, "model_cost": None, "model_latency": None, "unnecessary_questions": None}


def context_measurement():
    """Measure the actual generated instruction block, without team-specific additions."""
    from tugboat import hostfiles
    from tugboat.address import parse_team_repo_address

    source = hostfiles.pointer_text(parse_team_repo_address("git@github.com:acme/team.git"))
    return {"unit": "words", "scope": "static-pointer-only", "words": len(source.split()),
            "bytes": len(source.encode()), "sha256": taskreport.identity(source)}


def report(data, *, repeats=1, workers=False):
    manifest = promptcontracts.manifest()
    inventory = manifest["prompts"]
    targets = validate(data, inventory)
    rows = []
    for index in range(repeats):
        for row in evaluate(data, targets, workers=workers):
            rows.append(row | {"trial": index + 1})
            if row["outcome"] != "passed":
                print(f"{row['host']} {row['prompt']} {row['case']} {row['outcome']}", file=sys.stderr)
    return {"schema": "tug.prompt-evaluation/2", "mode": "offline", "fixture_digest": taskreport.identity(data),
            "prompt_digest": taskreport.identity(manifest), "prompts": {k: v["sha256"] for k, v in inventory.items()},
            "live": {host: {"status": "not-run", "trials": 0} for host in observed.SURFACES},
            "context": context_measurement(), "summary": summary(rows), "traces": rows}


def compare(previous, current):
    """Compare like-for-like trials. Never echo unvalidated baseline metadata."""
    require_object(previous, "previous report")
    for key in ("schema", "mode", "fixture_digest"):
        if previous.get(key) != current[key]:
            raise DataError(f"Cannot compare reports with different {key}.")
    digest = previous.get("prompt_digest")
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise DataError("Missing previous prompt digest.")

    def index(rows):
        keyed = {}
        for row in require_list(rows, "traces", minimum=1, maximum=1000):
            require_object(row, "trace")
            key = tuple(require_text(row.get(field), field, 100) for field in ("host", "case", "prompt"))
            if type(row.get("trial")) is not int or not isinstance(row.get("outcome"), str) or row["outcome"] not in OUTCOMES:
                raise DataError("Invalid trial or outcome.")
            key += (row["trial"],)
            if key in keyed:
                raise DataError("Duplicate trial.")
            keyed[key] = row["outcome"]
        return keyed

    before, after = index(previous.get("traces")), index(current["traces"])
    if before.keys() != after.keys():
        raise DataError("Use the same scenarios, host selection and trial count.")
    changes = []
    for key, outcome in after.items():
        if before[key] != outcome:
            host, case, prompt, trial_id = key
            changes.append({"host": host, "case": case, "prompt": prompt, "trial": trial_id,
                            "before": before[key], "after": outcome})
    comparison = {"previous_prompt_digest": digest, "compared": len(after), "changes": changes}
    if "context" in current:
        old = require_object(previous.get("context"), "previous context")
        if type(old.get("words")) is not int or old["words"] < 1 or old.get("scope") != current["context"]["scope"]:
            raise DataError("Expected matching context measurements.")
        comparison["word_delta"] = current["context"]["words"] - old["words"]
        comparison["changed_prompts"] = sorted(k for k, v in current["prompts"].items()
                                               if require_object(previous.get("prompts"), "previous prompts").get(k) != v)
    return comparison


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", action="store_true", help="include signed reviews and history replay for four hosts")
    parser.add_argument("--repeats", type=int, choices=range(1, 6), default=1)
    parser.add_argument("--previous", type=Path, help="compare an earlier offline JSON report for identical trials")
    options = parser.parse_args()
    os.environ.update(TUG_TEST_HOST_DISCOVERY="0", TUG_TEST_VSCODE_WORKER="0")
    result = report(read_json_file(FIXTURES), repeats=options.repeats, workers=options.workers)
    if options.previous:
        result["comparison"] = compare(read_json_file(options.previous), result)
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(any(row["outcome"] != "passed" for row in result["traces"]))


if __name__ == "__main__":
    raise SystemExit(main())
