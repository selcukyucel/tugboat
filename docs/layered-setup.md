# Start locally and add shared sources

Use an application Git checkout with Tugboat installed. Core comes with Tugboat.
The guided source menus are available from v0.94.0. For v0.93.0, use the [explicit commands](#choose-a-mode).
With the guided menus, run `tug init` in a terminal to inspect the checkout before setup.
Tugboat checks local files and Git records without fetching sources or installing files.
Outside an application checkout, you can still choose a reading activity.
The browser guide works without an installation.

## Try the guided menus

The tagged v0.93.0 release starts Team setup after **Develop a change**.
For the guided menus, [install Tugboat v0.94.0](../README.md#set-up) and run `tug init` in your application checkout.
To try the development build in an isolated environment, start in a local clone of Tugboat on `main`.

1. Run `uv sync` while online.
2. Run `source .venv/bin/activate`.
3. Open your application checkout in the same terminal.
4. Run `tug init`.

The first menu selects an activity. The next question for developers selects a setup.
Activities and professional roles personalise guidance. They grant no permissions.
Generated tool files, caches, settings and local task history stay on this machine.
Publishing signed records, shared approvals and handover between machines require Team services, permissions and a trusted signer.
Check tool approval and local hook trust separately.

## Start in a fresh checkout

1. Run `tug init`.
2. Select **Develop a change**.
3. Answer **How will you use Tugboat?**

| Your answer | What happens next |
| --- | --- |
| I work independently. | Tugboat suggests Core. You can add Project guidance. |
| We share one application repository. | Tugboat suggests Core and Project for guidance in Git. |
| We share guidance across several repositories. | Tugboat suggests Core and Team. |
| We manage standards across multiple teams. | Tugboat suggests Core and Organisation. |
| I am joining a project that already uses Tugboat. | Tugboat checks the checkout again. If it finds no configuration, you can connect a Team repository or leave setup. |
| I just want to explore. | Tugboat shows an example and explains how to find the browser guide. |
| Advanced setup — choose the sources myself. | Start with Core and [customise the sources](#customise-the-sources). |

## Review a recommendation

Tugboat shows who maintains each source and which files belong in Git.
Core and Project need no additional repository. Organisation alone needs one.
If you select Team without Organisation, the recommendation shows **1 or 2** extra repositories.
Tugboat reads the Team manifest during the preview to check for a parent Organisation.
A parent Organisation requires separate approval. The preview counts both repositories, even when Team declares its parent.
Selecting both sources explicitly also requires two repositories.

| Menu choice | Result |
| --- | --- |
| Start locally | Preview Core in this checkout. |
| Keep project guidance in this repository | Add a Project identifier and platform to the Core setup. Preview the changes. |
| Show the preview command only | See the local command without installing files. |
| Continue to preview instructions | See the command for shared sources. Run it separately to preview the changes. |
| Customise sources and preview setup | Start with the recommended sources and review the actual installation before applying it. |
| Change the recommendation | Add or remove one source. The repository count and preview instructions follow your selection. |
| Learn about layers | See the four sources in order and how mandatory rules apply. |
| Back | Return to the previous question. |
| Cancel | Leave setup without installing anything. |
| Start locally without shared sources | Review Core and any selected Project guidance in a fresh checkout. |

Reviewing a recommendation never writes files, contacts GitHub or grants permissions.
Existing configuration, approval or enrollment records block the fresh local route.
Ask your administrator for [independent approval](team-repo-contract.md#application-configuration-lock) before connecting shared sources.
See [shared source manifests](team-repo-contract.md#configuration-sources-and-piper-compatibility) to prepare a new repository.
A preview with an approved account checks GitHub access and can download approved revisions into a local cache.
A failed check blocks offline cache reuse until an online check succeeds.
A trusted local clone supports an offline preview.

You can select a reading activity directly from the first menu, even outside Git.
Professional roles are optional. They only personalise guidance.
An existing installation, a supplied `--team-repo` address or a scripted command skips the working environment question.

## Customise the sources

1. Select **Advanced setup** or **Customise sources** from a recommendation.
2. Type `1` for Project, `2` for Team or `3` for Organisation to add or remove that source.
3. Review the updated repository count, files, capabilities and approval requirements.
4. Type `4` to preview the selection.
5. Enter the requested details for each selected source.
6. Review the approved revisions, resolved guidance, tool restrictions and file changes.
7. Select **Install** to apply the preview and run the installation check.

Core stays selected. For organisation standards without a Team, select only Organisation in Advanced setup.
A Team can require a parent Organisation. Both repositories then need approval, even if you select only Team.
Shared setup uses the application and platform from the approved scope.
A local Project lets you choose a platform.

Type `5` in Advanced setup for instructions about connecting or preparing a shared repository.
Team guidance supplies shared content. An existing Team installation uses a separate connection for Team services.
Setup does not create or push a repository. To create the files of a new source, see [Create a new source](#create-a-new-source).

An account check can refresh a local cache before installation. Cancellation leaves application files unchanged.
Type `:back` or `:cancel` at a text prompt. At a menu, select **Back** or **Cancel**.
Back keeps valid answers for this visit. Press Enter to reuse a displayed answer.
Each new preview checks the selected sources again. Press Enter at the final question to cancel.

If the Git remote or Project guidance changes during confirmation, run `tug init` again for a new preview.
After a failed write, run `tug init --resume` in a terminal.
If the proposed file changes differ, Tugboat displays them again and asks for confirmation.
Declining keeps the recovery record and leaves the files unchanged.

If a mandatory requirement conflicts, correct the conflicting definition before you retry.
If a source lacks approval, ask the administrator to verify the address, revision and access.
A preconfigured approval file permits shared setup only. It does not grant local hook trust.

## Finish offline setup

1. Select **Start locally** for Core or **Keep project guidance in this repository** for Core and Project.
2. For Project, enter a lowercase identifier such as `shop`.
3. For Project, select **General**, **iOS** or **Android**.
4. Review each file in the preview.
5. Type `y` to install the files.
6. Read the result of `tug init --check`.
7. Select **Skip tool setup** or select a tool for instructions.
8. Type `y` to start the example task and generate its local report.

Press Enter at the installation question to cancel. Press Enter at the task question to skip the example.
Tugboat offers the first unused key, starting with `LOCAL-1`. It preserves existing task history.
Use the key shown in the prompt. For example, run `tug task start LOCAL-1` to start the example later.
Run `tug task report LOCAL-1` to read its history.
The records and HTML report stay on this machine.

Review `.tugboat/tugboat.lock` for Git. For Project, also review `.tugboat/config.yaml` and any guidance under `.tugboat/project/`.
If Git ignores these inputs, Tugboat warns you before installation. Review the ignore rules before you commit.
Tugboat creates no sample guidance. Keep generated host files, settings and installation records local.
The check verifies files. Check tool approval and [local hook trust](team-repo-contract.md#layered-host-installation) separately.

## Open an existing checkout

For a checkout with `.tugboat/tugboat.lock` on the guided version, run `tug init` in the application folder.
It inspects local files and approvals without installing anything. On v0.93.0, start with `tug init --check`.
For a fresh clone, ask the administrator to verify the application, platform and each locked revision, including any required parent.

Resuming installs local tool files and hooks from the reviewed lock.
If approval changed during an interruption, use [guided recovery](#change-guidance-in-an-existing-checkout) to review the new proposal.

**Before you sync**, review the locked sources.
Sync checks GitHub access for account approvals and can download approved revisions into a local cache.
It installs local tool files and hooks and updates local Git exclusions.
Check tool approval and local hook trust separately.

| Result | Next action |
| --- | --- |
| Missing or partial approval | Ask the administrator for [independent approval](team-repo-contract.md#application-configuration-lock) in the Git common directory. Then run `tug init` again on the guided version. |
| Missing administrator-provided cache | Ask the administrator to restore the trusted cache. Then repeat the inspection. |
| Missing GitHub account cache or previous access failure | Verify account access. To proceed with network access, run `tug sync`. |
| Local files missing or setup interrupted | Run `tug init --resume`. |
| Local files match the installation record | Run `tug init --check` to verify the configuration and current policy. |
| Existing Team installation | Select **Check this Team installation** or **Resume** if available. |
| Missing tracked files or conflicting records | Restore the reviewed configuration before setup. |

After sync or resume, run `tug init --check` to verify the installed files.

If the checkout becomes enrolled during an interrupted solo installation, Tugboat stops the retry.
Restore the shared manifest and lock before continuing.

Linked worktrees share source approvals. Each worktree has its own installation and recovery records.
A match with the local installation record does not establish tool approval or hook trust.

## Change guidance in an existing checkout

Run `tug setup layers --check` to inspect the current setup offline.
The check compares local files, source approvals and pinned revisions. It cannot verify live hook execution.
A pin identifies the exact Git commit that supplies guidance.

1. Run `tug setup layers` or `tug init --layers` in the application checkout.
2. Select a change from the menu.
3. For Project guidance, enter the application’s project identifier.
4. Review the proposed guidance, commits, tool approvals, protected paths and file changes.
5. Type `y` to install the changes.
6. Read the result of the automatic `tug init --check`.

Press Enter at the menu to keep your current setup. Press Enter at the confirmation prompt to cancel.
Use `tug setup` without `layers` to configure a coding tool.

| Goal | Preparation |
| --- | --- |
| Add Project guidance | Keep the same identifier when you later add shared sources. |
| Share product knowledge | Ask the administrator to approve the Team source and any required parent Organisation. |
| Apply organisation standards | Ask for Organisation approval. You can add Team later. |
| Change a shared source or refresh its revision | Obtain the new address and commit in the independent approval file. |
| Detach a source | Ask the administrator to remove that source from the approval file. A required Team parent must remain available. |

The menu reads approved addresses from [tugboat-trust.json](team-repo-contract.md#application-configuration-lock) in the Git common directory.
An approval change can make the previous lock fail verification until you review the corresponding change.
If both sources have new approvals, selecting either source previews both additions together.
The menu omits changes to an Organisation that the pinned Team requires.
For account-based approvals, preview can contact GitHub to verify access and cache the approved commit.

Resolve missing or changed application inputs before changing sources.
Restore the reviewed files or use `tug lock preview` to review intentional Project edits separately.

After an interruption, run `tug setup layers` again.
Select **Resume the previously confirmed change** to continue.
If the approved revision changed, review the new preview before confirming again.
Press Enter at the confirmation prompt to leave the proposal pending.
If the approved repository changed, select **Discard the unfinished proposal and choose sources again**.
After confirmation, Tugboat restores partial writes and removes the unfinished proposal.
Run `tug setup layers` to select the new source.

An existing Team installation has a separate [migration and rollback procedure](#migrate-an-existing-team-installation).
Select **Preview migration to locked guidance sources** to review it. Rollback requires an approved release of all sources.
Local history stays on this machine. Use `tug task report --local` to read it.
Changing guidance preserves signed records and personal tool trust. Publishing requires Team services, permission and a trusted signer.

## Choose a mode

| Mode | Minimum setup | Available capabilities |
| --- | --- | --- |
| Core | `tug init --solo --yes` | Offline host files, task history and HTML reports |
| Core and Project | `tug init --solo --project shop --yes` | Tracked commands, local guidance and specialisations |
| Organisation | Approved Organisation source and `--organisation URL` | Shared standards, tool policies and reviewers |
| Team | Approved Team source and `--layered --team-repo URL` | Product knowledge, decisions and workflows |
| Both shared sources | Approval for both sources | Both sets of restrictions and guidance, with an optional Project |
| Existing Team installation | Existing Team profile and signing setup | Shared task ownership, signed publishing and cross-machine handover |

Attaching a Team source does not enrol a signer or publish records.
Shared approvals, publishing and cross-machine handover require the existing Team services and their permissions.
Layered installations currently lack signed review runs and automatic task checkpoints.

## Work offline

1. Open the application checkout.
2. Run the following commands.

```sh
tug init --solo --preview
tug init --solo --yes
tug init --check
tug doctor
tug task start LOCAL-1
tug task release LOCAL-1 --reason pause --next review
tug task resume LOCAL-1
tug task report LOCAL-1
tug records history LOCAL-1
```

No Git remote, Team clone, tracker or signing key is necessary.
Tugboat stores unsigned events in the worktree's Git directory.
Each event records the task key, branch, time and configuration digest.
The local report lists unsigned events and prints the HTML path for a selected task.
See [configuration evidence and troubleshooting](configuration-evidence.md) to reopen a run.
Use `tug task report --local` to read local history after migration.
Use `--local` with task start, release or resume to keep work local on an existing Team installation.
Local events never enter the Team publication queue. Removing a worktree can remove its local history.

## Plan your guidance

Use a plan when you have no written standards yet, or want to review what you have.
Run `tug init` and choose **Create engineering guidance** or **Review existing guidance**. `tug author` asks the same questions.
In chat, ask your coding tool to create or review guidance.
All three routes share one plan for each folder.

The plan asks for a goal and suggests its sources with a reason for each. You can add or remove any source.

| Goal | Suggested sources |
| --- | --- |
| `application` | Project |
| `product` | Team |
| `organisation` | Organisation |
| `environment` | Organisation, Team and Project |

Choose to create, connect, inspect or migrate. To create, choose code, documents, interview answers, starter files or several.
Code needs an application checkout with a commit.
Use [Bootstrap import](bootstrap.md#import-existing-guidance) to review selected documents from an application checkout.
Review interview answers before you reuse them as guidance.

```console
$ tug author plan --goal application --preview
Plan — create new guidance: one application.
Folder — /work/shop-ios
  Project — Commands and conventions of one application live with its code.
Reading — Tugboat starter files. Their examples stay inactive.
Network and model — this plan uses neither. A coding tool sends what it reads to its model.
Stored on this machine — ~/.tugboat/authoring/ID/plan.json
Writes now — only that plan. Each later command previews its own writes.
1. [to do] Create the Project files
   Command: tug layer new project --preview
2. [to do] Review every file and commit it yourself
   Needs: Keep only guidance your group has agreed. Tugboat does not commit or push.
3. [to do] Connect Project to the application
   Command: tug init --layered --preview
Preview only. Nothing was saved. Repeat with --yes to save this plan.
```

The plan is private and stays outside the repository. It contains your choices and never source code.
Progress comes from your files, so a saved plan never marks a step complete by itself.

| Command | Result |
| --- | --- |
| `tug author status` | Shows the plan and the next missing step. |
| `tug author resume` | Shows changed identity, inputs or trust, then asks you to confirm again. |
| `tug author cancel` | Removes the plan. Files you created stay. |

To change the scope, run `tug author plan` again.
Use `--source` to replace the suggested sources, or `--source none` for Core alone.
Outside an application, add `--folder organisation=PATH` or `--folder team=PATH` for the source folder.

## Create a new source

Run `tug layer new` in a terminal to create an Organisation, Team or Project source from a preview.
Tugboat asks for the source, folder, identifier, version and any parent Organisation.
It lists the files and waits for your answer. Core is read-only.

```sh
tug layer new organisation ../standards --id standards --preview
tug layer new team ../product --id product --format layered --parent https://github.com/acme/standards
tug layer new team ../product-team --format traditional
tug layer new project --id shop
```

Choose an empty folder or a fresh clone for a shared source. A Project stays inside its application.
Add `--yes` to write local files without a question.

| Team format | What it provides |
| --- | --- |
| `layered` | Locked guidance with an optional parent Organisation. No signed task records, claims, handover or shared approvals. |
| `traditional` | The same starter files as `tug team new`, with the existing signed Team services. It has no identifier or parent. |

Examples in the new files are inactive. Tugboat does not commit, push, approve or connect the source.
A second run makes no changes. If a requested value differs from an existing file, Tugboat shows a diff and writes nothing.
An interrupted run can leave some files. Run the same command again to finish.
An application with an existing Team installation must [migrate](#migrate-an-existing-team-installation) before it adds Project guidance.
Tugboat refuses if a worktree, a Team CI workflow or a local Team clone shows that installation.
A fresh clone on another machine can show none of these. Read the warning before you confirm or add `--yes`.

For `--parent`, give a local clone of the Organisation to check its role and address offline.
With an address only, Tugboat checks its form. A folder without an `origin` cannot detect that it names itself.
In both cases, connection checks the parent again.

### Use a GitHub repository

```sh
tug layer new organisation ../standards --id standards --github acme/standards --visibility private
```

This needs a terminal and GitHub CLI. Tugboat shows the owner, name, visibility and destination, then asks.
It creates the repository only if it does not exist, clones it and writes the files. You commit and push them.
It changes no settings or permissions of an existing repository. `--yes` does not answer the GitHub question.
If the clone fails, run the same command again. With `--preview`, Tugboat does not contact GitHub.

## Add Project guidance

Use a fresh application checkout or a checkout with Core only. Replace `shop` with your project identifier.
The default platform is general. Add `--platform ios` or `--platform android` for a mobile project.

1. Run `tug init --solo --project shop --yes`.
2. Run `tug init --check`.
3. Add your test command to the Project section in `.tugboat/config.yaml`.

This example uses Swift.

```json
{
  "schema": "tug.config/1",
  "project": {
    "id": "shop",
    "version": "1.0.0",
    "commands": {"test": ["swift", "test"]}
  }
}
```

4. Run `tug init --layered --preview`.
5. Run `tug init --layered --yes` after review.
6. Commit the configuration, lock and any guidance under `.tugboat/project/`.

Keep existing source declarations when editing a shared configuration.
Omit `--yes` for a confirmation prompt in a terminal.

## Attach or change a shared source

The administrator supplies [independent trust](team-repo-contract.md#application-configuration-lock) in the Git common directory.
Each entry needs an approved repository, commit and either a GitHub account or a trusted cache.
An account entry lets Tugboat download the approved revision through GitHub CLI. No manual clone is necessary.
Use the application's approved platform and repository identity.

1. Obtain approval for Team and any required parent Organisation.
2. Substitute the approved addresses and application name in these examples.
3. Preview and install the Team source.

```sh
tug init --layered --repo acme/shop-ios --team-repo https://github.com/acme/product --preview
tug init --layered --repo acme/shop-ios --team-repo https://github.com/acme/product --yes
```

4. Run `tug init --check`.

If you also need a separate Organisation source, obtain an updated trust file that includes both sources.
Preview the change before you install it.

```sh
tug init --organisation https://github.com/acme/standards --preview
tug init --organisation https://github.com/acme/standards --yes
```

You can reverse the order. Start with the Organisation command and its approval.
Then add Team after approval for both. A Team can also declare its parent Organisation.
Repeat the relevant command with an approved replacement address to change a source.
The preview can refresh account caches. It does not change the application files.
A conflict stops installation. Correct the reported definition before repeating the preview.

## Use Organisation without Team

1. Obtain [independent approval](team-repo-contract.md#application-configuration-lock) for the Organisation repository.
2. Replace the example URL with its approved address.
3. Run `tug init --organisation https://github.com/acme/standards --preview`.
4. Review the approved revision and proposed changes.
5. Run `tug init --organisation https://github.com/acme/standards --yes`.
6. Run `tug init --check`.

This setup uses one additional repository. It does not require a Team repository or tracker.

## Detach a source

1. Obtain an updated trust file that omits the released role and retains all other required roles.
2. Run `tug init --detach team --preview`.
3. Run `tug init --detach team --yes` after review.

Use `--detach organisation` for a directly declared Organisation.
A Team that still requires its parent must change that reference first.
An empty approved sources object releases the last shared source.
Tugboat records the enrolled application and platform in the worktree’s Git directory.
Release approval must match both values. Changing `--repo` or `--platform` cannot authorise detachment.
Deleting a manifest or trust file does not approve removal.

## Check or resume

Run `tug init --check` for offline readiness. Run `tug init --resume` after an interrupted installation.
Resume rechecks the saved choices and rejects a changed lock proposal.
New proposals also record the worktree, Git revision and previous lock.
If these change, review the original setup command again.
Older proposals can lack checkout details. Repeat the original setup command to review those proposals before installation.
If a source was already detached, resume verifies the result before clearing the saved proposal.
Run `tug doctor` to check installed files and capability gaps.
Run `tug init --check --activity qa` for the reading activity.
Use `--tool claude-code`, `--tool copilot-cli`, `--tool copilot-vscode` or `--tool codex` for a developer check.
Check [host discovery, permissions and hook trust](team-repo-contract.md#layered-host-installation) separately.
Run `tug codex install --full` for approved Codex hooks. Review them in Codex with `/hooks`.

## Migrate an existing Team installation

1. Sync the existing Team installation before provisioning layered trust.
2. Obtain approval for the installed Team revision and application scope.
3. Run `tug init --migrate --preview`.
4. Resolve competing choices with `--prefer local` or `--prefer team` when prompted.
5. Run `tug init --migrate --yes` with your selected preference.
6. Run `tug profile show` to inspect the imported choices.

Provisioning trust and previewing migration leave an existing Team installation active.
The switch occurs when you apply the migration.
The Project keeps its identifier and stores the selected profile in `.tugboat/project/profile.json`.
Team decisions, signer trust, task ownership and historical signatures stay in their original stores.
The imported profile grants no shared approvals. Repeating migration verifies the installation.
Each worktree keeps its migration backup in its Git directory.

For rollback, obtain a valid release approval with an empty sources object.
Run `tug init --rollback --preview`. Run `tug init --rollback --yes` after review.
Rollback checks for conflicting edits before archiving the release approval.
It keeps the migration backup until it restores all files.
If rollback stops, correct the reported problem. Run `tug init --rollback --yes` again.
Tugboat verifies the archived approval against the migration record before it continues.

## Verify the onboarding release walkthrough

Use the [development environment](#try-the-guided-menus) in the Tugboat repository.
Run `python -m unittest discover -s tests -p test_onboarding_release.py -v` from the repository root.

The tests select menu entries by their displayed text in temporary Git repositories.
They check an offline start, a shared Team across two apps, Organisation alone, a fresh clone and interrupted setup.
They also compare the setup choices in the README, the browser guide and the fictional walkthrough.
They simulate missing approvals, cache recovery and GitHub access checks with local Git repositories. They do not verify live account access or hook execution.
