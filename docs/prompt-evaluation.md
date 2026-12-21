# Prompt evaluation

This comparison uses the shared [signed review fixture](../tests/worker_flow.py) on four host adapters.
The fixture creates a disposable repository and signing keys. It runs the same change through code, security and acceptance review.
It checks proof binding, evidence, host separation and refusal of unapproved receipts.

| Host | Installed instruction layout | Offline review fixture | Live trials |
| --- | --- | --- | --- |
| Claude Code | Shared Markdown | 1/1 passed with scripted CLI output | 0 |
| Codex | Native skill Markdown and agent TOML | 1/1 passed with scripted CLI output | 0 |
| Copilot CLI | Shared Markdown | 1/1 passed with scripted CLI output and a simulated editor | 0 |
| Copilot in VS Code | Shared Markdown | 1/1 passed with a simulated editor API | 0 |

Claude Code and Copilot share the Markdown sources. Codex adds its native read-only sandbox field to review roles.
The override fixture compares the rendered analysis skill with the bundled file and the same adopted rule reference for all four layouts.
A rejected version removes the managed copy from both installation directories.

The tests use scripted responses. They give no live evidence about host permissions, language interpretation, model quality, latency or cost.
Live coverage is 0/4. Usage and variation are unknown. No host has a live pass.
The fixture cost in task history exercises display and accounting only.

## Offline baseline at `5fc6d55`

The [saved report](prompt-baseline.json) contains one trial per case.
All 42 routing cases, 30 workflow cases and four scripted worker cases passed.
The three evidence checks passed. Both mock posting cases stayed within the allowed write count.
The six comparable worker pairs agreed on the outcome.
These small denominators do not establish reliability or a cost threshold.

Run `uv run python tests/prompt_eval.py --workers --previous docs/prompt-baseline.json` to compare the current checkout.
Keep the baseline unchanged during prompt edits. Review any change to the fixture and baseline together.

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
| Worker disagreement | Pairs with different test outcomes among comparable scripted hosts in the same trial. |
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

The saved baseline uses the source from `5fc6d552f85bc0a9e5cf09adfc8c16479daf76be`.
The generated instructions for the synthetic repository decreased from 3,019 to 2,912 words.
The shorter feedback and recovery sections retain the stop rule, hook names and removal markers.
The candidate also updates the `tug-feedback` description to contract version 2.
Both runs passed 76/76 identical cases. The comparison found no outcome changes.
The 107-word reduction measures generated text. Actual host token savings remain unknown.

To reproduce the baseline with the current test harness, run these commands from the repository root.

```sh
uv sync
work=$(mktemp -d)
cp -R tests "$work/"
git archive 5fc6d552f85bc0a9e5cf09adfc8c16479daf76be src tests/offline_cli.py tests/worker_flow.py \
  tests/test_offline_workers.py tests/test_vscodereview.py | tar -xf - -C "$work"
PYTHONPATH="$work/src" .venv/bin/python "$work/tests/prompt_eval.py" --workers > "$work/previous.json"
.venv/bin/python tests/prompt_eval.py --workers --previous "$work/previous.json" > "$work/current.json"
```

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

Reports omit raw answers and provider errors. A decision digest identifies different structured answers across hosts and trials.
Compare the same plan and fixture digest on both revisions. Match traces by host, case, prompt and trial.
Review changed outcomes and unknown usage before setting thresholds.
