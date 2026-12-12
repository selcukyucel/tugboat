# Team repo contract, version 2: draft

Contract: `tug.team-repo/2`. Draft 2, 6 December 2026.
Status: the owner made decisions V1 to V5 on 6 December 2026 (section 9). Tugboat 0.53.0 reads version 2, 0.54.0 writes it in a version 2 team repo, and 0.55.0 has `tug team upgrade` (section 8). No team repo is on version 2 yet. Version 1 stays in force until the upgrade in section 8 is done.
Base: [version 1](team-repo-contract.md), as Tugboat 0.52.0 enforces it. Everything that this draft does not change stays as version 1 says.

Version 2 lets a second tool, Piper, use the same team repo as Tugboat. Version 1 holds only mobile app repos, three agent tools, and work that belongs to a tracker story. Version 2 removes those three limits, says which tool wrote each record, and reserves a folder for Builder bundles.

## 1. Changes at a glance

| # | Change | Version 1 | Version 2 | Why |
|---|---|---|---|---|
| C1 | A platform for repos that are not mobile | `ios`, `android` | `ios`, `android`, `general` | A Piper project is often neither iOS nor Android |
| C2 | A rule scope for those repos | `company`, `ios`, `android` | adds `general`, rule IDs `GEN-NNN` | A team can give a general repo its own rules |
| C3 | Codex as a surface | three surfaces | adds `codex` | Piper supports Codex |
| C4 | Work with no tracker story | every record has a Jira or GitHub story | adds tracker `none`, with a key the writer mints | A Piper work item may have no story |
| C5 | The writing tool in every record | `tool_version` only | adds `tool`: `tugboat` or `piper` | A reader can tell the tools' records apart |
| C6 | A minimum version for each tool | `minimum_tool_version` | `minimum_versions`, one per tool | One project can hold both tools |
| C7 | A folder for Builder bundles | none | `builder/<harness_id>/`, owned by Piper | REQ-PTL-08 publishes bundles to the team repo |
| C8 | Sync checks the contract version | only `tug team check` checks it | every reader checks it before it applies anything | A reader must never half-apply a newer format |

## 2. Schema numbers

