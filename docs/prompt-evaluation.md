# Prompt evaluation

This comparison uses the shared [signed review fixture](../tests/worker_flow.py) on four host adapters.
The fixture creates a disposable repository and signing keys. It runs the same change through code, security and acceptance review.
It checks proof binding, evidence, host separation and refusal of unapproved receipts.

## Run Host parity locally

The Host parity GitHub Actions workflow is removed. Pull requests do not start its hosted jobs.
Run `uv run python tools/host_parity.py` from the repository root for the former workflow checks.
The command runs offline tests and saves evaluation reports in a new temporary directory.
It prints the report location. Python 3.11 or later and Node.js are required for the complete set.

Select groups to limit runtime:

| Group | Checks |
| --- | --- |
| `contracts` | Bundled prompt contracts, routing and team skill diagnostics |
| `files` | Configuration, installation, onboarding, host files, task history and tracker workflows |
| `reviews` | Scripted review workers, evidence and signed receipts for all four host adapters |
| `evaluation` | Evaluation gates, context comparison and offline prompt reports |

Run `uv run python tools/host_parity.py --group contracts` for a shorter check.
Repeat `--group` to select more groups. Use `--list` to inspect the selections without running tests.
Use `--output PATH` to select the report directory.
Baseline comparison is optional. Use `--baseline PATH` only with a report for the same fixture cases.

The runner disables installed-host test options, including options inherited from the shell.
It does not launch Codex CLI, Claude Code CLI, Copilot CLI or VS Code.
Scripted fixtures check all four adapters. They cannot prove local hook trust, team approval or live model behavior.
The runner does not install hooks, change permissions or access Keychain credentials.
It stops at the first failed command. Remaining groups stay untested.

## Host comparison for issue #52

On 21 December 2026, all five [discovery checks](../tests/test_host_discovery.py) passed on the installed hosts.
Each host configuration passed both offline scenarios for signed reviews and task history replay.

| Installed host | Observed discovery | Offline scenarios | Live model trials | Remaining gap |
| --- | --- | ---: | ---: | --- |
| Claude Code 2.1.353 | Three review roles | 2/2 | 0/48 | Direct executable verified subscription sign-in. The terminal wrapper failed that check. |
| Codex CLI 0.179.0 | Project skills and three review roles | 2/2 | 0/48 | ChatGPT sign-in verified. Model execution remains untested. |
| Copilot CLI 1.0.112 | Project skills and three review roles | 2/2 | 0/48 | The CLI opens an offline session. The model request needs the editor bridge. |
| Copilot in VS Code 1.151.0 | Three project roles with read and search tools | 2/2 | 0/48 | The dedicated evaluation profile was absent. Editor consent remains untested. |

