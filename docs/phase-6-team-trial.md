# Phase 6 team trial

**12 December 2026 · Local trial complete · Live trial open**

The development build adds [recovery guidance](../README.md#recover-interrupted-work) to Tugboat 0.69.0.
The published 0.69.0 release contains Phase 5. It cannot run the recovery command.
The live trial remains a prerequisite for planning more features.

## Scope

The trial used temporary Git repositories, separate app checkouts and local team repositories.
Two test accounts used independent software signing keys. Automated tests supplied synthetic confirmation responses.
A third checkout read the published records. No participant signed a real decision.
The tests used sample issues, application files and check results. No live tracker or production application received changes.

## Verification results

All 1,113 tests passed when run by module. The count matched full test discovery.
After final adjustments, all 12 focused tests passed against a clean installation of the development package.
These 12 tests are part of the 1,113 tests. No automated check remained failed or skipped.

The trial initially reused a test key path as a home directory. Separate paths fixed that setup error.
The Jira fixture also needed an explicit test account before key registration.

## Passed locally

| Scenario | Observed result |
|---|---|
| Routine task and Jira question before a claim | The routine task needed no additional decision. The Jira preview showed the open question without starting work. |
| All nine disruptions | Each preview gave at least two options. Each option identified preserved work, consequences and checks to repeat. |
| Work preservation | All nine cases ran with staged, unstaged and untracked work. Each ran again with a damaged record. File contents and paths stayed identical in all 18 runs. |
| Wrong story, wrong branch and earlier review | The preview identified conflicting references, the recorded branch and both commits. It left the checkout intact. |
| Changed requirements and dependencies | The preview identified affected criteria and earlier evidence. A changed dependency invalidated only the assumption that depended on it. |
| Misunderstanding and duplicate work | The preview showed decision terms, both owners, branches and conflicting test results. The team retained both claims. |
| Missing evidence and reopened work | A missing checks report appeared before dependent reviews. The preview restored the handover reason and next action. |
| Incident | The preview compared containment, rollback and repair. Only a supplied matching commit triggered the bug learning suggestion. |
| Offline answers | Two checkouts answered before either published. Both reported a conflict after publication and sync. |
| Explicit resolution | A signed resolution addressed both response IDs. A fresh checkout showed both original answers, the agreed terms and an open tax question. |
| Missing response and removed signer | Each change independently prevented the disputed approval from taking effect. Restoring the missing response restored approval before signer removal. |
| Conditional approval | The condition stayed pending until the designated reviewer verified a matching published check. Removing that report invalidated approval. |
| Temporary exception | The failed QA check remained visible beside the accepted risk. The exception did not transfer to the next commit. |
| Three session formats | Tugboat recognised simulated Claude Code, Copilot CLI and Copilot in VS Code session starts. Each preserved local edits and showed the outstanding question. |

The preservation check compared file hashes across the app, its Git metadata, Tugboat's local storage and the temporary team remote.
The test did not compare file access times. The preview cannot establish intent or prove that code satisfies the agreed terms.

## Reproduce the isolated trial

1. Open the Phase 6 source checkout.
2. Run the following command.

   ```sh
   PYTHONPATH=tests uv run --frozen python -m unittest -v \
     test_recovery test_team_trial \
     test_assumptions.AssumptionTests.test_dependency_change_and_partial_read \
     test_risks.RiskTests.test_failure_remains_in_all_reports_and_does_not_follow_commit
   ```

3. Check that all 12 tests pass.

The wider regression suite also covers handover between clones, review deadlines, offline publication and session recovery.

## Blocked and untested

Only one signed-in GitHub account was available. The trial needs two independent people and a disposable team repository.
The automated trial cannot establish personal consent, real repository permissions or usability in a live agent conversation.
Live Jira and GitHub changes, production incident response and deployments were outside the isolated trial.

## Live trial procedure

Use the same Phase 6 build for both people. Keep each person's software signing key on their own machine.
Use a disposable app and team repository with a test issue and an approved [decision policy](../README.md#example-team-policy).
Choose one authorised reviewer for a design question. Keep the second question open to test handover.
Replace `KEY` and `ID` below with the test issue key and the first question ID.

1. Open two questions with the [story question commands](../README.md#keep-story-questions-open).
2. Run `tug records publish` on the first machine.
3. Run `tug sync` on both machines.
4. Disconnect both machines from the network.
5. Have each person run `tug question respond KEY ID --answer "ANSWER"` with a different explicit answer.
6. Reconnect both machines.
7. Run `tug records publish` on each machine.
8. Run `tug sync` on each machine.
9. Check for both answers and a conflict with `tug question show KEY ID`.
10. Ask the authorised person to [resolve the disagreement](../README.md#resolve-a-disagreement) using both response IDs.
11. Have that person publish the resolution with `tug records publish`.
12. Run `tug sync` in a third checkout.
13. Run `tug task recover KEY` in that checkout.
14. Verify both original answers, the agreed terms and the outstanding question.
15. Repeat the recovery preview in Claude Code, Copilot CLI and Copilot in VS Code.
16. Repeat the missing evidence and removed signer exercises in disposable copies.
17. Record each participant's findings and any unexpected changes before closing the trial.

Only the reviewer can enter the personal confirmation phrase. Stop if any disputed approval remains active after evidence loss.
