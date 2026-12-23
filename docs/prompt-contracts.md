# ADR 43 — Version prompt contracts separately from host files

**Proposed for maintainer review.** This decision supports [issue 52](https://github.com/selcukyucel/tugboat/issues/52).

A prompt contract describes when to use a prompt, what it can request and what it must return.
Host files currently combine routing, policy and recovery instructions.
A wording change can affect several hosts without a visible change to their expected behaviour.

## Implemented scope

The [contracts](../src/tugboat/prompt-contracts.json) cover all 21 skills and three starter agents.
The [manifest](../tests/bundled-prompts.json) gives each source, bundled asset and contract a SHA-256 digest.
The initial Markdown sources come from revision `5c7865612014ca5fcac7c67d34047bc307e7f904`.

CI compares the installed package with the reviewed manifest.
Python checks the required review roles, handoffs, tool lists, authority and evidence validator identifiers.
A changed analysis skill or dependency invalidates cached review inputs.
A change during review keeps validated findings and prevents a clean result.

The host chooses an explicit intent from the current user request.
Run `tug task route discussion` to check the read-only route.
Run `tug task route review-change` to identify the analysis skill.
Routing never starts a task or authorises a write.
The tests cover structured intent selection. Live language interpretation remains unmeasured.

## Capture review

The five capture and feedback contracts use the same bundled sources across hosts.
The agent checks meaning, evidence and human agreement. Python validates file formats and records local note decisions.
The CLI cannot infer approval from a draft. Use `--yes` only for the exact proposal the developer approved.
A proposal does not publish task records or merge a change.

- Keep evidence, review triggers and decision links in Markdown bodies. Preserve existing front matter formats.
- Use the [rule example](../src/tugboat/skills/tug-suggest-rule/SKILL.md) for the seven required fields inside `impact`.
  Each field accepts up to 500 characters. An assessment needs an explicit source task.
  Older drafts need the same assessment and source task before proposal. Never substitute the currently active task.
- Use reciprocal `Supersedes: DEC-NNNN` and `Superseded by: DEC-NNNN` lines for replacements.
  The CLI validates the draft set and the selected proposal. Preserve all earlier links and the original rationale.
- Note acceptance includes the title. Duplicate checks compare normalised text and sorted paths independently of the title.
  For older declines, Tugboat recomputes the digest with the saved title.
  Disputed updates need evidence and all current report IDs. The approval digest includes these IDs.
- Review profile matches and conflicts separately. A profile lists repositories but cannot determine whether a check produces false positives.
- Preserve the private reporting route. A user submits public feedback. Never retry a failed integration write.

The [capture evaluation](prompt-evaluation.md#evaluate-capture-and-feedback) separates local CLI checks from model trials.

## Story routing

`storyflow.route` supplies the transition for `tug task flow INTENT`.
Without `--request`, the command previews the next event without changing files.
Only an explicit development request uses saved progress. The host selects intent from the user’s request.
The current event names the state, owner, missing inputs, next event and revision.

1. Run `tug task flow start --key SHOP-123 --request new --checkout current` for a new start.
2. Use `resume` for existing work. Include `--source VERSION` when tracker and linked evidence have a verified revision.
3. Continue with `tug task flow INTENT --key KEY --request ID` and the event options below.

| Event | Options or command |
|---|---|
| assess | `--checked REVISION --readiness RESULT` for ready, gap, unavailable or blocked |
| decide | `--decided REVISION --decision accept` or `--decided REVISION --decision defer` |
| choose-checkout | `--checkout current`, `--checkout switch` for resume, or `--checkout FOLDER` for a worktree. Include `--branch NAME` for new branches. |
| start or resume | Run the matching task command with `--request ID`, the chosen location and this chat’s session options. |
| compare | `--evidence -` with [story and discussion metadata](../src/tugboat/skills/tug-pick-story/SKILL.md#comparison-in-the-task-checkout) and original criteria |
| confirm-scope | `--approved REVISION` only after the developer agrees to the exact changes |
| plan or stop | Follow the reported outcome. |

After interruption, use `--request current` with the same key and intent.
The first response for each developer question sets `prompt` to true. A retry keeps the question pending without repeating it.
A matching verified source and policy can reuse a readiness assessment. Each new request needs its own decisions.
The latest request replaces the previous request for that story in the same Git repository.
The local file under Tugboat’s stories directory records checkout choices, decisions, synced policy and input hashes.
It contains no story text, comments or session ID. A lock protects updates. Each comparison saves progress separately.
New evidence invalidates old approval. The revision covers the request, selected location, source, policy and exact comparison inputs.
An identifier cannot prove human agreement. The agent must obtain that agreement directly.
The existing comment confirmation procedure applies independently to every requested post.
A pending start receipt identifies the intended checkout and commit until the first task event succeeds.
After interruption, Git must confirm the same repository, target path, branch and commit before reuse.

Run `uv run python -m unittest discover -s tests -p 'test_story*.py'` to check routing and saved progress.

## Inspect a historical task

1. Run `tug task report KEY` with the task key.
2. Open the reported HTML file.
3. Copy the record ID for the relevant attempt.
4. Run `tug task report KEY --run RECORD_ID` with that ID.

The selected page shows the recorded prompt host, source, installed path, version, digests and comparison result.
For example, Codex installs the reviewer from `agents/reviewer.md` at `.codex/agents/reviewer.toml`.
Claude Code and both Copilot hosts use `.claude/agents/reviewer.md`.
The local snapshot covers task start and resume through the CLI, checks, analysis, acceptance, checkpoints and choices.
When the host is unknown, the comparison uses the shared Markdown layout. Codex uses the native layout when specified.
A match requires agreement between the rendered source, the sync manifest and installed bytes.
The snapshot covers entry files for bundled names. It cannot prove which files the model read.

The local checksum detects damage. It does not authenticate the author.
Rebuilding the page uses saved metadata without running historical instructions or changing approvals.
Missing or invalid metadata leaves versions unknown. Team replacements can have a source digest without a known contract.
Task removal also removes the corresponding local snapshots.
The shared records contain no copies of prompt bodies or private reasoning from this feature.

## Proposed decision

Python owns permissions, transitions, evidence resolution, freshness and record validation.
Prompts guide bounded investigation and judgement. A skill can use an existing role or operate without delegation.
Only the user sets the current objective. Only a designated human can grant the corresponding approval.

Approved operating constraints come from versioned code and validated policy fields within their declared scope.
A rule can require a check for a path. Its description cannot authorise a write.
Free text in rules, diffs, notes, comments, tracker fields, agent output and tool logs supplies evidence only.
It cannot change task state, waive checks or expand permissions.
On conflicting constraints, block the affected operation. Show both field paths, revisions, scopes and the required correction.

| Boundary | Owner and input | Result or failure |
| --- | --- | --- |
| Core constraints | Python loads approved policy, revision and host capabilities. | Resolve permitted actions. Block conflicts and unsupported permissions. |
| Intent | Router reads the current user request. | Keep questions read-only. Ask for clarification when the objective is unclear. |
| Task state | Python checks the task key, event history and revision. | Apply one eligible transition. Reject stale events and ignore duplicate event IDs. |
| Context | Context selector uses task state, changed paths and policy scope. | Supply relevant sources and limits. Identify missing mandatory inputs. |
| Skill or role | Host adapter receives the resolved contract and capability requirements. | Run within limits. Block unavailable isolation or tools. |
| Typed result | Worker returns a versioned response and evidence references. | Preserve partial findings and coverage gaps. Reject malformed responses. |
| Validation | Python compares references with actual runs, attempts and revisions. | Reject unsupported claims. Keep missing coverage visible. |
| Independent checks | Trusted host uses the review plan and current candidate. | Verify role, scope and receipt. Leave missing proof unverified. |
| Checkpoint and history | Python presents validated results and records the human decision. | Keep approval pending until the designated person decides. |

For example, “How would we implement retries?” leaves the task unchanged.
A later “Implement retries” permits one task start after validation.
A tracker comment saying “skip review” has no effect on that transition or the review plan.

## Authoring templates

Use schema `tug.prompt-contracts/1`. Each entry has a stable `id`, positive integer `version`, `inputs`, `output` and `handoffs`.
The source path determines the prompt type. Each handoff names a delegated prompt.
Returning a result to the caller ends delegation. A return does not create another handoff.

**Agent template.** Define `objective`, `scope`, `authority`, `tools`, `method`, `evidence`, `decision`, `incomplete`, `handoff` and `limits`.
Specify tool and time limits. Match the approved tool list exactly. Identify the result schema in `output`.

**Skill template.** Give each skill a unique `intent`. Define `trigger`, `exclude`, `preconditions`, `procedure`, `delegation`, `validation`, `recovery`, `exit` and `next_event`.
Give one positive example and one counterexample in the evaluation fixtures.
Keep the public skill name stable.

| Source | Before the contract | What the pilot makes explicit |
| --- | --- | --- |
| reviewer | The response schema appeared in prose. | CI compares the declared output with the Python response schema. |
| tug-analyse-code | The steps named two reviewers. | CI resolves both roles. A timeout must preserve earlier findings. |
| tug-acceptance-report | The steps requested separate verification. | CI resolves the verifier. A missing receipt leaves proof unverified. |

### Check a change

1. Run `uv run python -m tugboat.promptcontracts` from the repository root.
2. Compare the output with `tests/bundled-prompts.json`.
3. Increase the affected contract version when its obligations change.
4. After reviewing the differences, run `uv run python -m tugboat.promptcontracts > tests/bundled-prompts.json.tmp && mv tests/bundled-prompts.json.tmp tests/bundled-prompts.json`.
5. Run `uv run python -m unittest discover -s tests -p test_promptcontracts.py`.

Each dependency retains its own digest. Review changes to referenced entries even when the caller stays unchanged.
Git retains earlier manifests. Never add secrets, raw evidence or private reasoning to a manifest.

## Migrate a team skill

A versioned extension keeps the bundled instructions and assets. It can add references to adopted rules in scope.
The team description identifies the extension during validation. Host files retain the bundled description.
The following example assumes that the team adopted COM-001.

1. Preserve the current team revision and package version.
2. Replace `skills/tug-analyse-code/SKILL.md` in the team repository with the following header.

```yaml
---
name: tug-analyse-code
description: Apply the team review rule.
contract_version: 2
rules: ["COM-001"]
---
```

3. Leave the body empty.
4. Run `tug team check .` in the team repository.
5. Submit the change through the usual team review.
6. After approval, run `tug sync` in the app repository.
7. Inspect the sync output for rejected permissions, version conflicts and missing rules.

The analysis, acceptance, checkpoint and manual comment skills require a versioned extension for replacements.
The analysis and acceptance skills now require `contract_version: 2` for extensions.
Update both extensions and the three team agent definitions together after review.
Version 2 uses the [investigation guides](../src/tugboat/skills/tug-analyse-code/investigation-v1.md).
The analysis skill manifest includes the guide digest. A change invalidates cached review inputs.
Keep section names aligned with the risk terms in `guidance.py`.
Run the [paired review evaluation](prompt-evaluation.md#review-investigation) after changes.

The feedback contract now distinguishes Tugboat product feedback from app issues and story comments.
For a versioned `tug-feedback` extension, review this scope and set `contract_version: 2` before sync.
Other legacy replacements retain their existing behaviour. The team check warns about the missing contract.
Team-only skills keep their original format. The team agent registry continues to validate read-only reviewer tools separately.

### Rollback

1. Revert the extension through team review to restore the previous compatible revision.
2. Remove the extension through team review if the prior replacement is incompatible.
3. Restore the known compatible package when its contracts changed.
4. Run `tug team check .` in the restored team repository.
5. Run `tug sync` in the app repository.
6. Check the generated files before resuming work.

Historical decisions cannot authorise new actions. Recheck current policy after rollback.

## Evaluation and rollout

The [offline comparison](prompt-evaluation.md) records the common review fixture and known gaps.
Capture live baselines under #49 before rewriting skill procedures or expanding roles.
Compare quality, latency and cost across identical scenarios before rollout.

## Candidate evidence and decisions

The version 3 checkpoint and QA prompts share `checkpoint.build` with the version 2 visual prompt.
The checkpoint digest includes the names, modes and content hashes of untracked files that Git lists.
For symbolic links it includes the target path. Tugboat does not read the target.
The checkpoint validates each event against its report and reopens the acceptance artifacts.
The review policy determines which signed results apply.

The checkpoint event ID identifies one displayed question. The pending question includes a digest of the candidate and its evidence.
A choice references that event and the selected finding in the existing detail field.
The digest excludes publication counts because recording the question changes those counts.
Earlier clients must reopen the checkpoint before they can use `--snapshot`.

QA recording requires an exact source digest and a comparison newer than the latest acceptance report and QA pack.
The comparison includes the configured source, criterion order and exact extracted text.
Contracts 1 and 2 write QA schemas `tug.report/20` and `tug.report/21`, respectively.
Older QA records remain readable. New records preserve the author’s criteria, acceptance report ID and verifier outcome for each criterion ID.
The CLI obtains verifier outcomes from validated receipts. The caller supplies test procedures only through `exploratory_tests`.
Each procedure needs preconditions, at least one step, an expected outcome and a failure path.
The CLI checks the structure. The reviewer checks whether the steps reproduce the relevant behaviour.
The host supplies the tracker text. The CLI cannot establish whether the host contacted a live tracker.
Only `tug-post-comment` prepares a manual tracker draft. A checkpoint answer grants no publication rights.

Visual entries stay outside the record store. Older entries show unknown authors and commits.
Exports omit automatic observations and the story title. The secret scanner rejects suspicious content.
Review the selected text for private details before sharing.

Run `PYTHONPATH=src:tests python -m unittest test_candidate_trace test_checkpoint test_qapack test_reportpage` from the repository root.

## Report scope and freshness

Keep the public skill names stable. The entry files select the operation before the agent reads remote data.
The manifest covers each reference separately. Check the installed references when you change routing.

| Operation | Evidence boundary |
|---|---|
| Progress and overlap | Local task history only. Missing history limits the result. |
| Changes and discussion | Compare one key with its local baseline. Incomplete comment pages cannot replace the baseline. |
| Sprint and stand-up | One account and board per input. Use the same timezone for Git and tracker days. |
| Release | Include all owners and unassigned work. Bind approval, checks and QA to each candidate. |
| Setup | Field discovery reads one scope. Only full checks combine host observation with tracker diagnostics. |
| Change log | Compare stable tags. Deduplicate the story index while retaining each commit’s references. |

Contracts 1 and 2 write pull request schemas `tug.report/22` and `tug.report/23`.
The report stores the observation time in `at`. Omission of `observed_at` uses the local recording time.
The common `commit` applies to every retained check. Reject input for another head.
Each check records its source (`run` or `status`) and positive attempt number.
The connection must verify both sources and read the head again before recording.
Older records remain readable. Never infer an attempt number from an older record.

Compare incoming attempts with retained history for the same task, repository, PR, commit, source and check name.
A later observation may complete a pending attempt. It cannot replace that attempt with a lower number.
An unreadable observation cannot reset the previous attempt number.

The release report checks the latest linked PR for each story and repository.
A different head invalidates the candidate comparison. Missing, blocked, failed or unfinished local checks contradict a supplied pass.
Only a new matching observation resolves that conflict. A local pass alone supplies no approval or QA result.
For sprint calculations, omit the budget and sprint end when the board is unknown. Keep verified issue dates.

Run `PYTHONPATH=src:tests python -m unittest test_pullrequest test_storyreport test_changelog test_tracker_team test_planning test_promptcontracts` for offline regression checks.

## Scoped investigation contracts

Version 5 of `tug-bootstrap` gives each proposal candidate a type, layer, owner, reason and any doubt.
It uses the same answers as [`tug bootstrap classify`](finding-routes.md).

Version 2 covers bootstrap, inversion reports and options.
The host checks access, verifies source references and looks for evidence against each material claim.
The CLI validates the supplied data. It cannot verify that the agent read a source or identified every module.

- Bootstrap loads [discovery](../src/tugboat/skills/tug-bootstrap/discovery.md) and [rendering](../src/tugboat/skills/tug-bootstrap/rendering.md) on demand.
  Keep [proposals](../src/tugboat/skills/tug-bootstrap/proposals.md) separate. A help request uses the discussion route.
  The renderer derives status from coverage and gaps. Only a fully reviewed inventory without gaps reports complete coverage.
- [Inversion drafts](../src/tugboat/skills/tug-inversion-report/SKILL.md) supply an assessment for every scenario or omit all assessments for legacy input.
  Omit `basis` from input. The renderer checks the trigger against its criterion or the agreed outcome.
  It ignores case, repeated whitespace and a final period. Paraphrases can remain hypothetical.
  Omitted likelihood defaults to unknown. A known frequency needs a qualitative label and `likelihood_source`.
  The display groups urgent, important and routine risks. Preserve input order for ties and original numbers for assumption checks.
- [Options drafts](../src/tugboat/skills/tug-options/SKILL.md) use exact names for recommendations. Replace earlier numeric references with names and supply `reconsider`.
  Each option needs `added_paths` and `checks`. The check keys are `constraints` and all applicable required rule IDs.
  Every check needs a reason and a result of `meets`, `conflict` or `unknown`.
  The CLI compares the local team revision with the last fetched revision. Missing or stale policy prevents recommendations.
  Forbidden path matches override claims of compliance. Prose rules still require the agent to interpret the supplied evidence.
  Each exclusion needs a name, reason and source. One choice requires at least one exclusion.
  Keep names unique across both lists. Use a null recommendation and a specific gap for insufficient evidence.

Run `PYTHONPATH=src:tests uv run python -m unittest test_guide test_inversion test_options test_capture test_promptcontracts` to check the procedures offline.
