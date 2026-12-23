# Bootstrap an app

For a developer guide, ask the coding agent to **bootstrap the project**.
The [chat skill](../README.md#ask-the-coding-agent-in-chat) uses the current agent to analyse code.
It uses a [report template](../src/tugboat/skills/tug-bootstrap/assets/report.md) adapted from [North Starr](https://github.com/selcukyucel/north-starr/blob/main/skills/bootstrap/SKILL.md).
Ask **How does bootstrap work?** for help without a scan.

## Choose where to start

| You have | Command | Guide |
| --- | --- | --- |
| One application | Ask the coding agent, or `tug bootstrap plan` | [Private discovery](#private-discovery-before-team-setup) |
| No code yet | `tug bootstrap interview` | [Start without code](#start-without-code) |
| Instructions that coding tools already read | `tug bootstrap import` | [Import existing guidance](#import-existing-guidance) |
| Several applications of one product | `tug bootstrap team FILE` | [Compare applications](team-bootstrap.md) |
| Standards across teams | `tug bootstrap organisation FILE` | [Organisation guidance](organisation-bootstrap.md) |

| You want to | Command | Guide |
| --- | --- | --- |
| Review many findings on one page | `tug bootstrap report` | [Assessment report](assessment-report.md) |
| Reassess after a change | `tug bootstrap refresh` | [Reassess a change](#reassess-a-change) |
| Find missing and stale guidance | `tug bootstrap gaps` | [Guidance gaps](guidance-gaps.md) |
| Share one resource between applications | `tug bootstrap promote FILE` | [Promotion](promotion.md) |

A suggestion, an approved draft, a merged change and an installed revision are different states.
None of these commands approves a source or merges a change.

## Start without code

Use this when there is nothing to scan yet. It works before a checkout exists and needs no account.

1. Run `tug bootstrap interview` in Terminal.
2. Choose one application, a shared product or an organisation.
3. Answer what you know. Type `unknown`, `skip`, `template`, `back` or `stop` at any question.
4. Read the proposed resources, unanswered decisions, owners and next steps.
5. Run `tug bootstrap interview handoff FOLDER` when the repository exists.
6. After the first commit, run `tug bootstrap interview check` in that application.

Stop at any point. The same command continues where you left off.
Use `--name` to keep several interviews. A team interview can reuse shared answers of an organisation.

~~~sh
tug bootstrap interview --name acme --scope organisation
tug bootstrap interview --name shop --scope product --from acme
~~~

Without a terminal, give each answer with `--answer QUESTION=VALUE`. The output names the next question.
Add `--decided QUESTION=REFERENCE` to say what approved an answer. Tugboat does not verify that reference.
Add `--deeper` for the optional questions.

| Label | Meaning |
| --- | --- |
| `provisional choice` | Your answer. Nobody approved it yet |
| `decided, not verified` | You named a reference for the decision |
| `suggested example` | A template value. It stays a suggestion until you answer yourself |
| `pending, no owner` | The proposal waits until someone is accountable |

`check` compares platforms and iOS or Android interface choices with committed files.
It finds web and backend code through common framework dependencies, so it can miss other frameworks.
It also asks you to confirm an architecture choice and a test command, because code cannot verify them.
Choose `keep`, `change` or `later` for each with `--resolve`. For a confirmation, change the choice with `--answer`.
Code alone never changes the plan.

An application interview run inside a checkout is linked to it. Elsewhere, use `handoff`.
A linked interview with open choices adds a reminder to `tug bootstrap plan`.

`tug bootstrap interview export` prints chosen answers with owners as findings for [classification](finding-routes.md).
Suggestions and proposals without an owner are left out.

Answers stay under `TUG_HOME/interviews/`. The interview writes no guidance or configuration and contacts nobody.
Run `tug bootstrap interview discard` to delete one.

## Private discovery before Team setup

The Terminal scanner supports Core alone and Core with Project, including checkouts without an origin remote.
A checkout without Tugboat setup can also use the installed Core scanner.
Commit eligible source files before planning. An empty repository cannot supply evidence.

1. Run `tug bootstrap plan --path Sources/Cart --preview` with your module path.
2. Check the commit, exclusions and private storage location.
3. Run the same command without `--preview` to save the plan.
4. Run the printed `tug bootstrap start PLAN` command in Terminal.
5. Confirm your authority to inspect the snapshot.
6. Run the printed `tug bootstrap preview RUN` command to inspect citations.

Preview changes no files. The default scan needs no model, network, tracker, signer or Team account.
Plans, packet checkpoints and drafts remain in private storage outside the checkout under `TUG_HOME/bootstrap/`.
The plan reports that location before collection. Raw source text does not enter stored evidence.
Tracked ignored paths, restricted paths, links, generated files and sensitive content remain excluded.
Content screening follows metadata screening when the scan starts.

Use `--limit 1` with `start` to pause after one packet.
Run `tug bootstrap resume RUN` to continue unchanged inputs.
Run `tug bootstrap status` to find the run ID after interruption.
Run `tug bootstrap cancel RUN` to stop further packets.
Run `tug bootstrap discard RUN` to delete an attempt after confirmation.
The scanner writes each checkpoint atomically. A failed write cannot install partial packet evidence.

Private plans bind the checkout, selected revision, scope, configuration, exclusions and analyser.
A changed input requires a new plan. `HEAD` plans also become stale after a new commit.
An explicit commit hash remains pinned when other commits appear.
Completed private drafts remain evidence for inspection. They do not establish policy or accepted shared history.
Inspect the cited lines before a separate layer-authoring task.

Connecting a Team never uploads private evidence or converts it into shared history.
Private runs cannot create claims, review Team notes, publish proposals or use remote history.
Optional model analysis requires a separate registered Team workflow and explicit model approval.
Existing Team installations retain their scanner, claims, review and publication checks.
Shared layered installations use approved chat discovery and can compare locked inputs with `tug bootstrap refresh`.
Missing, damaged or expired shared inputs block Terminal comparisons.

## Find the owner of each finding

Run `tug bootstrap classify RUN` after a completed private or Team run.
It recommends a resource type, owning layer and reviewer without changing any layer.
See [route findings to an owner](finding-routes.md).

## Host boundaries

The Terminal scanner remains under maintainer control across all four coding hosts.
Codex loads chat skills from `.agents/skills/`. Claude Code and both Copilot hosts use `.claude/skills/`.
Their instructions direct chat requests to `tug-bootstrap`, independently of private scanner records.
The shared command guard refuses scanner commands from agent tools when its hooks run.
Codex command checks require trusted full hooks. Claude Code requires enabled hooks.
Copilot CLI and Copilot in VS Code require trusted hooks; Claude Code permission rules do not govern them.
Team policy, tool approval and local hook trust remain separate checks.
Use the approved chat workflow when Terminal scanning is unavailable.
Unsafe chat destinations keep guide output in chat, under the existing skill rules.

## Check chat access

Before discovery, the skill runs `tug guide-access --surface HOST`.
Host IDs are `claude-code`, `codex`, `copilot-cli` and `copilot-vscode`.
The command returns `tug.guide-access/1` JSON without reading application source or writing task records.
The check requires an adopted AI use policy for each shared source.
It returns those policies as `source-policy` requirements. Read them and resolve conflicts before discovery.
When a register restricts models, supply the current model ID with `--model MODEL_ID`.
When a register restricts MCP servers, supply each active server with `--mcp SERVER_ID`.
Use `--no-mcp` when discovery uses local tools only.
The check intersects all registers. An unknown or excluded ID cannot pass.
IDs describe the current session. They cannot prove runtime identity, account ownership, retention or policy compliance.
The host must verify those conditions before source access.
An `unknown` or `denied` result gives the affected source, reason and repair step.

Layered checks verify frozen inputs, trust expiry and installed file hashes.
Existing Team checks require a successful sync and matching generated files.
An incomplete or failed sync blocks discovery, including when older generated files remain valid.
Only a completed installation or successful sync clears that local failure record.
Shared sources require explicit Codex approval. Local rules need no shared register.
Local hook trust cannot grant team permission. Unavailable runtime controls remain unverified.
Help questions do not run this check or start discovery.

## Offline acceptance checks

Run `PYTHONPATH=src:tests uv run python -m unittest test_guideaccess test_layersync test_aitools` from the Tugboat repository.
These checks generate all eight optional-layer combinations and an existing Team installation.
They exercise the four host IDs and the installed `.agents/skills/` and `.claude/skills/` procedures.
They cover failed sync recovery, expired trust, changed approvals, conflicting registers and missing policy.
They also check model and MCP restrictions, private guide output, and unchanged policy and task files.

Run `uv run python tests/prompt_eval.py --workers` for the wider offline prompt evaluation.
The Bootstrap cases replay approved guide output, inspect the installed help guard, and reject previous files after failed sync.
These fixtures do not start installed coding hosts or measure live model behavior.
Runtime identity, host trust and policy prose still require checks in the current host.

## Request a private guide

1. Type **Bootstrap the Checkout module** to limit discovery to Checkout and its direct dependencies.
2. Review the reported commit, scope and module count.
3. Open the local HTML link to check source references and gaps.

The agent traces a success and a failure through the implementation and tests.
A missing module makes both guides partial. A narrower follow-up can reuse the inventory at the same commit and team revision.
The agent checks earlier references and preserves human edits in existing files.

The agent sends a [single draft](../src/tugboat/skills/tug-bootstrap/rendering.md) to `tug guide`.
Tugboat writes Markdown and HTML under `.tugboat/capture/bootstrap/<commit>/`.
It checks that Git ignores both paths. It refuses links, tracked files and existing drafts.
For uncommitted analysis or unsafe destinations, the agent keeps the findings in chat.
You can also request chat output only.

## Request team proposals separately

Discovery ends without any publication, note drafts or rule suggestions.
Ask **Review the verified guide findings for possible team notes and rules** to start a separate review.
The agent lists up to ten notes and three rules. Select only the items you want to share.
Notes use `tug-capture-notes`. Rules use `tug-suggest-rule`. Each procedure requires its own approval.
The agent omits security weaknesses, unchecked claims and conflicts with existing rules.
It gives each item a type, an owning layer, an owner to ask, a short reason and any doubt.

## Enable bootstrap in Codex

Sync copies the team's instructions and skills. A successful sync does not grant permission to use Codex.
Hook trust lets Codex run local commands. The team controls which tools can analyse source.

### Check the app checkout

1. Run `tug sync` in the app checkout.
2. Run `tug setup codex --check`.
3. Read the **Codex bootstrap** result.

The check reads the last synced register. Both sync-only and full Codex hooks report the result at session start.
If sync failed, correct the sync problem before relying on the local copy.

| Result | Meaning |
|---|---|
| Codex is not approved | The team lists other tools and excludes Codex. A maintainer can propose the change below. |
| Approved agent tool | The register includes the exact agent tool ID `codex`. The AI use policy and model restrictions still apply. |
| No agent tool restrictions | The team has no register or the `agent_tools` list is empty. This gives no explicit approval. |
| Cannot check approval | The register is invalid. A maintainer must correct the team file through review. |

### Request approval during onboarding

For a new team, `tug team new` asks which tools the team approves.
Include the number for Codex only if the team approves it. Review the register before the first push.

For an existing team, select **Codex** during `tug init` or run `tug setup codex` in Terminal.
If the team excludes Codex, setup offers three choices.

| Type | Result |
|---|---|
| `request` | Preview the team repository, revision and proposed permission. |
| `yes` | Configure local hooks and open Codex. Team permissions stay unchanged. |
| `no` or Enter | Cancel setup. |

After `request`, confirm the proposed change to push a branch and request review.
This requires write access to the team repository. The request leaves your current hooks unchanged.
If the team revision changed, run `tug sync` before trying again.
After a maintainer merges the request, run `tug sync` in your app checkout.

### Manual maintainer procedure

The starter list includes Claude Code and Copilot. The following change approves Codex as an agent tool across the team.
It applies beyond bootstrap. Check that this matches the team's AI use policy.

1. Create a branch in the **team repository**.
2. Open `permissions/ai-tools.json`.
3. Append this object to the existing `agent_tools` array. Keep the other entries and groups.

   ```json
   {"id": "codex", "name": "Codex"}
   ```

4. Check that the team permits the intended model and source access.
5. Run `tug team check .` from the team repository root.
6. Submit the change for review in a team repository pull request.
7. Merge the approved change.

The first entry in an empty group restricts that group to the listed tools.
The `agents/` directory contains specialist agent definitions. Changes there cannot grant Codex access.
The app's `.tugboat/team/` folder is a read-only copy.

### Generate the guide after merge

1. Run `tug sync` in the app checkout.
2. Open a new Codex chat in that checkout.
3. Type **Bootstrap the project**.

If Codex cannot discover the skill, type **Read .agents/skills/tug-bootstrap/SKILL.md and bootstrap the project**.
Tugboat installs this skill in the app checkout. No global Codex skill or contract upgrade is required for the guide.
The Terminal scanner has a separate workflow.

## Terminal scanner

Tugboat creates a private draft for one app. Version 0.75.0 adds team review for selected findings.
Start with [Bootstrap an app](../README.md#bootstrap-an-app). Use a disposable project to try it first.

## Scope and permissions

Use a registered app with a current copy of the approved team profile. Tugboat checks the app remote and team host.
Run these commands in Terminal. The agent command hook blocks `tug bootstrap` commands. The person starting a scan confirms their authority.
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

## Phase 6 team review

Tugboat 0.75.0 can review completed 0.74.0 drafts with compatible analysis settings.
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

If the app requires [note evidence](team-repo-contract.md#optional-knowledgeevidencejson), the proposal includes the reviewed source commit and cited file.
A reassessment writes the newly reviewed text as the active note. Git preserves the previous text.
Conflicting guidance, uncertain decision scope and matching note titles require separate review.

### Submit and distribute

1. Run `tug bootstrap propose RUN` to preview all verified, unsent notes.
2. Check the team repository, owners, file paths, wording, evidence and dates.
3. Confirm the push only if the team can receive all displayed information.
4. Open the printed link if Tugboat could not open the pull request.
5. Ask a team reviewer to check the pull request against current decisions and code.
6. After approval and merge, run `tug sync`.
7. Run `tug notes PATH` with the app file path to find the merged note.

For a smaller proposal, use `tug bootstrap propose RUN --finding ID`. Repeat the option to select more notes.
The limit is 200 files. A proposal that includes a history record has space for 199 notes.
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
It protects existing files from automatic replacement. If the team revision changed, run `tug sync`.
Create a new plan if the reviewed inputs changed. Compare new findings with any open proposals before submitting.

## Phase 7 shared history

Use Tugboat 0.76.0 or later to record shared history and reassess changed modules.
The team can keep its existing repository and approved profile.
A **baseline** records the last accepted scan for an app and an exact scope.
A full scan and a scan of `Sources/Cart` have separate baselines.

### First acceptance

1. Complete a scan and review its findings.
2. Run `tug bootstrap propose RUN`.
3. Check the history record and every note before confirming the push.
4. Ask the reviewer to compare the team revision, previous run, exclusions and proposed notes with current guidance.
5. After merge, run `tug sync`.
6. Run `tug bootstrap history` to see the accepting commit.

To submit a completed scan without notes, run `tug bootstrap propose RUN --baseline-only`.
This can record a scan with no findings. Merging the record accepts its coverage.
Only the selected notes become team guidance. No rule or migration decision follows from accepting coverage.
The first proposal includes the record. Additional note proposals from the same local run omit it.
Older drafts without completion events can still propose notes. Tugboat never invents a completion date.

The preview shows exactly what leaves the machine. History includes the app, scope, source commit, run ID and registered requester when available.
It includes coverage, tool versions, input hashes, event times and selected note IDs.
It excludes source text, model answers, local account IDs, private clarifications and rejected findings.
Pauses and retries stay private until you submit the completed run. A cancelled attempt stays private.

### Reassess a change

1. Run `tug bootstrap refresh` with the scope and analysis settings of the accepted scan.
2. Check the affected findings, consumers and reasons.
3. Run the same command with `--save` to save the plan.
4. Run `tug bootstrap start PLAN --limit 1` to check up to one packet.
5. Run `tug bootstrap resume RUN` to continue.
6. Run `tug bootstrap preview RUN` to check the new evidence.

For a Team checkout with shared scan history, run `tug sync` to get the latest accepted Team baseline.
For a private or layered checkout, run `tug bootstrap accept RUN` after you review the completed scan.
This records a comparison for the exact scope on this machine.
A layered checkout uses its verified lock to find inherited requirements and the resources that declare them.
If a source revision changes, review and update the lock before you refresh.
Layered Terminal refresh uses local Git reads and deterministic checks. It uses no model.
An unchanged assessment skips the scan. To request a fresh scan of the same scope, run `tug bootstrap start PLAN --repeat`.
A failed, cancelled or rejected attempt leaves the previous baseline available.
Run `tug bootstrap history` to find the accepted run.
Run `tug bootstrap preview RUN` to recover its private comparison.

Changes to committed files, scoped lockfiles or applicable guidance can trigger checks in affected modules.
Refresh reports exact file moves and moves that Git can recognise after edits.
A change to permissions or analysis settings can require a full scan.
A saved plan reports the maximum number of model calls when a model is selected.
The preview reports recorded token usage when the model provides it.

#### Supply private dependency records

Run `tug bootstrap refresh --inputs FILE` to compare findings that depend on other inputs.
Add `--save` to save the plan.
Use the same file for later revisions.
Tugboat uses the last accepted file path when it is available on this machine.

Use the following JSON structure.
Give each input and finding a stable ID.
Use repository-relative path patterns to link findings to source modules.
Identify each resource that consumes a finding by layer and resource name.

```json
{
  "schema": "tug.bootstrap-inputs/1",
  "inputs": {
    "pricing-contract": {
      "kind": "contract",
      "state": "current",
      "location": "contracts/pricing-api.json",
      "owner": "Checkout",
      "review_by": "2027-04-01"
    },
    "approval-policy": {
      "kind": "requirement",
      "state": "current",
      "revision": "policy-7",
      "scope": "Organisation"
    }
  },
  "findings": {
    "checkout-prices": {
      "inputs": ["pricing-contract", "approval-policy"],
      "paths": ["Sources/Checkout/**"],
      "consumers": ["team/pricing", "project/ios/checkout", "organisation/approval-policy"]
    }
  }
}
```

Use `code`, `contract`, `document`, `interview`, `decision`, `requirement`, `policy`, `lock` or `prompt` for the input kind.
Use `missing`, `inaccessible`, `revoked` or `contradictory` when you cannot verify an input.
Use `location` for a tracked path in this checkout. Tugboat records its Git object ID at the selected commit.
For inputs outside this checkout, supply an authorised `revision` and update it when the source changes.
Use `verified` to record the verification date.
Keep an accepted dependency in the file when it becomes unavailable. Set its state to show what changed.
Refresh blocks acceptance when an earlier finding loses a dependency.
A finding can reference a locked requirement such as `organisation/requirement/approval` by its ID in the `inputs` list.
Tugboat obtains that requirement from the active lock.
Run `tug bootstrap status --reminders` to check the accepted file for changes or review dates.
Tugboat checks for reminders on request.

Private input records stay outside shared history.
A Team history entry records that dependency tracking was used.
On a different machine, supply the dependency file and make a fresh plan if the previous private comparison is unavailable.
Use independent evidence for signed proposals that depend on private inputs.

The preview separates checked files from unchanged files carried forward.
The same account can reuse earlier local approach markers from unchanged files.
Other machines cannot see private markers. Missing evidence never proves that an older implementation has disappeared.
Tugboat retains guidance for removed files until the team reviews it separately.

To reassess a previous bootstrap note, run `tug bootstrap review RUN --finding ID`.
Check the previous text and the proposed dated section together. Confirm only if the complete note remains accurate.
This preserves the owner, scope and earlier text. A changed title, changed scope or conflicting advice needs separate review.

### Concurrent work

Planning reads local Git data. After confirmation, start and resume check the team remote for reservations and proposal branches.
An existing proposal stops a normal duplicate scan. Check the proposal before using `--repeat`.
If the remote is unavailable, an unreserved scan reports unknown activity and can continue privately.

For a shared reservation, run `tug bootstrap start PLAN --claim`. Use `tug bootstrap resume RUN --claim` after a pause.
This option needs team write access. It creates a temporary branch with your Git identity and a hash of the app and scope.
It shares no findings. It protects only that exact scope during the command.
Tugboat releases its own reservation on exit. A forced shutdown can leave the branch behind.
Check with the team before removing an abandoned reservation. Private scans already in progress can remain invisible.

Concurrent proposals for an app use the same next history filename.
If another proposal merges first, refresh the team copy and make a new plan.
Review the new differences. Never resolve a history conflict by replacing an accepted record.

## Review new policy proposals

### Import existing guidance

1. Open Terminal at the application root.
2. Run `tug bootstrap import --path AGENTS.md --path .github --path docs` with your approved paths.
3. Check the sources, scopes, duplicates, possible conflicts, and suggested destinations.

The preview reads eligible local files and uses the installed layers for comparison. It uses no network or model.
Select parent and nested instructions together to compare them. Use `--json` for source digests and evidence references.
The importer checks common path filters and direct references. Complex filters and guidance written in other forms can need manual review.
Skill assets count as evidence when you select them. Tugboat does not follow links or run scripts during import.
The preview reports skipped sources. A source can be ignored, generated by Tugboat, linked, private, sensitive, unavailable, or unsupported.

Use `--export /path/to/wiki.md --revision REVISION` for a local copy you have permission to use.
Replace `REVISION` with the source revision label. Use `--access restricted` to record that the copy must be skipped.
Wiki access uses the export workflow. The preview cannot verify the original wiki permissions or fetch current revisions.

Add `--save` to retain private fingerprints for the next comparison.
The comparison shows exact line ranges for the first 200 lines. It shows changed sections for later lines.
The saved plan contains metadata and digests. The application's original guidance and active layers stay in place.
When you decline a suggestion, you can leave the preview or reject a saved proposal through `tug proposal review`.

To prepare one item for review, write the proposed body in a separate text file.

```sh
tug bootstrap import --path docs --select ITEM --content-file revised.txt --owner OWNER
```

Replace `ITEM` with the preview ID. Replace `OWNER` with the accountable reviewer.
Supply `--destination PATH` when the suggested destination needs a new rule or decision ID.
The command saves an unverified [private proposal](proposals.md). Existing proposal edits stay in place.
Signed Team review still requires the committed evidence and owner authority described in that procedure.

For supported Project mappings, add `--findings-out /path/to/findings.json` to prepare a finding.
The handoff requires current committed evidence. It supports knowledge notes, standalone skills, and agents with explicit read-only tools.
Run the printed `tug layer project` command. Review its proposed files and host rendering before confirming the lock.
Use a path outside the checkout for the finding. Keep native guidance in place until you complete a separate review of any duplicate.

Codex CLI loads deeper `AGENTS.md` files later and prefers `AGENTS.override.md` in the same folder.
Claude Code loads applicable `CLAUDE.md` and Claude rules. Both Copilot hosts combine applicable instructions.
The import preview covers selected repository paths. User-level instructions and host settings can affect what each host loads.
The Project approval flow checks its shared approval registers, renders skills and agents, and reports hook trust requirements separately.

### Export a scan finding

A Bootstrap observation does not establish intended policy. Export an unblocked finding with explicit proposed text:

```sh
tug bootstrap export RUN --finding FINDING --content-file draft.txt --owner OWNER --resource-kind instruction --destination instructions/example.md
```

The export remains unverified and pending. Use the [shared proposal review procedure](proposals.md) to review it.
Local approval, publication, and application pinning remain separate records.
