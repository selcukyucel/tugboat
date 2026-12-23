# Explain a configuration decision

Use `tug explain` in an application checkout. The command reads the lock and verified local source caches.
It does not fetch sources, update the lock, install files or grant permission.

## Check a payment change

The payment fixture uses `acme/shop-ios` on iOS. Organisation requires security review.
Team adds domain review and a default test command. Project selects `swift test` instead of `make test`.

1. Run `tug explain --platform ios --repo acme/shop-ios --path Payments/Card.swift`.
2. Run `tug explain requirement:security-review` to identify the source of the requirement.
3. Run `tug explain requirement:domain-review` to check the Team requirement.
4. Run `tug explain command:test --json` to see the winning command and its sources.

The repository and platform must match the selected configuration. Repeat `--path` for each planned change.
Tugboat includes accepted decisions for matching paths and decisions that apply to the whole repository.
The payment path also triggers the Core payments check. This explanation does not run tests or reviewers.

The locked section describes the validated lock. The current section uses the latest independently approved cache revisions.
It shows mandatory requirements, agent tool limits, host exclusions and checks that need separate verification.
A cache can differ from the upstream repository. An unknown result gives no permission to proceed.

## Reopen a run

1. Run `tug task start PAY-1 --local --path Payments/Card.swift`.
2. Run `tug task release PAY-1 --local --reason done --next review`.
3. Run `tug task report PAY-1 --local`.
4. Copy the identifier at the end of the start row.
5. Replace `RUN_ID` in the following commands with that identifier.

```sh
tug explain --local --task PAY-1 --run RUN_ID --json
tug task report PAY-1 --local --run RUN_ID
```

Open the HTML file at the path on the last line. Compare the recorded lock and snapshot identifiers with the JSON.
Each event has its own identifier. Supply the planned paths again when you resume a task.
Omit `--local` for an existing Team record. Use the record ID from its report.

Tugboat stores local configuration evidence under its home directory. A checksum detects damage. It does not authenticate the evidence.
The report uses recorded decisions even when the lock becomes stale. Regenerate the page to refresh current restrictions.
Tugboat saves validated repository-relative paths locally to check current rules against the original scope.
The CLI and HTML show the matches without listing those paths.
If the saved scope is missing or unsafe, the report marks it unknown.
Use `tug explain --path Payments/Card.swift` to check a path separately.

A Team handover uses the releasing developer’s latest recorded start or resume for that task and repository.
Missing evidence stays unknown. Local reports redact sensitive notes, including notes from earlier installations.
Reports omit knowledge entries, decision bodies and private command arguments.
They show simple test commands and named targets such as `make test-payments`.
A fingerprint identifies undisclosed content.
A new lock cannot restore missing history.

## Troubleshoot

| Symptom | Action |
| --- | --- |
| Rejected override | Check the inherited and rejected sources. Remove the conflicting definition or restore the inherited value. |
| Lock drift | Run `tug lock frozen`. Review the proposed changes with `tug lock preview` before updating. |
| Current restrictions are unknown | Check the approved revisions, expiry and cache location in the [source setup guide](layered-setup.md). |
| Interrupted installation | Run `tug init --resume` for setup. Run `tug sync --offline` for an interrupted offline sync. |
| Excluded host | Check the organisation and Team tool registers before using that host. Local trust cannot change tool approval. |
| Approved host with missing checks | Run `tug doctor`. Check hook trust and the [host instructions](team-repo-contract.md#layered-host-installation). |

Codex CLI needs trusted full hooks for command checks. Claude Code can disable hooks through `disableAllHooks`.
GitHub Copilot CLI and GitHub Copilot in VS Code need independent trust checks. Claude Code Edit rules do not apply to them.

## Reproduce the rollout offline

Run `uv run python tests/configuration_release.py` from the Tugboat repository.
The demonstration uses temporary Git repositories and synthetic data.
Five tests cover the four release scenarios in [issue 68](https://github.com/selcukyucel/tugboat/issues/68).
The local Host parity runner includes these tests in its `files` group.

| Scenario | What the tests verify |
| --- | --- |
| Adopt shared sources | A local task keeps its original evidence when the developer adds Team, then Organisation. The developer can pause and resume the task. |
| Share a reviewer | Two applications use the same Organisation reviewer with different test commands and private Team guidance. A separate payment example rejects a weaker Project rule. |
| Restore a committed lock | An earlier checkout restores its original test command. A new mandatory audit blocks frozen validation, sync and task start. The CLI still shows recorded and current policy separately. |
| Migrate and roll back | The [migration procedure](layered-setup.md#migrate-an-existing-team-installation) preserves signed records. Rollback restores the previous host files and keeps local task history. |

For the payment example, Organisation requires security review.
Project tries to disable that requirement.
`tug explain requirement:security-review --json` identifies both sources and the correction.
Remove the conflicting Project definition before you repeat setup.
Failed setup and sync leave the previous lock and generated rules intact.

For additional checks, run the following commands from the Tugboat repository.

1. Run `cd tests`.
2. Run `uv run python -m unittest test_configexplain` for all eight layer combinations and the payment examples.
3. Run `uv run python -m unittest test_configlock.LockTests.test_drift_and_incompatible_versions test_layersync.LayerSync.test_process_exit_during_update_restores_previous_install_before_validation` to verify recovery.

The [host evaluation](prompt-evaluation.md) uses scripted workers. It cannot establish live host support.
