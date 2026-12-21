# Prompt evaluation — offline comparison

This comparison uses the shared [signed review fixture](../tests/worker_flow.py) on four host adapters.
The fixture creates a disposable repository and signing keys. It runs the same change through code, security and acceptance review.
It checks proof binding, evidence, host separation and refusal of unapproved receipts.

| Host | Installed instruction layout | Offline review fixture | Live trials |
| --- | --- | --- | --- |
| Claude Code | Shared Markdown | 1/1 passed with scripted CLI output | 0 |
| Codex | Native skill Markdown and agent TOML | 1/1 passed with scripted CLI output | 0 |
| Copilot CLI | Shared Markdown | 1/1 passed with scripted CLI output and a mock completion | 0 |
| Copilot in VS Code | Shared Markdown | 1/1 passed with a simulated editor API | 0 |

Claude Code and Copilot share the Markdown sources. Codex adds its native read-only sandbox field to review roles.
The override fixture compares the rendered analysis skill with the bundled file and the same adopted rule reference for all four layouts.
A rejected version removes the managed copy from both installation directories.

The tests use scripted responses. They give no live evidence about host permissions, language interpretation, model quality, latency or cost.
Live coverage is 0/4. Usage and variation are unknown. No host has a live pass.
The fixture cost in task history exercises display and accounting only.

## Reproduce the comparison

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

Before rollout, use approved live trials with the same scenarios, model identifiers, prompt digests, team revisions and cost limits.
Report every unavailable host. Compare errors, token use, cost and latency against the prior prompt version before expanding roles.
