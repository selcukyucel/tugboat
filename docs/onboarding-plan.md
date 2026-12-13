# Tugboat onboarding for the whole team

**Phases 1–3 in Tugboat 0.73.0 · 13 December 2026**

A person should reach one useful result without knowing Tugboat commands, installing unrelated tools or waiting for a codebase scan.
Use the team’s existing project link in a browser. Keep `tug init` as the single starting command in Terminal.
Both routes should explain what the person can do now and give one next action.

## What version 0.72.0 provides

- The first `tug init` in an app checkout proposes a project profile. Later members reuse the approved profile.
- Init prepares local files and prints a reminder. It does not call [guided setup](../README.md#guided-hook-setup).
- `tug setup` asks before configuring hooks and opening a tool. The tool controls trust.
- `tug setup --check` reports observed activity. `tug doctor` checks the machine, project and integrations.
- `tug sync --team-repo ADDRESS` can fetch a team repository without an app checkout. Some commands, including `tug question`, still require an app checkout.

Phase 1 adds an optional handoff from interactive init to guided setup. Phase 2 adds activity selection, optional roles and a [browser guide](../src/tugboat/starter/onboarding/README.md).
Phase 3 adds [local readiness checks and recovery](../README.md#resume-onboarding) for the selected activity.

## First visit

Start with the work the person wants to do. A job title can suggest a starting point. People can change it or combine roles.

Offer the optional question “Which roles describe your work?” after the first choice.
Allow multiple selections, a team-specific name or Skip. Show the relevant activities first next time.
On a shared browser page, use role links so readers can switch views without creating an account in Tugboat.

> **Welcome to Sportio**
>
> What do you want to do first?
>
> 1. Review a story or clarify a requirement
> 2. Develop a change
> 3. Check a build or review test evidence
> 4. Review delivery risks and blockers
> 5. Explore the project
>
> You can change this choice later.

| Suggested role | First useful result | Ask for more access only when needed |
|---|---|---|
| Product | Open one story with its acceptance criteria and unresolved questions. | Connect the tracker to fetch current details. |
| Developer | Open the app with the team rules and verify the first tool check. | Offer the coding tool, build checks and signing as the work requires. |
| QA | Open a test plan for a named build. See passed, failed and untested checks. | Offer local test tools only for running tests. |
| Manager or delivery lead | See blocked work, who can help and the next review date. | Offer decision review when the team policy permits it. |
| Designer | Review the intended behaviour, open design questions and available screenshots. | Request access to the linked design only when needed. |
| Other or multiple roles | Choose any relevant activity or read the project overview. | Allow a different activity without repeating setup. |

If no story, build or report exists, explain what is missing. Offer the project overview instead of an empty screen.
Creating a project is a separate activity. A manager, developer or another authorised teammate can start it.

**Example for QA.** A tester opens a build report from the team's tracker. The login checks passed, but nobody tested password recovery.
The page identifies the build and links to the missing test. The tester can follow that link without installing Xcode.

### Three entry paths

1. **Join an existing team.** Open the team’s Start here link from the team README or an existing private tracker page.
   Show the project, the source date and links to approved material. A reader needs no terminal, app checkout, signing key or coding tool.
   Use separate links for each activity. A static page cannot verify identity, query private records or accept signed decisions.
2. **Set up a new project.** Detect whether the team repository and approved profile exist.
   Guide the organiser through the existing `tug team new` and first `tug init` steps when needed.
   Explain any pending profile review. Recheck the team repository before offering another proposal.
3. **Return or change tools.** Recheck the current account, project and selected activity.
   Reuse valid steps. Offer the first missing step, a different activity or another tool.
   An existing Sportio checkout with sync only should go directly to the optional hook upgrade.

When someone runs `tug init` outside an app checkout, offer the team guide or instructions to open the app folder.
Never initialise the current directory as an app by guessing. Leave scripted error behaviour unchanged.

A reader with tracker access alone sees only material the team has approved for that audience.
Use an existing access-controlled page or a reviewed report with a date and source link.
Never publish the team repository, source excerpts or raw task records to make onboarding easier.
If access is missing, show which resource needs access and whom to ask. Send no request automatically.

## First implementation · Connect init to setup

Phase 1 treats an interactive app checkout as the development path. The following example shows a sync-only Codex installation.

```text
Codex is configured for sync only. Full hooks add command checks and checkpoints.
Connect a coding tool now?
  1. Continue
  2. Later
```

1. Reuse the existing setup menu. Preselect a tool only when the person has already chosen it.
2. Show the settings file, executable and proposed changes. Explain any shared Claude Code and Copilot settings.
3. Ask before changing hooks or opening the tool. Leave the final trust decision in that tool.
4. Ask the user to start a fresh session and request `git status` from the agent.
5. Check for a new session start and a tool check from the same session, tool and checkout.
6. Show what worked and the next missing step. Offer `tug setup` to resume later.

When the person selects Later, preserve the completed repository setup. Leave existing hook choices intact.
Keep `--yes`, scripts and non-interactive runs free of new prompts and tool launches.
Skip the offer after a failed init. Explain how to repair the failed step.
Keep `tug setup`, `tug setup --check` and `tug doctor` usable independently.

### What “ready” means

Report readiness for the chosen activity. A missing iOS toolchain should never stop someone reading a question.

| Observed state | What the person sees |
|---|---|
| Project material available | “Ready to read. Last updated 10 December.” |
| Hook settings exist, no fresh session | “Configured. Start a new session in Sportio iOS.” |
| Fresh session started, no tool check | “Ask Codex to run git status.” |
| Tool check observed, sync failed | “Commands checked. Team rules may be out of date. Retry sync.” |
| Sync succeeded and matching tool check ran | “Team rules are current. Command checks ran.” |
| No linked task has reached compaction | “Checkpoint saving is untested.” |
| A review needs authority or signing | “You can read this question. Personal confirmation still needs verification.” |

Use the sync result separately from the session-start timestamp. A hook can start before sync fails.
Track the start of each setup attempt so older observations cannot satisfy a fresh check.
Never require a real checkpoint, a signed decision or publication to finish introductory setup.
Show unavailable features explicitly, including the contract 2 requirement for Codex checkpoints.

### Phase 1 verification

All 197 focused tests passed. A separate terminal trial used a clean installation and a disposable iOS checkout.
The trial deferred setup, retried init, selected Codex and ran the generated hooks through a simulated client.
Tugboat verified sync and a command check in the same session. Git showed no changes in the app checkout.
Live trust prompts and a real team trial remain untested.

### Phase 2 implementation

Plain interactive `tug init` asks for the activity before it examines an app for development.
Reading activities use local information and do not initialise the app.
For development, the optional role question follows repository setup. The tool menu remains separate.
A matching team signing account enables local preferences. Type `none` to clear them.
The guide uses GitHub Markdown. New teams receive it with `tug team new`.
An existing team can preview `tug team guide` and request a review with `tug team guide --propose`.
An organiser adds approved links to real work. The supplied guide contains examples only.

### Phase 2 verification

All 1,145 automated tests passed. A clean installation passed 15 focused tests.
All five reading activities worked outside Git without creating app files.
The local HTML preview passed navigation checks at widths of 390 and 1,160 pixels in Chrome.
A local Git remote tested the proposal and merge. No live team received a proposal.
A real team trial and live GitHub access checks remain open.

### Phase 3 implementation

`tug init --check` reports the next step without changing files. Interactive `tug init --resume` offers to continue.
The welcome menu also offers **Resume** when Tugboat finds saved progress or preferences.
The local progress file records the step and selected tool. Its name depends on the checkout, app remote, team and registered account.
Without an account match, only the technical setup step and tool persist for that checkout.

For developers, Tugboat checks the team copy, generated files, profile, selected tool and observed hook activity.
Successful sync and a command check must match the same recent session and local configuration.
Missing or stale observations require a new session. Checkpoint saving has its own status.
Recovery requests confirmation before a sync, a hook change or a launch. A pending proposal stays intact.

Readers can return through a browser bookmark. Terminal checks inspect the last fetched guide and report missing material or stale review dates.
These checks skip development setup and never open linked services.

### Phase 3 verification

All 1,159 automated tests passed, including 14 new readiness tests.
A clean installation resumed deferred setup in a disposable iOS checkout.
A simulated Codex client ran the generated hooks. The development check passed and the QA check linked to the guide.
Separate tests simulated all four tool integrations and checked all five reading activities.
The recovery tests covered a failed launch, a failed sync, missing files, interrupted role selection and a pending proposal.
The checks rejected stale and future sync dates. A change of account or checkout invalidated earlier session evidence.
Git showed no changes in the app checkout. Live trust prompts and the team trial remain untested.

## Preferences, identity and authority

| Information | Where it belongs | Effect |
|---|---|---|
| Chosen activities, roles and deferred steps | Local preferences under `~/.tugboat/`, scoped by team and account | Personalises guidance. A browser visitor can simply follow a link. |
| Selected tool and observations | Local to the checkout and tool | Guides verification on this machine. |
| Team project choices and approved guidance | Reviewed team repository | Shared by everyone with access. |
| Reading and writing resources | GitHub, tracker and coding tool permissions | Each service enforces its own permissions. |
| Decision authority | Team policy in `permissions/decision-authority.json` and existing signature checks | Determines who can act on each proposal. |

Suggest roles from the verified account when available. Handle unknown accounts and missing policy with a choice of activities.
Keep local preferences private and resettable. Recheck membership and policy before a protected action.
A person who selects Product and QA gains no signing rights. A role change cannot satisfy two required reviews.
Keep the existing personal confirmation process for signed decisions. An ordinary browser response cannot complete it.
An account change must not reuse another person's preferences or verification results.

## Delivery and acceptance

| Order | Deliverable | Acceptance test |
|---|---|---|
| 1 | Connect interactive init to setup. Use the app checkout as the initial development path. | In a disposable iOS checkout, continue, cancel, retry and upgrade sync-only hooks. Preserve unrelated hooks and user files. |
| 2 | Add the activity menu, optional roles and the browser guide. Include the guide in new team repositories. Offer existing teams a README proposal. | Product, QA and a manager each reach a relevant example without installing Tugboat. A new team can start without reports. |
| 3 | Add local resume and activity-specific checks. Reuse sync, setup and doctor results. | Switch accounts, roles, tools and projects. Disconnect the network. Show stale or missing evidence without claiming success. |
| 4 | Test with real people before expanding the flow. | A first organiser, a joining developer and three readers each complete their first activity without coaching. |

Test unknown roles, denied access, a pending project proposal, declined trust and failed sync.
Verify that a reader cannot grant authority, publish a record or trigger a code scan by choosing a role.
Use a disposable project for automated tests. Use Sportio iOS for a separate live trial with the participants’ consent.
Record time to first result, repeated prompts and points where people needed help. Keep trial notes free of private task content.

## Phase 5 · Shared codebase analysis

The [architecture proposal](../.north-starr/architecture-proposal.md) covers local analysis and preview.
Phase 6 covers review and distribution. Phase 7 covers shared history and repeat analysis.
The following requirements span all three phases. The commands in the proposal are design examples.

The [North Starr bootstrap skill](https://github.com/selcukyucel/north-starr/blob/main/skills/bootstrap/SKILL.md) provides the model for the analysis.
Reuse its module map, recurring patterns, documented hazards, narrow file scopes and evidence checks.
A **landmine** is a known trap in the code, with an example, a safe approach and a way to check the fix.

### One baseline for each app repository

The team owns a baseline for each app repository. A Sportio iOS scan does not cover Android.
Joining a team, syncing, opening a session and updating Tugboat never start the analysis.
Show the last accepted result and the latest attempt separately. A missing baseline never blocks onboarding.

1. Let a maintainer request an analysis of a specific commit. Show scope, estimated work and existing runs before starting.
2. Check for an active run or open proposal for the same repository and scope. Offer to resume or inspect it.
3. Analyse tracked source in a separate session under the team's AI use policy. Exclude secrets, private configuration and generated dependencies.
4. Save local progress by module. Resume only against the same source commit and analysis settings.
5. Compare findings with accepted notes and rules. Include evidence paths, scope, risks, safe alternatives and verification steps.
6. Present a local preview. Ask before sending any proposed changes to the team repository.
7. Submit approved draft material through the existing review process. Apply accepted changes through normal sync.

Keep contextual findings in path-specific `knowledge/` notes. Use an agreed owner and a real verification date.
Propose durable rules separately under `policies/`. Repeated code alone cannot establish a shared rule.
Preserve human edits. Flag conflicts, suspected obsolete guidance and gaps in coverage for review.
Run the team checks before publication. Never overwrite app instructions, install agents or adopt policies directly from a scan.

### Mixed approaches and gradual migration

Compare implementations of the same use case across modules. Record when each approach appeared separately from where the team wants it used.
Distinguish a migration from intentional coexistence, an experiment and an unresolved difference.
Check accepted decisions, adopted rules, scoped exceptions and evidence of actual replacements.
Keep guidance for new work, routine fixes and planned conversion separate. Never infer a rewrite mandate from frequency or recency.
If intent is unclear, show the evidence and ask the maintainer before drafting a preference.
See the [migration example and decision rules](../.north-starr/architecture-proposal.md#mixed-approaches-and-gradual-migration).

### History and repeat analysis

Propose an append-only team history with one unique run ID per attempt and timestamped events in UTC.
Use a separate versioned format under the [team repository contract](team-repo-contract.md#1-versions).
Define its compatibility and upgrade tests before adding files. The current profile rejects unknown fields.
Keep the onboarding releases compatible with existing team repositories.

| Example UTC event | Scope | Outcome |
|---|---|---|
| 2026-12-12T09:00:00Z | iOS, full, run A | Started at source commit A |
| 2026-12-12T10:15:00Z | iOS, full, run A | Team accepted the reviewed baseline |
| 2026-12-19T14:00:00Z | iOS, payments, run B | Requested a refresh at source commit B |
| 2026-12-19T14:18:00Z | iOS, payments, run B | Interrupted. Run A remains the full baseline. |

Each run records repository, source commit, scope, requester, tool and skill versions, timestamps, coverage and a review link.
Record completion, interruption, cancellation, failure and review outcomes separately. Keep unpublished attempts local until sharing is authorised.
Derive the last accepted baseline from merged review history. Use the actual merge evidence for acceptance.
A partial refresh updates only its scope. A failed or rejected run preserves all accepted guidance.
For unchanged inputs, skip duplicate work unless the maintainer explicitly requests another run. A deliberate repeat gets a new ID and timestamp.
Recheck the latest accepted baseline before merging concurrent proposals. Show the differences for review when it changed.

**Exit test.** Two teammates join after one accepted scan. Both receive the same guidance without rerunning it.
A later refresh adds a dated entry, preserves earlier entries and leaves unrelated guidance unchanged.
