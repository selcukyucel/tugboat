# Bootstrap an app

Tugboat 0.74.0 creates a private draft for one app.
Start with [Bootstrap an app](../README.md#bootstrap-an-app). Use a disposable project to try it first.

## Scope and permissions

Use a registered app with a current copy of the approved team profile. Tugboat checks the app remote and team host.
Run these commands in Terminal. The agent command hook blocks bootstrap. The person starting a scan confirms their authority.
Tugboat has no separate maintainer permission in the team contract. A role preference grants no permissions.

The plan reads committed tree metadata, the local team snapshot and prior local attempts.
It selects HEAD by default. Supply a local commit hash with `--commit` to select another revision.
A plan ID identifies the inputs. A run ID identifies one attempt with UTC start and update times.
A packet is a group of up to 16 source files in one module. Local AI uses one file per packet.

| Situation | Action |
|---|---|
| Check progress | Run `tug bootstrap status`. |
| Limit the first session | Run `tug bootstrap start PLAN --limit 1`. |
| Pause | Press Control+C. The unfinished packet may need another attempt. |
| Resume | Run `tug bootstrap resume RUN`. Use `--limit` to cap additional packets. |
| Inspect completed work | Run `tug bootstrap preview RUN`. Unfinished work remains visible as partial. |
| Stop | Run `tug bootstrap cancel RUN`. An active request may finish before cancellation takes effect. |
| Repeat the same plan | Run `tug bootstrap start PLAN --repeat`. Confirm a separate attempt. |
| Delete a local attempt | Run `tug bootstrap discard RUN`. This leaves the plan available. |

Replace PLAN and RUN with the IDs printed by Tugboat. After an interruption, resume uses validated checkpoints.
If the team revision, model or analyser changed, make a new plan. Cancel any unfinished attempt before starting the new one.
A repeated attempt preserves the previous draft. No shared lock, published history or accepted baseline exists in Phase 5.

## Reading the preview

The module map uses manifests and directory names. Import names are hints. It does not resolve the full build graph.
Files with no findings still count towards coverage. The preview gives a file path, Git object ID and line range for each finding.
Check a citation with `git show COMMIT:PATH`. Substitute the reported commit and file path.

Local checks recognise selected UI, testing, presentation and concurrency conventions.
They include UIKit and SwiftUI, XCTest and Swift Testing, Compose and Android views, presenter and view model names, and named asynchronous operations.
Trap examples include forced Swift error handling, synchronous calls to the main queue and silently ignored Python exceptions.
These checks use text patterns. They can miss multiline declarations, aliases, moved files and equivalent behaviour with different names.
A repeated pattern needs distinct source blobs. A suspected trap needs review and a test.

Bootstrap compares up to 20 first-parent snapshots by default. Use `--history 0` to skip history or select up to 100 commits.
It compares markers in current paths. It never follows renames, fetches more history or stores author names and commit messages.
The history budget is 16 MiB, 2,000 blobs and 4,000 events. A shallow or incomplete history limits the conclusion.
Two paths changing in the same direction suggest a migration. An observed reversal prevents that inference.
Reviewers must check whether the implementations meet the same requirement.

The preview uses accepted decisions and adopted rules from the fetched team revision.
It recognises explicit choices such as “Use async for new cart requests” or “Migrate from callbacks to async”.
Other wording can require human review. The preview preserves advisory and required labels.
Overlapping notes trigger a recheck. Matching titles suggest a possible duplicate.
Bootstrap cannot establish semantic equivalence or automatically retire an old note.

## Optional local AI

The default scan makes no model requests. The optional adapter uses the local Ollama service at `127.0.0.1:11434`.
It checks [installed models](https://docs.ollama.com/api/tags) and requests [structured generation](https://docs.ollama.com/api/generate).
It never downloads a model or configures the service.

Use this option only with a trusted local service approved for the selected source.
Tugboat cannot verify the service operator, retention, isolation or data region. Do not proceed if these are uncertain.

1. Check that the team adopted its AI use policy.
2. Check that your signing key maps to a registered team account.
3. Check the approved `permissions/ai-tools.json` register for the agent tool ID `ollama`.
4. Check that the model entry names an installed local GGUF model with an explicit tag, such as `example:1`.
5. Run `tug bootstrap plan --path Sources/Cart --model MODEL_ID` with the approved entry ID.
6. Verify the model name and digest before confirming the start command.

The plan checks the model list. It sends no source. The confirmed run sends numbered, screened source lines to the selected service.
The adapter skips ambiguous multiline literals and comments, removes simple string literals and limits each input packet to 12,000 bytes.
It does not give the model file access, command execution or tool calls.
It checks the digest before and after generation and rejects invalid fields, unsafe wording and unreviewed line ranges.
A failed packet requires an explicit resume. Local AI may be slow. No model has been benchmarked for this workflow.

## Privacy and limits

The scan skips links, submodules, generated dependencies, private paths, unsupported types and files larger than 192 KiB.
It also screens for likely secrets, contact information and chat text. Screening cannot catch all private information.
Review the scope before confirming. Avoid directories that contain private data.
A tree listing can contain up to 50,000 paths and 16 MiB of metadata. Use a narrower directory for larger projects.

Tugboat keeps owner-only files under `~/.tugboat/bootstrap/`, separated by team, app and account.
An unregistered user shares the local operating system account's draft space.
Drafts include file names, evidence locations, observations, risk hypotheses, review answers and model usage when available.
The scanner does not save raw prompts or whole source files. Review the draft as private project information.

## Phase 6 team review in development

The development build can review completed Phase 5 drafts with compatible analysis settings.
The released 0.74.0 command set ends at private preview and clarification.
Use the same app, team and local account that created the draft.
Replace `RUN` with the run ID from `tug bootstrap status`.

### Select notes locally

1. Run `tug bootstrap review RUN --list`.
2. Check each finding against the source commit and applicable team guidance.
3. Run `tug bootstrap review RUN`.
4. Select **Verify**, **Write a replacement summary**, **Reject**, **Defer** or **Stop** for each finding.
5. Enter the agreed note owner for each note you want to share.
6. Confirm the displayed note only if you checked it today.

Tugboat saves each choice locally. It records today's date as the verification date after confirmation.
Restart review to continue with deferred and unreviewed findings.
Use `tug bootstrap review RUN --finding ID` to reconsider one local choice.
Replace `ID` with the finding ID from the list. Repeat `--finding ID` to select more files.
Each note covers one file. Related approaches in that file stay together. Editing the summary preserves the citations.

For example, a cart module can use callbacks and async calls during a gradual migration.
An accepted decision can prefer async for new work. The same note can preserve callbacks during maintenance.
Check the agreed trigger before converting an existing caller.
When intent remains unclear, run `tug bootstrap clarify RUN`. An undecided answer leaves that finding blocked.
Local answers stay private. Use a separate team decision or rule proposal to establish a preference.
Conflicting guidance, uncertain decision scope and matching note titles require separate review.

### Submit and distribute

1. Run `tug bootstrap propose RUN` to preview all verified, unsent notes.
2. Check the team repository, owners, file paths, wording, evidence and dates.
3. Confirm the push only if the team can receive all displayed information.
4. Open the printed link if Tugboat could not open the pull request.
5. Ask a team reviewer to check the pull request against current decisions and code.
6. After approval and merge, run `tug sync`.
7. Run `tug notes PATH` with the app file path to find the merged note.

For a smaller proposal, use `tug bootstrap propose RUN --finding ID`. Repeat the option for up to 200 notes.
An explicit selection must contain only verified, unsent notes.
The proposal adds files under `knowledge/bootstrap/` on a new team branch.
It excludes raw packets, private answers, rejected findings and unrelated drafts.
Git records the normal commit identity. Check free text for private information.

Local verification only prepares a proposal. GitHub controls who can review and merge it.
Tugboat never merges the proposal. The existing sync process distributes only the team branch contents after merge.
New teammates receive the same notes during setup. No one needs to rerun the analysis.

### Check or recover a proposal

Run `tug bootstrap status` to see the saved link and compare each submitted note with the last fetched team branch.
The comparison reports matching, changed or absent content. It cannot establish the review outcome.
Check GitHub for edits, declined proposals or a closed pull request. A second submission skips findings already sent from this run.
Deleting the local draft also deletes the local link. It leaves the branch and pull request intact.

Tugboat checks the committed source, review choices, team revision and repository checks before submission.
It refuses to overwrite existing files. If the team revision changed, run `tug sync`.
Create a new plan if the reviewed inputs changed. Compare new findings with any open proposals before submitting.
Shared run history and coordination between machines belong to Phase 7.