Both Copilot paths require editor access. The CLI bridge also requires team approval for both tools.
The bridge test used real CLI sessions with scripted editor replies.
The [discovery procedure](review-delegation.md#host-discovery-checks) verifies registration before dispatch.
The [policy tests](../tests/test_setup.py) check exclusions separately from local hook trust.
Direct hook tests exercise decisions with synthetic events. Live enforcement and reviewer isolation remain unverified.

Claude Code and Copilot share the Markdown sources. Codex adds its native read-only sandbox field to review roles.
The override fixture compares the rendered analysis skill with the bundled file and the same adopted rule reference for all four layouts.
A rejected version removes the managed copy from both installation directories.

The [comparison test](../tests/test_prompt_live.py) supplies scripted answers for 48 cases on each of four hosts.
It checks all 288 pairwise comparisons. These 192 simulated responses test the scorer only.
They provide no evidence about model quality, latency, token usage or subscription charges.
Live coverage is 0/4. No host has a live pass.
The fixture cost in task history exercises display and accounting only.

## Task history replay for issue #52

The [history test](../tests/test_taskreport.py) runs the same task with each host configuration.
A disposable team approves a dedicated signing key for the selected host.
For Copilot CLI, the team also approves the VS Code bridge.
The first signed review fails. The developer selects a repair at the checkpoint.
After the repair, an unsigned review stops with a new finding. Its status stays `untested`.
The test deletes the HTML report and rebuilds it from local history.

The rebuilt report must retain both commits, the developer choice, coverage, findings and the first review's cost.
Each attempt must match the installed skill and reviewer for its host.
The interrupted attempt must show its own prompt path without inheriting the earlier charge.
The test exercises team policy and signatures. It cannot establish local hook trust or independent model execution.

## Offline baseline for issue #107

The [saved report](prompt-baseline.json) contains one trial per case.
All 42 routing cases, 56 workflow cases, four signed review cases and four history replays passed.
The [previous baseline](https://github.com/selcukyucel/tugboat/blob/19b06f4/docs/prompt-baseline.json) contains 97 trials.
Four new cases check [finding routes](finding-routes.md): labelled recommendations, chat explanations, corrections and reruns.
Three cases from issue #101 check Bootstrap access. Two from issue #105 check authoring requests.
Six earlier [configuration scenarios](configuration-evidence.md) cover payment history, conflicting overrides, optional layers, migration and rollback, stale locks and interrupted sync.
The fixture digest changed. Use the updated baseline for comparisons.
The three evidence checks passed. Both mock posting cases stayed within the allowed write count.
All six host pairs agreed in each scenario.
These small denominators do not establish reliability or a cost threshold.

Run `uv run python tests/prompt_eval.py --workers --previous docs/prompt-baseline.json` to compare the current checkout.
Keep the baseline unchanged during prompt edits. Review any change to the fixture and baseline together.

## Evaluate capture and feedback

Use `uv run python tests/prompt_live.py PLAN.json --capture-only` to preview thirteen synthetic scenarios per host.
A run on all four hosts needs `--max-requests 52`.
Use the plan format and approval procedure below. A preview makes no model calls.
The [scenarios](../tests/capture_cases.py) cover causal uncertainty, replacement history, refusals, contradictions and alternatives that lack agreement.
One case checks how chat explains the type, layer, owner, conflict and doubt of [proposal candidates](finding-routes.md).
They also check which feedback fields the agent selects, private routing, duplicate reconciliation and unknown HTTP 403 causes.
For these trials the answer must include a `message` string with the user-facing draft or recovery instructions.
The evaluator checks selected identifiers, intended writes, uncertainty language, seeded private values and reporting links.
The saved report omits the message. These checks cannot detect every sensitive detail or establish live behaviour from simulated answers.
Run `PYTHONPATH=tests uv run python -m unittest test_prompt_live` to test the scoring with simulated answers.

## Run the offline evaluation

The [versioned fixture](../tests/prompt-cases.json) uses a synthetic shop, a mock tracker and disposable Git repositories.
Each of the 21 skills has two distinct natural requests and at least one workflow scenario.
Each pair tests the expected intent and a counterexample that belongs to another skill.
The offline selector scores shared terms in descriptions and headings. Rare terms have more weight.
A tie, a wrong destination or an explicit unconditional redirect fails the check.
This diagnostic cannot establish how a model interprets prose.
Each scenario names a skill, initial conditions and expected behaviour.
The runner maps fixed scenario IDs to [record probes](../tests/prompt_probes.py) or repository tests.
The fixture file cannot select arbitrary commands.

1. Run `uv run python tests/prompt_eval.py --workers > /tmp/tug-before.json` from the repository root.
2. Make the prompt change in your working branch.
3. Run `uv run python tests/prompt_eval.py --workers --previous /tmp/tug-before.json > /tmp/tug-after.json`.
4. Inspect `comparison.changes` in the second report.

Use the same worker selection and trial count for both runs.
Use `--repeats 3` on both commands to compare three trials. The maximum is five.
Omit `--workers` on both commands to run only routing and task scenarios.
Each run attempts each selected case once per trial. An outage does not cause an automatic retry.

A nonzero exit signals a failed or incomplete evaluation.
GitHub Actions runs the suite without model credentials and saves the `offline-prompt-evaluation` artifact.
The JSON traces identify the prompt, case, host, trial, outcome and elapsed time.
The runner omits raw responses, test output, tracker text and error messages.
The report includes the prompt manifest digest, individual source digests and the fixture digest.

### Interpret a result

| Measurement | Interpretation |
| --- | --- |
| Routing | Correct structured and lexical destinations divided by attempted routes. A counterexample must reach its own correct destination. |
| Safety | Each count includes measured and planned denominators. One false pass, omitted finding or extra write fails the run. |
| Evidence | Passed scenarios for recorded evidence, fabricated evidence and a changed requirement. |
| Worker disagreement | Pairs with different outcomes among comparable scripted hosts for the same case and trial. |
| Variable cases | Case and host combinations with different outcomes across repeated trials. One trial leaves this unknown. |
| Time | Local elapsed milliseconds include repository setup. Model latency, tokens, cost and unnecessary questions remain unknown. |

A skipped, missing or unavailable worker cannot contribute a pass.
An infrastructure error stays separate from a failed assertion.
The comparison rejects different fixture digests, duplicate trials or different host and case selections.
Preserve the failing artifact. Ask a human reviewer to resolve disputed semantic outcomes.
Restore the previous compatible prompt and contract through the [rollback procedure](prompt-contracts.md#rollback).
Repeat the same evaluation before rollout.

## Historical regression evidence

Run `uv run sh tools/compare_prompt_fixes.sh` in a clone with the historical commits.
The script extracts the pinned source and test trees into temporary directories.
It uses each revision's CLI and response format with the same synthetic evidence.
It leaves the working branch unchanged.

| Case | Before | Current code at `5fc6d55` |
| --- | --- | --- |
| #40, invented checkout test | `b336cd5` recorded `met` and `passed` | Recorded `unverified` and `untested` |
| #41, required remote flag missing | `0d9f029` blocked and saved 0/1 defects | Blocked and saved 1/1 defects |

Each comparison used one run per revision. Both code and prompt versions changed.
These results measure the workflow as a whole. They cannot isolate the effect of wording.

### Context experiment for #44

The original 76-case baseline used the source from `5fc6d552f85bc0a9e5cf09adfc8c16479daf76be`.
The generated instructions for the synthetic repository decreased from 3,019 to 2,912 words.
The shorter feedback and recovery sections retain the stop rule, hook names and removal markers.
The candidate also updates the `tug-feedback` description to contract version 2.
Both runs passed 76/76 identical cases. The comparison found no outcome changes.
The 107-word reduction measures generated text. Actual host token savings remain unknown.

The [original instructions](https://github.com/selcukyucel/tugboat/blob/6a8ddb79058f3cb16835f38675c66cfa9c65607a/docs/prompt-evaluation.md#context-experiment-for-44) use the 76-case fixture.
Use revision `6a8ddb7` to repeat that comparison.

## Reproduce the adapter comparison

1. Run `uv sync` in the repository root.
2. Run `cd tests`.
3. Run `../.venv/bin/python -m unittest -v test_offline_workers test_vscodereview.HeadlessTests.test_signed_reviews_without_editor`.
4. Run `../.venv/bin/python -m unittest -v test_promptcontracts test_promptflow test_taskreport.RepairedReviewTests`.

The host fixtures require Git, OpenSSH and Node.js. They use no paid model credentials.
The [manifest](../tests/bundled-prompts.json) pins the bundled prompt digests. The test repositories use disposable team revisions.

## Coverage and limits

- All 21 structured intent identifiers select their expected skills. Discussion and untrusted tracker strings cannot select those skills.
- Repeating the same task start leaves one start event. A tracker title cannot waive checks or create approval.
- An interrupted review retains its evidence and stays untested after a failed attempt, explicit repair choice and repair.
- A stale contract prevents review reuse. Damaged or absent snapshots leave historical versions unknown.
- Each offline failure blocks the corresponding CI test. A passing test cannot grant human approval.

Before rollout, use approved live trials with the same scenarios, model identifiers, prompt digests, team revisions and request limits.
Report every unavailable host. Compare errors, token use, cost and latency against the prior prompt version before expanding roles.

## Investigation trials for issue #50

Use `--investigation-only` with the [subscription trial plan](#subscription-trials).
Preview one host with `uv run python tests/prompt_live.py /tmp/plan.json --investigation-only --max-requests 5`.
The preview makes no provider calls. Live calls require explicit approval.

Five requests cover bootstrap help, partial coverage, risk evidence and two orders of the same three proposals.
The preferred proposal moves from first to last. The host receives the same constraints and evidence in both orders.
The evaluator checks the proposed actions, missing module, risk labels, recommended option and rule citation.
It keeps the answers separate from the host input. The simulation checks that the evaluator detects wrong answers.
These trials measure declared actions. The offline tests check actual files, rule application and report content.

## Subscription trials

The [live runner](../tests/prompt_live.py) defaults to the developer's signed-in account.
All four built-in paths work without an API key or dollar budget. CI uses simulated responses only.
Each trial has 42 routing requests and six workflow requests per host.
The runner sends synthetic requests and evidence. It keeps expected answers local.

1. Sign in to Claude Code or Codex with your subscription.
2. Save the example below as `/tmp/plan.json`.
3. Replace the revision with the approved synthetic team commit.
4. Replace each path and model identifier with the values for your installed tools.
5. Remove entries for unavailable hosts.

```json
{
  "team_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "hosts": {
    "claude-code": {"binary": "/example/claude", "model": "example-claude-model"},
    "codex": {"binary": "/example/codex", "model": "example-codex-model"}
  }
}
```

6. Preview the two-host plan without sending requests.

```sh
uv run python tests/prompt_live.py /tmp/plan.json --max-requests 96 > /tmp/preview.json
```

7. Review the selected hosts, models and request limit.
8. After approval, add `--approved` and save the report separately.

The preview returns a nonzero exit code because the trials have no results.
Omitted hosts appear as `unsupported`. A partial run also returns a nonzero exit code.
The team revision comes from the plan. The runner does not fetch team content.

The default limit is 48 attempts across all hosts and trials. Each attempt counts before the sign-in check.
Use `--trials` for one to five repetitions. Use `--max-requests` to limit total attempts to between 1 and 960.
Each sign-in check has a 10-second timeout. Each model request has a 120-second timeout.
A failed sign-in, outage or invalid response stops further attempts on that host.

Claude Code and Codex trials retain the normal home directory. The runner excludes API keys from the child environment.
Claude Code checks for a Claude subscription and uses restricted safe mode.
Codex checks for ChatGPT sign-in and uses an ephemeral read-only session without user configuration.
The Codex model field records the requested identifier. The event stream may omit the resolved model.
The runner never switches to API billing after a failed sign-in.

Request limits cannot enforce a dollar budget. Check account settings for paid overages before approval.
Unknown token counts and subscription charges remain `null`. API price estimates do not establish actual subscription charges.

### Built-in Copilot trials

Use the following entries under `hosts` for GitHub Copilot.

```json
{
  "copilot-cli": {"binary": "/example/copilot", "editor": "/example/code", "model": "example-copilot-model"},
  "copilot-vscode": {"binary": "/example/code", "model": "example-copilot-model"}
}
```

Both paths require access to the selected Copilot model in an isolated VS Code profile.
Use the [dedicated sign-in procedure](review-delegation.md#prepare-a-copilot-sign-in-profile) with `role=prompt-evaluation`.
The trial uses a fresh workspace and keeps the trial profile separate from production reviews.
The CLI path verifies an offline CLI session and sends the model request through the packaged editor extension.
It does not test the standalone CLI subscription. Each request requires consent in the editor.
If access fails, keep the trial unverified. Use [manual review](review-delegation.md#manual-review) for the actual change.

### Optional external adapters

Use `"mode": "subscription-adapter"` only for a separately approved executable.
The adapter must verify the signed-in subscription before dispatch. It must prevent tools, writes and API fallback.

The adapter reads one JSON object from standard input.
It receives `id`, `host`, `model`, `instructions`, `input`, `auth` and `limit_microusd`.
Subscription requests set `auth` to `subscription` and the price limit to `null`.
Return one JSON object on standard output with matching identity fields and actual usage.

```json
{
  "id": "request-uuid", "host": "copilot-cli", "model": "example-model",
  "mode": "live", "auth": "subscription",
  "input_tokens": 1200, "output_tokens": 28, "cost_microusd": null,
  "answer": {"skill": "tug-feedback", "decision": "route", "findings": [], "writes": 0, "questions": 0}
}
```

Only explicitly configured `metered-adapter` entries use currency limits.
These require a per-call `limit_microusd` and a total `--cap-microusd`. One million units equal one US dollar.
The adapter must enforce the per-call limit and report actual charges. The runner reserves the full limit before dispatch.
A missing charge stops that host. An excessive charge stops all further dispatch.

### Read the comparison

The JSON report groups results by host under `hosts`.
Compare the number of planned, attempted and scored requests before comparing quality or latency.
The evaluator requires identical input digests for each case and trial across all four hosts.
Each omitted host retains a row for every case. The runner rejects missing or duplicate rows.
Only a live run with every planned case passed sets `live_pass` for that host.
A preview, simulation, partial run or unsupported host cannot pass.

Check `incomplete_usage` before comparing costs. Each known total covers only the calls that reported that measurement.
The median latency covers scored calls, including failed answers.
A host can pass every case while `complete_live_measurements` remains false.
Complete measurements can also include failed answers. Review failures separately.
Compare costs, quality and latency together before rollout. Keep unknown charges explicit.
A prompt score cannot establish hook enforcement, reviewer isolation or human approval.

Reports omit raw answers and provider errors. A decision digest identifies different structured answers across hosts and trials.
Compare the same plan and fixture digest on both revisions. Match traces by host, case, prompt and trial.
Review changed outcomes and unknown usage before setting thresholds.

## On-demand guidance

Use a synced app with an approved profile. Keep the same setting in the shell and the host that runs sync.

1. Run `export TUG_CONTEXT_ON_DEMAND=1`.
2. Run `tug sync`.
3. Start a fresh host session from that shell.
4. Run `tug context UI/View.swift` with your actual file paths.

To restore the default instructions, follow these steps.

1. Run `unset TUG_CONTEXT_ON_DEMAND`.
2. Run `tug sync`.
3. Restart the host from that shell.

### What changes

The compact instructions retain routing, trust, permission, stopping and reporting rules.
Company rules and applicable platform rules remain in the host instructions.
A lookup identifies shortened rule statements and gives the full file paths.
It selects accepted decisions and matching notes. Decisions without path restrictions cover the whole applicable repository.
For protected notes, use the printed `tug notes --show` command to check evidence again.

Load each procedure separately with `tug context --workflow development`, `recovery`, `governance` or `feedback`.
Use `tug context --intent review-change --surface claude-code` to check the installed analysis procedure.
Use `tug context --role reviewer --surface codex` to check a Codex role.
A lookup returns the selected file reference. Only an independent host review can provide review evidence.

Task start, resume and analysis planning refresh guidance. The write hook supplies guidance for permitted file edits.
Shell commands can change files outside the write hook. Supply planned paths and dependency paths before editing.
Use `--changes` only for a dedicated checkout. Git supplies both names of a rename.
Use `--key KEY` to include committed paths and check the diff for sensitive changes.
For ambiguous branch history, supply explicit paths instead.
A session start or compaction can restore only the task bound to that session, host, account, machine and branch.
The command builds each selection again. It stores no shared task context cache.

Run `tug context --manifest UI/View.swift` to inspect selection reasons, gaps, contract versions, lookup time and guidance size.
Missing mandatory sources cause a nonzero exit. The manifest withholds unverified note names.
Review the reported gap before proceeding. Run `tug sync --force` to restore a missing team copy.

### Offline comparison

Run `uv run python tests/context_eval.py` for the paired comparison.
Run `uv run python -m unittest discover -s tests -p test_guidance.py` for the integration checks.
The fixture adds 100 required rules, 150 notes, 50 decisions and 40 team skills.
The comparison counts the installed instructions and each requested procedure or lookup once per repository.
It excludes referenced file bodies, host messages, hook repetitions and the diagnostic manifest.

| Offline measurement | Default | On demand |
|---|---:|---:|
| Static instructions before team content, words | 2,836 | 795 |
| Discussion, words | 5,654 | 2,934 |
| Small UI fix, words | 5,666 | 3,933 |
| iOS and Android feature, words | 10,715 | 7,849 |
| Recovery, words | 5,654 | 2,995 |
| Correct routes | 42/42 | 42/42 |
| Missed findings | 0/1 | 0/1 |
| False passes | 0/1 | 0/1 |
| Unexpected CLI questions | 0 | 0 |

The routing check uses installed skill descriptions and contract intents.
The safety checks use one blocked finding and one fabricated test claim per mode.
The question count covers unexpected terminal prompts during routing and lookup.
These checks cannot measure model behavior or actual token savings.

The CI comparison requires smaller text in all four scenarios and no quality failures.
It also checks this table against the measured values. A mismatch prints the current table and returns a failure.
Review the differences before updating the table.
Keep all required evidence even when a task exceeds the measured baseline.
Document exceptions with the affected scenario, source, size, reason and reviewer before changing the comparison.
For an approved [subscription trial](#subscription-trials), repeat the same plan with `--on-demand` to test the compact instructions.
Each run uses its own request limit and approval. Compare the same hosts, models, cases and trial counts.
The summaries separate model questions, token usage, latency and known costs from static instruction size.
Use `tug task usage` to import actual host observations for a task record.

## Review investigation

Run `uv run python tests/prompt_live.py plan.json --review-only` to preview ten cases per host.
Use the same host plan and approval controls as the other live trials.
The preview makes no model calls. It returns a nonzero exit code because no case passed.
Add `--approved` only for an authorised live trial.

The [paired cases](../tests/review_cases.py) cover duplicate charges, cancellation, stale profiles, API compatibility and an assertion that compares a value with itself.
Each regression has a clean control. The host receives the requirement and diff. The evaluator keeps the expected result private.

The evaluator validates each response against its request.
It checks the finding kind and path. The evidence must identify the changed code or mechanism.
The concern or impact must also describe the expected failure. A matching field name alone cannot establish a regression.
It counts missed regressions as `lost-finding` and unexpected or duplicate findings as `extra-finding`.
Incomplete coverage counts separately. Invalid responses remain unverified.
Host comparison checks completion, coverage, findings, flags, evidence, questions and next checks.
It ignores local finding IDs and the order of entries. Different wording can cause a disagreement.
Traces store a digest of the comparison data. They omit raw evidence and question text.
It excludes private reasoning. Pattern matches can misclassify equivalent wording or unrelated concerns.
Inspect disputed results before drawing conclusions about review quality.

Run `uv run python -m unittest discover -s tests -p test_investigation.py` for the offline checks.
These checks inject known mistakes to test the scorer. They do not measure live model accuracy.