| Schema | Version 1 | Version 2 | Changed by |
|---|---|---|---|
| Marker | `tug.team-repo/1` | `tug.team-repo/2` | C1 to C8 |
| Profile | `tug.profile/1` | `tug.profile/2` | C1, C3, C4, C6 |
| Protected paths | `tug.protected-paths/1` | `tug.protected-paths/2` | C1 |
| Estate map | `tug.estate/1` | `tug.estate/2` | C1 |
| AI tool register | `tug.ai-tools/1` | `tug.ai-tools/1` | No change |
| Claim | `tug.claim/1` | `tug.claim/2` | C1, C4, C5 |
| Task event | `tug.task-event/1` | `tug.task-event/2` | C1, C3, C4, C5 |
| Report | `tug.report/1`, `/2` for a pull request, `/4` for analysis with ownership | `tug.report/3` for all other reports, `/5` for analysis with ownership | C1, C3, C4, C5 |
| Advisory question report | `tug.report/6` | `tug.report/7` | Adds `tool: tugboat`. Only Jira and GitHub stories use questions. |
| [Assumption report](team-repo-contract.md#assumptions-and-reassessment) | `tug.report/10` | `tug.report/11` | Adds `tool: tugboat`. |
| [Decision with watched inputs](team-repo-contract.md#assumptions-and-reassessment) | `tug.report/12` | `tug.report/13` | Adds `tool: tugboat`. Keeps personal confirmation. |
| [Risk exception](team-repo-contract.md#risk-exceptions) | `tug.report/14` | `tug.report/15` | Adds `tool: tugboat`. Retains the signed failure reference and expiry. |
| [Personal decision report](team-repo-contract.md#personal-decisions) | `tug.report/8` | `tug.report/9` | Adds `tool: tugboat`. Requires an enabled team policy and a separate confirmation signature. |
| Session summary | `tug.session-summary/1` | `tug.session-summary/2` | C1, C3, C4, C5 |
| Handover note | `tug.handover/1` | `tug.handover/2` | C1, C3, C4, C5 |

Question fields and history follow the [advisory question rules](team-repo-contract.md#advisory-question-events).
Tugboat reads both versions. Piper verifies published reports without deriving a claim or handover from a question.
No change to the marker, profile or existing workflow record formats is required.

Markdown files have no schema field. Their changes are covered by the marker.

## 3. Platforms and rule scopes (C1, C2)

- **`general`** is a third platform value. It means a repo that is neither an iOS nor an Android app: a service, a web app, a tool, an AI harness.
- It is allowed wherever version 1 allows a platform: `profile.json` `app_repos`, `permissions/protected-paths.json`, `estate/estate.json`, and the `platform` of every record.
- **`policies/general/`** is a third rule scope. Its rule IDs are `GEN-NNN`. Everything else about a rule is as in version 1.
- A general repo gets `company` and `general` rules, protected paths for `any` and `general`, and skills and agent definitions whose platform rules are `general`, or none.
- An iOS or Android repo never gets `general` rules.
- The rule ID pattern becomes `COM-`, `IOS-`, `AND-`, or `GEN-` and three digits. A skill or agent that names `GEN-` rules only is for general repos.

## 4. Surfaces (C3)

- **`codex`** is a fourth surface. It is allowed in `profile.json` `surfaces` and in the `surface` of every record.
- A tool generates host files only for the surfaces it supports. Tugboat ignores `codex` in the profile. It does not fail on it.

## 5. Work with no tracker story (C4)

- Jira accepts the same optional `tracker.jira_projects` list as version 1. Other trackers reject this field.
- **The profile's tracker** may be `{"kind": "none", "criteria_source": null}`. Such a project has no story picker, no acceptance criteria source, and no tracker comment.
- **A record's task** may be `{"tracker": "none", "key": "<owner>/<name>/<id>"}`:
    - `<owner>/<name>` is the app repo.
    - `<id>` has the form of a record ID, `YYYYMMDDTHHMMSSZ-<12 hex>`. The writer mints it when the work starts and keeps it for the whole task.
    - A tool keeps its own work ID, such as a Piper work ID, on its machine. The key never holds it, because two machines can make the same local work ID.
- **Place on the `records` branch**: `none/<owner>/<name>/<id>/<record id>.json`.
- A project with tracker `jira` or `github-projects` can still have records with tracker `none`, for work that has no story.

## 6. Records name their tool (C5), and the profile names a minimum for each tool (C6)

- **Every record** gets `tool`: `tugboat` or `piper`. `tool_version` is a version of that tool.
- **`profile.json`** replaces `minimum_tool_version` with `minimum_versions`:

  ```json
  "minimum_versions": {"tugboat": "0.60.0", "piper": "0.2.0"}
  ```

  - The keys are `tugboat` and `piper`. Each is optional. An empty object is allowed.
  - A tool with no key has no minimum.
  - A tool below its minimum keeps working, and keeps its records on the machine until it is updated, as in version 1.

## 7. Builder bundles (C7)

- **`builder/<harness_id>/`** holds one Builder bundle. `<harness_id>` is a slug.
- Piper defines and checks the files inside. They are the bundle files that `g34 harness builder build` writes, including `manifest.json`.
- Tugboat does not read the folder, does not copy it to an agent, and does not check its contents. `tug team check` refuses only a symbolic link in it, as everywhere.
- A bundle's role files are not installed from `builder/`. Its roles reach agents only as definitions in `agents/`, through a pull request (REQ-PTL-08, AC-08-5).

## 8. Readers, writers, and the upgrade

### Reader rules

1. **Check the marker first.** A reader reads the marker on the approved revision before it applies anything. A contract version it does not read stops the sync, and the reader says which version it found and which it reads. Nothing is applied.
2. **A version 2 reader reads version 1 records.** Records are kept for six months, so both versions are on the branch for at least that long after an upgrade.
3. **A reader leaves out the records of a repo it does not serve.** It still checks their signatures and secrets, and lists the ones that fail.
4. **Unknown values stay errors.** A version 2 reader refuses a platform, surface, tracker, or tool that version 2 does not name.

### Writer rules

- A tool writes the record schemas of the contract version that the marker says. In a version 1 team repo, Tugboat keeps writing version 1 records.
- Piper writes only to a version 2 team repo.

### The upgrade, in order

An older Tugboat stops at sync when it meets a `tug.profile/2` that it cannot validate. So every machine must have a Tugboat that reads version 2 before the team repo changes.

1. Release Tugboat R: it reads versions 1 and 2, writes what the marker says, and checks the marker at sync (C8).
2. In the version 1 profile, raise `minimum_tool_version` to R, through a pull request. Each machine's sync then tells its developer to update.
3. Wait until every teammate has updated. Each record carries the `tool_version` that wrote it, so the newest records show who has not.
4. Merge the upgrade pull request: the marker becomes `tug.team-repo/2`, and the profile, protected paths, and estate map get their version 2 schema. `minimum_tool_version` becomes `minimum_versions.tugboat`. No other content changes.
5. After the merge, Piper can connect.

`tug team upgrade --raise-minimum` opens the pull request of step 2. `tug team upgrade` opens the pull request of step 4, and refuses while the profile still accepts a tug older than 0.53.0. It is the only proposal that may change `tugboat.json`, and only to version 2.

### What each tool must build

| Tool | Work |
|---|---|
| Tugboat | Done in 0.53.0: read both versions, check the marker at sync, the new values in `formats.py` and `records.py`, `minimum_versions` in sync, `tug doctor`, and publishing, ignore `codex` and `builder/`. Done in 0.54.0: write version 2 records and first profiles in a version 2 team repo, refuse `tug init` in a project whose tracker is `none` (V5). Done in 0.55.0: `tug team upgrade`. |
| Piper | Read version 2 only (V4). Write version 2 records with `tool: "piper"`. Define the files of `builder/<harness_id>/`. |

## 9. Owner decisions, 6 December 2026

The owner took the recommendation each time.

| ID | Question | Options | Decision |
|---|---|---|---|
| V1 | How does version 2 name a repo that is not mobile? | A: one value, `general`, with one rule scope. B: platforms that the team defines in the profile, each with its own rule prefix. | A, `general`. It is a constant in each tool. B touches every check that reads a platform, and no team has asked for two kinds of general repo yet. A later version can add B. |
| V2 | How is work with no story keyed? | A: tracker `none`, a key of repo and minted ID. B: Piper's work ID as the key. | A, a minted key. Two machines can make the same Piper work ID. A minted ID never collides. |
| V3 | Does `builder/` come in version 2? | A: now. B: in a later version, when REQ-PTL-08 is built. | A, now. A new folder raises the contract version. One upgrade costs the team less than two. |
| V4 | Does Piper read version 1? | A: version 2 only. B: both. | A, version 2 only. Piper has no version 1 team repo to serve, and a version 1 repo cannot hold a general repo. |
| V5 | What does Tugboat do in a project with tracker `none`? | A: refuse `tug init`, and say why. B: work without the story steps. | A, refuse `tug init`. Tugboat's daily loop starts from a story. Without one, most of its steps have nothing to work on. |

## 10. Not changed

- The layout of version 1, apart from `policies/general/` and `builder/`.
- The Markdown header, strict JSON, exact fields, and the limits of each field.
- `permissions/ai-tools.json`, the optional [decision policy](team-repo-contract.md#permissionsdecision-authorityjson), `signers`, and how a record is signed and verified.
- How `main` changes: a pull request that a person merges.
- The six-month window for records.
