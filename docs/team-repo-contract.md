# Team repo contract, version 1

Contract: `tug.team-repo/1`. Written 6 December 2026 from Tugboat 0.52.0, commit `142ccae`.
Status: describes what Tugboat enforces today. Section 11 lists what version 1 cannot hold for a reader other than Tugboat. Nothing in section 11 is decided.

This is the format of a team repo: one GitHub repo per project that holds the project's rules, permissions, knowledge, decisions, agent definitions, skills, signing keys, and task records. Tugboat writes and reads it. Other tools may read it. The owner decided on 6 December 2026 that Piper reads the same format (decision D2 of the Piper team layer PRD section).

Where this document and the code differ, the code is what Tugboat does, and this document is wrong and is corrected. The code is `src/tugboat/formats.py` (team files), `src/tugboat/records.py` (task records), `src/tugboat/signing.py` (`signers`), and `src/tugboat/team_repo.py` (the whole-repo check, `tug team check`).

## 1. Versions

- **The contract version is the marker.** `tugboat.json` holds `"schema": "tug.team-repo/N"`. A reader states which contract versions it reads.
- **Tugboat 0.52.0 and older check the marker's version only in `tug team check`.** Their sync checks only that `tugboat.json` exists. What stops them at sync is a `profile.json` they cannot validate: sync then fails, and says to update `tug`. From 0.53.0, sync reads the marker first and applies nothing from a version it does not read.
- **Each JSON file and each kind of record has its own schema**, such as `tug.profile/1` or `tug.task-event/1`.
- **A number rises only when an older reader could misread the data.** Every reader refuses a field it does not know (section 3), so adding a field is such a change, and raises the number.
- **The contract version rises** when a folder or file is added, removed, or changes meaning, or when the schema number of any team file rises. This rule is set by this contract. No version 2 exists yet, so no tool applies it.
- **A team file with a schema the reader does not know is refused**, not guessed at. `tug team check` reports it as an error.
- **A record with a higher schema number than the reader knows is skipped**, and the reader says that a newer tool wrote it. A record is never refused as broken for being newer.
- **A reader may ignore a whole folder it does not use**, such as the estate map. It must not apply part of a file.
- **An optional file with its own schema does not raise the contract version** when a reader that does not know it can ignore it without misreading any other file. A reader that does not know it ignores it. The first is `radar/radar.json` (`tug.radar/1`), added on 9 December 2026 with Tugboat 0.56.0. Tugboat 0.55.0 and Piper ignore it.

### Configuration sources and Piper compatibility

The optional inventory in [layers.py](../src/tugboat/layers.py) reads four sources in this order.
It returns immutable metadata, content and command arguments.
It does not merge content, fetch repositories, run commands or change an installation.

| Source | Owner | Location | Version |
| --- | --- | --- | --- |
| Core | Tugboat maintainers | Installed package | Installed release and individual prompt versions |
| Organisation | Engineering organisation | Independent Git repository | `tugboat-layer.json` |
| Team | Product team | Independent Git repository | `tugboat-layer.json` or the existing Team marker |
| Project | Application maintainers | Tracked `.tugboat/config.yaml` and `.tugboat/project/` | Project version in the application manifest |

**Compatibility.** Existing Team repositories keep their marker, profile, paths and record formats.
Piper can continue to read contracts 1 and 2 with its existing version checks.
The inventory validates a legacy Team with the existing Team checker.
It reads rules from `policies/<scope>/` and preserves example and adopted status.
Top-level Markdown files such as `policies/overview.md` stay outside the rule inventory.
It uses the Git identity for the legacy layer ID and the marker schema for its format version.
No reader should infer Organisation policy from a legacy Team or move files automatically.

A layered source has a separate schema. Its manifest takes precedence over legacy discovery.
Piper and other readers must reject unsupported layered sources before applying content.
Do not interpret a layered repository as a legacy Team when both markers exist.
Legacy installation stops when it finds the application manifest or a layered Team source.
Use the [application configuration lock](#application-configuration-lock) to install these sources.
Keep existing `tugboat-checks.json` files in place.

**Application manifest.** Use one top-level field per line with JSON objects for nested fields.
A complete JSON object also works. The reader rejects duplicate keys and unknown fields.

```yaml
schema: tug.config/1
organisation: https://github.com/acme/standards
team: git@github.com:acme/shop.git
project: {"id":"shop-ios","version":"1.0.0","commands":{"test":["swift","test"]}}
```

Only `schema` is required. Omit any combination of the three optional fields.
Without a manifest the inventory returns Core alone.
A Project requires a unique lowercase slug and a three-part version.
Optional build, test and lint commands use argument lists from the checks profile format.
The inventory grants no permission to run them.

**Shared manifest.** Put `tugboat-layer.json` at the root of each new shared Git repository.
For example, a Team can reference Organisation directly.

```json
{
  "schema": "tug.layer/1",
  "role": "team",
  "id": "shop",
  "version": "1.0.0",
  "organisation": "https://github.com/acme/standards"
}
```

Use `"role": "organisation"` for Organisation. Omit the parent field there.
An application and its Team must name the same Organisation when both declare it.
The reader compares host, owner and repository without case or transport differences.
It rejects repeated layer IDs, repeated checkout roots, cycles and role mismatches.
A missing checkout stops inspection.

**Content.** New shared sources use the following paths at their root.
Project uses the same paths under `.tugboat/project/`.
Markdown follows the existing content validators.

| Path | Stable ID | Scope | Initial merge category |
| --- | --- | --- | --- |
| `rules/**/*.md` | Rule ID | Rule scope | additive |
| `knowledge/**/*.md` | Relative path below knowledge without the extension | Repository | additive |
| `decisions/**/*.md` | Decision ID | Repository or all | additive |
| `agents/<name>.md` | Agent name | Platform from rules or all | default |
| `skills/<name>/SKILL.md` | Skill name | Platform from rules or all | default |
| Shared or Project `commands` | Step name | Project | default |
| Shared or Project `requirements` | Lowercase slug | All | additive |

Each item includes its kind, relative source path and version.
Content inherits the source version. A versioned skill extension uses the referenced prompt version.
Keep knowledge paths stable across edits. A rename changes the note ID.
The optional `categories` object in a shared manifest or Project maps local `kind:id` keys to `mandatory`, `default` or `additive`.
For example, `{"rule:IOS-001":"mandatory"}` requires a local rule with that ID.
Categories leave adoption status and enforcement mode unchanged.

Core exposes bundled prompt contracts, starter rule defaults and mandatory workflow procedures.
Starter examples cannot satisfy external rule references.
Agents and ordinary skills can reference existing rules in their own or a preceding layer.
Ordinary skills name rules in the header or body. A reference cannot activate an example.
Versioned skill extensions must reference adopted rules in their own or a preceding layer.

Legacy sync checks the staged Team copy before replacing the installed copy.
Host installation checks the cached copy again.
An unresolved prompt reference or unsupported skill contract version stops the update and preserves the previous files.
Correct the reference or contract version in the source before retrying sync.

Runtime enforcement, schema validation, permissions, signer identities and task records remain outside content merging.
Team tool approval and each host's local hook trust remain separate decisions.
Generated host files, local caches, draft files and personal preferences stay outside tracked inputs.
Removal preserves application inputs and the tracked lock.

**Offline resolution.** Call `tugboat.resolution.resolve(inventory, platform="ios", repo="acme/shop-ios")`.
The resolver selects company rules and the specified platform and repository.
It processes Core, Organisation, Team and Project in order.
It sorts each layer by kind, ID and path. Missing layers and omitted entries leave inherited values intact.
The first external definition of a Core starter rule sets its category.
Later definitions must keep the category.

| Category | Accepted operation |
| --- | --- |
| Mandatory | Repeat the same value. A rule can also change from advisory to required if all other fields and prose stay identical. |
| Default | Replace the complete value with a validated value of the same kind. An agent can retain or reduce its tool list. |
| Additive | Add distinct IDs. Repeat an ID only with identical content. The first source retains its position. |

The resolver rejects ambiguous definitions in one layer. It accepts identical additive duplicates.
It compares parsed Markdown fields and body independently of the source path and layer version.
Text cannot grant permissions. The resolver checks explicit requirement IDs and a limited set of instructions.
It cannot detect all contradictions in natural language.
Use the same requirement ID for declarations about the same obligation.
For example, an Organisation manifest can include these fields.

```json
{
  "requirements": {"security-review": true},
  "categories": {"requirement:security-review": "mandatory"},
  "commands": {"test": ["make", "test"]}
}
```

A Team can add `"requirements": {"domain-review": true}`.
A Project can add `"requirements": {"platform-tests": true}` and replace the test command.
Setting `security-review` to false or changing its category stops resolution.
An ordinary layered skill can declare `requirements: {"security-review": true}` in its header.
Each assertion must match a requirement in the effective configuration. A skill cannot create a requirement.
Versioned skill extensions still accept only approved rule references.

The resolver also checks standalone instructions in skill, agent and rule bodies outside fenced code.
It recognises `disable`, `skip`, `bypass` and `omit` followed by a requirement ID or its words.
For example, `Disable security review.` conflicts with an enabled `security-review` requirement.
Changing the skill name does not hide this conflict. Use structured assertions for other wording.

Commands use the same argument validation in all layers. Resolution never executes commands.

The snapshot contains `effective` definitions and `replacements` pairs with both values and source paths.
Use one `Configuration` instance per application and scope.
Call `refresh(app_path, checkout=checkout, platform="ios", repo="acme/shop-ios")` before use.
A failed refresh retains the last successful snapshot in `previous` for inspection.
The `for_action()` method raises `DataError` until a refresh succeeds.
An application manifest prevents legacy hooks, reviews and check runs from using stale Team files.
A failed refresh leaves the previous files intact. Read-only tool calls remain available.
The check runner can validate standalone projects without a legacy Team installation.
It resolves the GitHub repository and platform before running any step.
Each selected layered command must match the existing checks profile.
A missing shared checkout stops the run. The runner never fetches sources or grants tool approval.
Layered host installation remains disabled. Local hook trust stays under the developer’s control.

**Offline inspection.** Call `tugboat.layers.core()` without a repository.
Call `tugboat.layers.inventory(app_path, checkout)` for the ordered sources.
The caller supplies a function that maps each checked Git address to a local checkout path.
The caller owns revision verification. Omit the function when the application has no Git sources.

### Application configuration lock

A lock pins guidance to particular commits. Commit `.tugboat/tugboat.lock` with the application.
The manifest still declares the sources. The lock records their identities and exact revisions.
Core and Project need no remote. Git stores the lock separately on each branch.

**Opt in.** Existing Team installations continue unchanged until you opt in.
Use a test checkout first. Layered sync replaces managed files only after it validates the lock.
With a Team installed, prefer `tug init --migrate --preview`. For the manual steps below, declare `team` in the
configuration. `tug lock` refuses a new lock without it, because that lock would remove the Team's protections.
`tug sync` also refuses a lock that has no configuration.
A missing source or an invalid lock blocks guarded actions. Tugboat never substitutes a previous Team copy.

1. Declare optional sources in `.tugboat/config.yaml`. Omit this file for Core alone.
2. For shared sources, configure trusted revisions as described below.
3. Run `tug lock create --platform ios --repo acme/shop-ios` with your application scope.
4. Run `tug lock frozen` to verify the result.
5. Stage the lock with `git add -f -- .tugboat/tugboat.lock`.
6. Commit the lock with the manifest and tracked Project inputs.
7. Run `tug sync` to install the verified configuration.
8. Check the reported limitations before you enable hooks in your coding tool.

Use `android` for Android. The default platform is `general`.
Omit `--repo` when no shared source or repository-specific guidance needs it.
The lock stores the scope for later validation.

| Command | Effect |
| --- | --- |
| `tug lock create` | Create a missing lock. Refuse to overwrite an existing lock. |
| `tug lock preview` | Show proposed revisions, policy changes, agent tool lists and prompt digests without writing. |
| `tug lock update` | Report the changes and atomically replace the lock after validation. |
| `tug lock preview --only team` | Preview a Team refresh while retaining the Organisation commit. |
| `tug lock update --only organisation` | Refresh only Organisation. Keep the Team commit. |
| `tug lock frozen` | Rebuild the pinned result offline. Return a nonzero exit code on drift or unavailable enforcement. |

Use a full update after a manifest, Project, Core, resolver or scope change.
An explicit update selects approved commits from the trust file. It never follows a moving branch.
Sync keeps the locked revisions. Session start uses the same installation process offline.
Run `tug sync --offline` to use only local Git objects. Core and Project alone never contact a service.
The standalone check runner also validates the lock before running a matching checks profile command.
The lock grants no permission to run commands or trust hooks.

**Current restrictions.** A developer or trusted CI job supplies `tugboat-trust.json` under the Git common directory.
Run `git rev-parse --git-common-dir` from the repository root to locate it.
Worktrees share this trust file. A branch cannot change it through tracked application files.
Keep the trust file and cache under trusted administration. Never populate them from an untrusted branch or its lock.
The producer must verify each current commit and set an expiry according to its freshness policy.

For example, replace the sample commit, path, scope and expiry with approved values.

```json
{
  "schema": "tug.trust/1",
  "platform": "ios",
  "repo": "acme/shop-ios",
  "expires": "2027-01-01T00:00:00Z",
  "sources": {
    "organisation": {
      "url": "https://github.com/acme/standards",
      "cache": "/trusted/standards",
      "commit": "0123456789abcdef0123456789abcdef01234567"
    }
  }
}
```

Include each configured shared role, including Organisation inherited through Team.
For a local `cache`, use a separate trusted Git clone for each role. Set its `origin` to the declared identity.
For managed downloads, replace the entire `cache` entry with `"account": "alice"`. Use your approved GitHub login.
Online lock creation, preview, update and sync check the active GitHub CLI account and repository access.
Tugboat fetches the approved commit over HTTPS. It separates cached objects by repository, login and approved commit.
A failed access check blocks offline reuse until another online check succeeds.
Offline validation cannot detect new remote access changes. The independent trust expiry still applies.
The cache must contain the pinned commit, the current approved commit and their connecting history.
The reader verifies identity and ancestry, reads Git objects directly and checks blob digests.
It ignores uncommitted cache edits. Shared trees must contain ordinary files and fit within 64 MiB per revision.
Missing commits, expired trust or changed identities stop validation.

Frozen validation checks Project references against the locked guidance.
Removing an advisory rule upstream leaves historical references valid.
An update to a revision without that rule requires you to correct those references.
Tugboat checks current shared restrictions separately, including tool limits for Project agents.

Frozen reports identify the locked and current enforcement commits.
Previews also show the proposed commit for each source, including unchanged pins.
If trust expires, Tugboat reports the locked and last known enforcement commits and stops before reading the cache.
Changed mandatory constraints, revoked reviewer access or different permission files block historical use.
Review the changes before updating. Updating trust does not update the tracked lock.
Branch edits cannot remove a source required by the trust file.

**Frozen CI.** Provision the approved trust file and caches independently before running `tug lock frozen`.
The `tug.lock/1` format requires matching Core and resolver versions.
The input digest covers the manifest and recognised Project files.
It excludes the lock, generated files, cache paths, trust expiry and Git credentials.
The resolved records include stable IDs, versions, policy fields, tool lists and content digests.
A mismatch leaves the existing lock untouched.

### Layered host installation

Each worktree has its own generated files and installation record. Git excludes generated files locally.
Sync stops on tracked collisions or edited host files. It removes obsolete files only when their contents match the previous record.
Before writing files, sync saves a recovery record in the worktree’s Git directory.
After an interruption, run `tug sync` again. It restores the previous installation before validation.
Recovery stops if you changed a file after the interruption. Save your changes separately before restoring the file.
Sync reports disabled Claude Code hooks without changing `disableAllHooks`.
Run `tug context PATH` to select task guidance for a file. Use `tug context --changes` for the current changes.

| Host | Instructions, skills and agents | Controls |
| --- | --- | --- |
| Claude Code | `.claude/rules/tugboat.md`, `.claude/skills`, `.claude/agents` | Local hooks and Edit confirmation rules |
| GitHub Copilot CLI | Shared Claude files and session instructions | Trusted hooks check paths. Claude Edit rules do not apply. |
| GitHub Copilot in VS Code | Shared Claude files and session instructions | Check workspace trust and hook support separately. |
| Codex CLI | Session instructions reference the shared rules. Skills use `.agents/skills`. Agents use `.codex/agents`. | Run `tug codex install --full` for hooks. Check trust with `/hooks`. |

Tugboat leaves personal instructions and local trust choices intact.
Shared files cannot enforce a host allowlist. Check tool approval before you open the checkout.
A shared configuration requires an explicit Codex entry for Codex installation.
Model approval, MCP server approval and AI use policies require separate checks.
Codex reviewer agents use a read-only sandbox. Tool lists alone do not enforce access.
Layered installations do not support signed review runs or task checkpoints.

### Bootstrap history extension

Tugboat 0.76.0 adds optional `tug.bootstrap-history/1` records to contracts 1 and 2.
Older readers ignore this folder. It is outside the app copy and the task record branch.
No marker, profile, signing or agent file changes are necessary.

Each app has a sequence of immutable files on the reviewed team branch.
The path is `bootstrap-history/APP/NNNNNNNN.json`.
`APP` is the first 16 hexadecimal digits of SHA-256 over the canonical JSON string of the lowercase repository name.
Numbers start at `00000001`. Concurrent proposals for the same app must use the same next number.

| Required fields | Meaning |
|---|---|
| `schema`, `app`, `scope` | Exact schema, lowercase owner/repository and a screened relative path. An empty path means the whole app. |
| `run`, `previous` | Unique 16-digit lowercase hexadecimal attempt ID and previous attempt ID for this app. The first record uses null for the previous ID. |
| `commit`, `team_revision` | Full Git IDs of the app snapshot and reviewed team base. |
| `requester`, `tool`, `analyser` | Registered login or null, Tugboat version and positive analyser version. |
| `settings`, `tree`, `window` | SHA-256 digests of analysis settings, eligible source inventory with exclusion counts, and accessible history window. |
| `history` | First-parent depth from 0 through 100. |
| `events` | Ordered objects with `kind` and UTC `at` ending in Z. The first event is `started`. The last is `completed`. |
| `eligible`, `analysed`, `carried`, `excluded` | Source counts. Analysed and carried files together cannot exceed eligible files. Exclusions include metadata and content checks. |
| `notes` | Unique 16-digit lowercase hexadecimal IDs of notes in this proposal. A coverage-only proposal uses an empty list. |

A pause, interruption or failure requires a resume before completion.
The event names are `paused`, `interrupted`, `failed` and `resumed`. Cancellation stays private.
The team checker rejects unknown fields, invalid sequences, gaps and duplicate run IDs.
The history reader also rejects edits and deletions in the fetched first-parent history.
It derives the accepting commit and timestamp from the addition on that branch.
GitHub review information is supplementary. A draft, reservation or open pull request cannot establish acceptance.

## 2. Layout

| Path | Required | Format | Schema | Holds |
|---|---|---|---|---|
| `tugboat.json` | Yes | JSON | `tug.team-repo/1` | The mark that this is a team repo, and the contract version |
| `profile.json` | After the first `tug init` | JSON | `tug.profile/1` | The project's choices: app repos, tracker, surfaces, approval mode |
| `policies/ai-use.md` | No (warned) | Markdown | — | The AI use policy, one page |
| `policies/<scope>/<ID>.md` | No | Markdown | — | One engineering rule per file |
| `permissions/protected-paths.json` | Yes | JSON | `tug.protected-paths/1` | Files an agent must not change unasked |
| `permissions/ai-tools.json` | Yes | JSON | `tug.ai-tools/1` | The approved agent tools, models, and MCP servers |
| `permissions/decision-authority.json` | No | JSON | `tug.decision-authority/1` | Roles and accounts for the decision preview |
| `permissions/review-calendar.json` | No | JSON | `tug.review-calendar/1` | Local review reminders for open questions |
| `knowledge/**/*.md` | No | Markdown | — | One note about the code per file. Sub-folders are allowed. |
| `decisions/DEC-NNNN-*.md` | No | Markdown | — | One decision record per file |
| `estate/estate.json` | Yes | JSON | `tug.estate/1` | Apps, modules, owners, environments |
| `radar/radar.json` | No | JSON | `tug.radar/1` | The tech radar: each library with a ring, `adopt`, `trial`, `assess`, or `hold`. Optional, from Tugboat 0.56.0. |
| `agents/<name>.md` | No | Markdown | — | One approved agent definition per file |
| `skills/<name>/SKILL.md` | No | Markdown | — | One skill per folder. Other files in the folder belong to the skill. |
| `signers` | No (warned) | Text | — | The team's public SSH signing keys |
| `.github/workflows/` | No | YAML | — | The team repo check and the CI secret scan. Not read by any agent. |

- A file named `README.md` anywhere is documentation. It is never read as a rule, a note, or a record.
- Only these parts reach an agent: `tugboat.json`, `profile.json`, `policies/`, `permissions/`, `knowledge/`, `decisions/`, `estate/`, `agents/`, `skills/`. `signers` and `.github/` stay in the clone.

## 3. Rules for every file

- **Text** is UTF-8.
- **JSON** is strict: no duplicate field, no `NaN` or `Infinity`, nesting at most 40 levels, a file at most 1 MiB.
- **Fields are exact.** A missing field is refused, and so is a field that this contract does not define.
- **Text fields** are non-empty, within their length limit, and hold no control characters.
- **Markdown files** are at most 512 KiB and start with a header (section 4). The body under the header is not empty.
- **No symbolic links.** A link anywhere in the team repo is an error.
- **No secrets.** Notes and decision records that hold what looks like a secret are refused. Every record is scanned before it is published and again when it is read.

Common value types:

| Type | Rule | Example |
|---|---|---|
| slug | Lowercase letters and digits, words joined by `.`, `_`, or `-`, starting with a letter | `shop-ios` |
| repo | A GitHub repository as `owner/name` | `acme/shop-ios` |
| glob | A path pattern inside a repo: forward slashes, no empty, `.` or `..` part, `**` only as a whole part | `Sources/Auth/**` |
| date | A real calendar date, `YYYY-MM-DD` | `2026-11-13` |
| timestamp | ISO 8601 with a time zone. Stored in UTC with a trailing `Z`. | `2026-11-15T10:15:30Z` |
| login | A GitHub account name | `pat-dev` |
| revision | A full Git commit ID, 40 or 64 hex characters | |

## 4. The Markdown header

Rules, the AI use policy, notes, decision records, agent definitions, and skills start with a header between two `---` lines:

```
---
title: How login tokens are refreshed
paths: ["Sources/Auth/**", "Tests/AuthTests/**"]
---
```

- The first line of the file is `---`. The header ends at the next `---` line, within 60 lines.
- Each line is `key: value`. A key is lowercase letters, digits, and `_`, starting with a letter.
- A value is plain text, or JSON when it starts with `[`, `{`, or `"`.
- Plain text must be written in double quotes when it starts with a symbol, contains `: ` or ` #`, or ends with `:`.
- Anything outside this small part of YAML is refused, not guessed at.

## 5. JSON files

### `tugboat.json`

| Field | Value |
|---|---|
| `schema` | `"tug.team-repo/1"` |

### `profile.json`

| Field | Value |
|---|---|
| `schema` | `"tug.profile/1"` |
| `project` | slug, at most 60 characters |
| `app_repos` | Up to 50 objects: `github` (repo), `default_branch` (a branch name), `platform` (`ios` or `android`). Each repo once. |
| `tracker` | `kind` (`jira` or `github-projects`) and `criteria_source`: `null`, or `kind` (`field`, `section`, or `task-list`) and `name` (text, at most 200). Jira also accepts optional `jira_projects`, a list of 1 to 100 unique project keys. The absence of this field allows all projects. |
| `ci_features` | Any of `secret-scan`, `guardrail-pack`, `dependency-verification`, each once |
| `surfaces` | At least one of `claude-code`, `copilot-cli`, `copilot-vscode`, each once |
| `approval_mode` | `teammate` or `owner` |
| `minimum_tool_version` | A Tugboat version such as `0.52.0` |
| `frameworks` | Any of `nist-ai-rmf`, each once |

### `permissions/protected-paths.json`

| Field | Value |
|---|---|
| `schema` | `"tug.protected-paths/1"` |
| `paths` | Up to 500 objects: `pattern` (glob), `platform` (`ios`, `android`, or `any`), `reason` (text, at most 300). Each platform and pattern pair once. |

### `permissions/ai-tools.json`

| Field | Value |
|---|---|
| `schema` | `"tug.ai-tools/1"` |
| `agent_tools` | Up to 100 entries: `id` (slug, at most 60), `name` (at most 100), optional `note` (at most 300) |
| `models` | The same as `agent_tools` |
| `mcp_servers` | The same, plus optional `hosts` and `commands`, each a list of 1 to 10 words |

- A group with entries is the whole approved list for that group. An empty group means the team has not made that list yet, so nothing in it is ruled out.
- An MCP server is known by how it runs, never by the name a developer gives it. `hosts`: lowercase host names of a remote server, matched exactly. `commands`: the program or package a local server runs, matched without its version.
- One host or one command belongs to one server only.
- Each `id` is unique in its group.

### `permissions/decision-authority.json`

This optional policy uses the same format for both contract versions. It requires a project profile.
The [decision preview](../README.md#preview-decision-authority) reads the policy and profile from the same fetched revision of `main`.

| Field | Value |
|---|---|
| `schema` | `"tug.decision-authority/1"` |
| `confirmation` | Optional. `off` (default) enables preview only. `ssh` enables personal signatures. |
| `roles` | 1 to 100 roles. Each has a unique `name` (slug) and 1 to 50 GitHub logins in `accounts`. |
| `substitutes` | Optional field in a role. Up to 50 additional GitHub logins. |
| `escalate_to` | Optional field in a role. The name of another role. Escalation routes cannot form a loop. |
| `rules` | 1 to 500 rules. Each has a decision `type` (slug), `repo`, `mode` and 1 to 50 distinct role names in `roles`. |
| `exceptions` | Optional in a rule. One to 100 distinct pairs of an adopted `rule` ID and a permitted `source`. |
| `final_role` | Required in a rule with mode `final`. Other modes exclude this field. |

All role references must identify defined roles. Each account can occur only once within a role, including substitutes.
Each repository must appear in the profile. Each decision type can have only one rule per repository.
Tugboat ignores differences in letter case for repository names and logins.

- `one` allows any one account from the listed roles to decide.
- `all` requires agreement from each listed role.
- `final` requires review by each listed role before the named final role decides.

The preview lists possible substitutes and escalation contacts. It grants no delegation or approval.
Without a matching rule, the preview reports that the team has assigned no authority for that decision.
Enabling confirmation authorises the accounts' registered signing keys for the separate `tugboat-decision-v1` namespace.
Tugboat preserves key validity dates. It restricts each confirmation to the account listed in the fetched `signers` file.
Older clients skip decision records. Update the participating clients before enabling this field.

### `permissions/review-calendar.json`

Both contracts use the same optional [review calendar](../README.md#optional-team-review-calendar).
Tugboat reads it from the last fetched team revision. Explicit signed dates and event deferrals take precedence.

| Field | Value |
|---|---|
| `schema` | `"tug.review-calendar/1"` |
| `timezone` | A time zone name such as `Europe/London` |
| `working_days` | 1 to 7 distinct weekday numbers. Monday is 1. |
| `holidays` | Up to 500 distinct local dates in `YYYY-MM-DD` format |
| `review_after_days` | 1 to 365 working days after the original request date |

### `estate/estate.json`

| Field | Value |
|---|---|
| `schema` | `"tug.estate/1"` |
| `apps` | Up to 50 apps: `id` (slug), `name`, `platform` (`ios` or `android`), `repo` (repo), `owner` (at most 100), `environments` (up to 20 slugs), `modules` |
| `modules` (of an app) | Up to 500: `id` (slug), `paths` (1 to 50 globs), `owner` |

## 6. Markdown files

### `policies/ai-use.md`

| Field | Value |
|---|---|
| `title` | At most 150 characters |
| `status` | `example` or `adopted` |

The body is at most 8,000 characters and has three `##` sections: `Data that must never enter a prompt`, `Accounts`, and `Accountability`. Only an `adopted` policy is given to an agent.

### `policies/<scope>/<ID>.md`

| Field | Value |
|---|---|
| `id` | `COM-NNN`, `IOS-NNN`, or `AND-NNN` |
| `title` | At most 150 characters |
| `scope` | `company`, `ios`, or `android`. It matches the ID's prefix and the folder. |
| `mode` | `advisory` or `required` |
| `status` | `example` or `adopted` |

- The file name is the ID: `policies/ios/IOS-001.md`. Each ID once in the repo.
- The body is the rule, at most 20,000 characters.
- No other folder is allowed under `policies/`.
- Only an `adopted` rule is applied. An `example` rule shows the format.
- An advisory rule can include a `## Change-size limit` section in its body. This section contains one whole number from 1 to 999999999. Tugboat warns when the total number of added and deleted text lines exceeds that limit.
- A rule can include one `## Forbidden added paths` section in its body. The section contains a JSON array of 1 to 50 unique path globs. The CI guardrail pack checks newly added files against these globs under the rule's existing ID.
- A rule can include one `## Feature flag paths` section in its body. The section contains a JSON array of 1 to 50 unique path globs. The session review checks matching changes for evidence of a remote flag and its named owner.

### `knowledge/**/*.md`

| Field | Value |
|---|---|
| `title` | At most 150 characters |
| `owner` | The person or group who keeps the note true, at most 100 |
| `repo` | The app repo the note is about |
| `paths` | 1 to 50 globs: the code the note describes |
| `last_verified` | date |

A note is refused when it holds what looks like a secret, or reads like a raw chat transcript.

### Optional `knowledge/evidence.json`

The file uses schema `tug.note-evidence/1` with either team repo contract.
Its `repos` array names the registered app repositories that require note evidence.
Its `notes` object maps a path relative to `knowledge/` to an evidence entry.
Each entry contains the full `note_sha256`, the reviewed app `commit` and a `files` object.
The `files` object maps up to 20 exact app paths to their Git blob IDs.

1. Sync the app checkout and review the full note against the evidence files.
2. Run `tug notes --snapshot NOTE FILE...` in that checkout. Replace `NOTE` with the path below `knowledge/`.
3. Add the resulting entry to the `notes` object and propose the file through the usual team pull request.
4. Run `tug notes --inspect` after merge and sync to see the state of the notes.

For a new draft, run `tug capture accept NOTE --evidence FILE` to record evidence during review.
Repeat `--evidence FILE` for each other file the note relies on.
The proposal includes the note and its evidence in one pull request.
If the note or an evidence file changes before submission, review and accept the draft again.

For approved apps, bootstrap review includes the cited source file and scan commit in the evidence entry.
A reviewed replacement becomes the active text. Git keeps the previous version for historical review.

Teams can start with evidence for a single app. When a team adds that app to `repos`, Tugboat withholds its notes without matching evidence.
In those apps, `tug notes PATH` offers notes with current evidence. `tug notes --show NOTE` checks again before printing the text.
The check compares each Git blob ID with the current commit and the local file without running Git filters.
It withholds notes with missing files, changed content, changed note text or files over 2 MiB.
If an app uses Git filters that change the local bytes, the note can require review even if the committed blob is unchanged.
Older Tugboat releases keep their existing note behaviour. Upgrade participating clients before piloting the policy.

#### Watch inputs that can change

New evidence entries track committed dependency manifests, lockfiles and applicable team guidance.
Tugboat checks dependencies in the evidence file’s directory and its parent directories.
For Swift packages, it also checks lockfiles inside the applicable Xcode project or workspace.
Add other inputs, such as a configuration file or a dependency in a separate module, as explicit evidence files.
Changes to tracked dependency files count before commit. A newly added dependency file counts after commit.
Tugboat compares approved rules and accepted decisions after each sync. Decisions for unrelated paths leave the note eligible.

Use `--story KEY --criteria` with `tug notes --snapshot` or `tug capture accept` to watch acceptance criteria.
Tugboat uses the last complete criteria read from the approved tracker source in this checkout.
It withholds the note if that read is missing, incomplete or different. A fresh acceptance comparison also reports how many notes need review.
Use `--story KEY --check NAME` to watch a published passing check for the current app commit.
Repeat `--check NAME` to watch more checks. Use `--review-by YYYY-MM-DD` for guidance that needs review by a set date.
Run `tug notes --inspect` to see why a note needs review.

A new snapshot keeps previously recorded story watches and the review date unless a reviewer supplies replacements.
Tugboat checks local observations and synced records during lookup. It does not poll trackers, install dependencies or rerun tests.
Older evidence entries without these inputs still use their original file checks. Refresh those entries during review to add the new checks.

### Optional `knowledge/conflicts/ID.json`

1. Run `tug notes --report-conflict NOTE FILE --reason 'DESCRIPTION'` in the app checkout.
2. Replace `NOTE` with the note name and `FILE` with one committed app file that shows the contradiction.
3. Describe the discrepancy in place of `DESCRIPTION`.
4. Copy the ID from the local report. To share it, run `tug notes --propose-conflict ID` in Terminal and review the preview.

The local report withholds that note version where the reported file has the same content or the checkout descends from the reported commit.
Later edits on the affected branch still require review.
Sharing creates a pull request. Merge it only when the team confirms the conflict for that note and evidence.
An approved report withholds the exact version for teammates after sync. Run `tug notes --conflicts` to see reports and review status.
If the team dismisses a report, change its status to `dismissed` in a team pull request. Note evidence still needs to match before delivery.
If the team corrects a note, review the replacement and its evidence together. A report about the old version cannot apply to the replacement.
Use the team’s normal GitHub reviewer process to notify the note owner.

The file uses schema `tug.note-conflict/1`. It records the app, note path, observation, time and status.
Its `evidence` object uses the same shape as a note evidence entry with one file.
The ID binds the app, note path, note version and file content. Reports contain no copied source files.

### `decisions/DEC-NNNN-*.md`

| Field | Value |
|---|---|
| `id` | `DEC-NNNN`. The file name starts with it. Each ID once. |
| `title` | At most 150 characters |
| `date` | date |
| `status` | `proposed`, `accepted`, or `superseded` |
| `paths` | Up to 50 globs. It may be empty. |
| `repo` | Optional. With it, the record is about one app repo. Without it, the record holds for the whole project. |

The body has four `##` sections: `Context`, `Options`, `Choice`, and `Reason`.

### `agents/<name>.md`

| Field | Value |
|---|---|
| `name` | slug, at most 60. The file name is the name. |
| `description` | At most 300 characters |
| `tools` | 1 to 50 tool names, each once |
| `rules` | Up to 200 rule IDs, each in `policies/` |

The body is the agent's instructions.

### `skills/<name>/SKILL.md`

| Field | Value |
|---|---|
| `name` | slug, at most 60. The folder has the same name. |
| `description` | At most 1,000 characters |

Other header fields are allowed and passed on, because agent tools define their own. The body should name the rules it applies by ID, such as `IOS-001`.

## 7. `signers`

One line for each key, in Git's "allowed signers" format for SSH signatures:

```
<GitHub account> namespaces="git" <key type> <public key>
```

- A line starts with one GitHub account name. A pattern or a list is refused.
- The options allowed are `namespaces="git"`, `valid-after="…"`, and `valid-before="…"`.
- Key types: `ssh-ed25519`, `sk-ssh-ed25519@openssh.com`, `ecdsa-sha2-nistp256`, `ecdsa-sha2-nistp384`, `ecdsa-sha2-nistp521`, `sk-ecdsa-sha2-nistp256@openssh.com`, `ssh-rsa`.
- One key belongs to one account. At most 500 keys, and the file is at most 256 KiB.
- Lines that are empty or start with `#` are ignored.
- A retired key keeps its line with `valid-before`, so that the records it signed stay verified. It is never deleted.

## 8. Which app repo gets what

A reader works for one app repo at a time. The profile gives the repo's platform.

| Content | Given to an app repo when |
|---|---|
| Rules | The rule is `adopted`, and its scope is `company` or the repo's platform |
| AI use policy | It is `adopted` |
| Protected paths | The entry's platform is `any` or the repo's platform |
| Notes | The note's `repo` is this repo. The agent gets an index, then reads a note only when its task touches the note's `paths`. |
| Decision records | The record has no `repo`, or its `repo` is this repo |
| Agent definitions | The platform rules it names are this repo's platform, both platforms, or none |
| Skills | The same, from the rule IDs its text names. A skill that names rules of both platforms, only company rules, or no rule goes to every repo. |
| AI tool register | Always |
| A repo that is not in the profile | Company rules only |

## 9. How the team repo changes

- **`main`** changes only through a pull request that a person merges. In `teammate` mode one approving review from any teammate is required. In `owner` mode a pull request is required with no approving review, because GitHub does not let an author approve their own pull request.
- An agent may propose a change. It never approves or merges one.
- **A reader uses the approved revision only**: the `main` it last fetched from GitHub, never the clone's working files. A local edit or a local commit in the clone never reaches an agent.
- A reader gives the agent a read-only copy of that revision inside the app repo, ignored by Git.

## 10. Task records

Task records live on a second branch, `records`, and nowhere else.

### Place

One JSON file per record, at a path its own content gives:

```
jira/<KEY>/<id>.json                          jira/SHOP-123/20261115T101530Z-3f9a1c2b7d4e.json
github-projects/<owner>/<name>/<number>/<id>.json
```

A record that is not at its own path is left out.

### Rules

- A record is written once and never edited. A second write to the same path is refused.
- Publishing only adds files, in signed commits. Only `tug expire` (below) and `tug task remove` remove files. Each removal is a signed commit that only deletes files, after a person confirms in Terminal.
- A record is at most 512 KiB.
- The `id` is the time in UTC and 12 random hex characters: `20261115T101530Z-3f9a1c2b7d4e`. IDs sort by age and never collide.
- Active task reads leave out records older than six calendar months, by their own `at`. A checkpoint does not reset the date of a saved result.
- No record holds a raw chat transcript or source code beyond file paths. No field exists for either, and text that reads like a transcript is refused.

### Published history retention

Set `permissions/record-retention.json` through a team pull request on `main`.

```json
{"schema":"tug.record-retention/1","months":12}
```

Use a whole number from 6 to 120. Use `null` to disable cleanup. Without this file, Tugboat uses six calendar months.
The policy controls `tug expire` on the published branch. It keeps the active task window at six months.
Upgrade the teams that run cleanup before adopting a longer policy. Older clients use the original cutoff.
Set the profile’s minimum Tugboat version after the new version is available to the team.

Run `tug records history KEY` in Terminal for a read-only review of published history.
It can show retained files and records removed by cleanup, if the fetched Git history still contains them.
Use `--show ID` to view one record. The lookup checks the original signed commit with the currently approved signing keys and screens the content.
Unpublished records stay out of published history. Older records stay out of active task context.

### Who may be believed

A reader uses a published record only when all of these hold:

1. The commit that last added or changed its file is signed.
2. Git finds the signing key in `signers` on the approved revision of `main`.
3. The account that `signers` gives for that key is the record's `author`.
4. The record holds nothing that looks like a secret.

A record that fails is left out of every state, brief, and history, and the reader lists it with the reason. A record that this machine wrote and has not published yet is used: it never left the machine.

### Fields every record has

| Field | Value |
|---|---|
| `schema` | `tug.<kind>/N` |
| `id` | As above |
| `at` | timestamp |
| `tool_version` | The version of the tool that wrote it |
| `task` | `tracker` (`jira` or `github-projects`) and `key`: a Jira key such as `SHOP-123`, or a GitHub issue as `owner/name#311` |
| `repo` | The app repo |
| `platform` | `ios` or `android` |
| `author` | login |
| `machine` | One line, at most 100 characters |

### Kinds

| Kind | Schema | Fields beside the common ones |
|---|---|---|
| Claim | `tug.claim/1` | None |
| Task event | `tug.task-event/1` | `branch`, `commit`, `session`, `surface`, `team_repo_revision`, `step`, `results`, `next_action`, `agent`; and `story` at the step `started`, `choice` at `choice-made`, `state` at `checkpoint` |
| Report | `tug.report/1`; `tug.report/22` for a pull request with check attempts (legacy `tug.report/2`); `tug.report/4` for analysis with ownership | `branch`, `commit`, `session`, `surface`, `team_repo_revision`, `report` (`checks`, `analysis`, `acceptance`, `qa-pack`, or `pull-request`), and the fields of that report |
| Question report | `tug.report/6` | Report position, session and team revision, `report` set to `question`, and a `question` object |
| Assumption report | `tug.report/10` | Report position, session, team revision, `report: assumption` and an `assumption` object |
| Decision with watched inputs | `tug.report/12` | Personal decision with a signed `proposal.watch` and a snapshot for approvals and rejections |
| Risk exception | `tug.report/14` | Personal decision with an `exception` in its proposal. Approvals also require `failure_hash`. |
| Decision report | `tug.report/8` | Report position, session and team revision, `report` set to `decision`, a `decision` object and an SSH `proof` |
| Session summary | `tug.session-summary/1` | `branch`, `commit`, `session`, `surface` (both required), `summary`, `files_touched`, `decisions`, `open_questions` |
| Handover note | `tug.handover/1` | `branch`, `commit`, `session`, `surface`, `reason`, `next_steps` |

- `branch` is `null` for a detached HEAD. `commit` is a revision.
- `session` and `surface` are both `null` for a record a person made in a terminal, or both set. `surface` is `claude-code`, `copilot-cli`, or `copilot-vscode`.
- Steps: `started`, `plan-saved`, `checks-run`, `analysis-done`, `acceptance-reported`, `checkpoint`, `choice-made`, `resumed`.
- A check result is `passed`, `failed`, `blocked`, or `untested`. The four stay distinct: blocked and untested are never shown as passed.
- The nested fields of events and reports are defined in `src/tugboat/records.py`.
- An analysis with ownership has `ownership.owners` and `ownership.reason`. Each owner row has `app`, `module` and `owner`. `module` is `null` for an app owner. If ownership is unavailable, `owners` is empty and `reason` gives the cause. Older readers skip the newer report schema.

### Assumptions and reassessment

Each assumption belongs to one tracker story and app repository. The opening report ID identifies the assumption.
The `add` event stores `statement`, `source`, `confidence`, `impact`, `verify`, `owner` and `work`.
The `assess` event stores `status`, `evidence` and `seen`. Each `seen` entry maps a reviewed ID to the SHA-256 digest of its record.
Both events store `action`, `id`, `watch` and `basis`. The input names in `watch` must match the keys in `basis`.
The opening defines the inputs for all later assessments. Concurrent assessments leave the assumption unverified until a new assessment covers both.
A changed input produces the derived status `outdated`. Reading records never writes an assessment.

A watched proposal uses the same [input names](../README.md#reassess-only-the-affected-work).
Only a proposal can refer to an assumption. Approvals and rejections carry a signed `basis`.
The basis stores states, dates through their selectors, commit IDs and digests. It omits tracker descriptions and criterion text.
The reader compares the signed snapshot with current local observations. An unknown input cannot establish approval.
The original decision schemas exclude watched proposals. Older readers skip the new schemas.

### Advisory question events

Each change adds one report. Older readers skip the higher report version and identify it as newer.
A question can precede a claim. Exclude these reports from workflow steps, check results, claims and handovers.
The reporting commit records context. Changing commits does not resolve questions.

The `question` object has `action`, `question_id` and `repos`.
The opening record ID identifies the question. Every later event has its own record ID.
The scope contains 1 to 50 distinct app repositories, including the reporting repository.

| Action | Additional fields | Effect |
|---|---|---|
| `open` | `text`, `owner`, `scope`, `reason` | Start an independent question. |
| `respond` | `answer` | Record the author's reported answer. |
| `summary` | Opening fields and a Boolean `conflict` | Carry an unresolved question across a checkpoint or handover. |

The owner field allows 120 characters. Other question text fields allow 500 characters each. All use one visible line.
Use the full tracker key, question ID and repository scope to match events.
Repeated delivery of one record has no additional effect. Distinct answers produce a conflict even if their timestamps differ.
Incomplete history or a missing question prevents a definitive answer. The summary author attests only to the summary.
No question event can approve work, change rules or replace a check.
All normal signature, secret, publication and six-month retention rules apply.

### Risk exceptions

The [exception workflow](../README.md#review-a-temporary-risk-exception) uses the decision policy and personal signatures.
One decision type owns each repository, rule and source combination. An exception route requires an explicit exception.
The team must adopt the applicable rule before enabling the route. Example rules cannot authorise exceptions.
Secret checks, permission checks and enforced path restrictions remain in force.
Update every client before enabling the optional policy field. Earlier clients can reject the extended policy and skip the new reports.

The proposal covers exactly one repository. Its conditions use the same commit.
The `exception` object requires `rule`, `source`, `report_id`, `commit`, `impact`, `mitigation`, `corrective_action`, `owner`, `review_on` and `expires`.
The opening supplies the scope. The proposal and each signer give their reasons.
A policy permits a named `check:NAME`, `analysis` or `acceptance`. The proposal identifies a named check, numbered finding or numbered criterion.
The approver signs the SHA-256 digest of the entire failed report in `failure_hash`.
The reader requires the same latest published report for the exact story, repository, commit and team revision.
Simultaneous results, missing evidence and incomplete history cannot establish acceptance.
Review and expiry dates use UTC. The review must precede expiry. The decision ceases to apply on the expiry date.
A replacement decision needs its own signatures. Technical results keep their original status.

### Personal decisions

The [decision commands](../README.md#confirm-a-decision) add independent reports for one question in one repository.
The signature covers the canonical JSON object with fields `team` and `record`.
`team` contains the lowercase host, owner and repository separated by slashes.
`record` contains the validated report without `proof`. The proof contains the OpenSSH signature.
Publication adds a separate signed Git commit. Both signatures must identify the report author.

Every decision contains an action, role, reason, proposal and SHA-256 digest of the opening record in `opening`.
`seen` maps prior reported answers and signed actions to their SHA-256 digests. It excludes summaries.
The proposal contains the tracker key, question ID, type, terms, reason, affected repositories and conditions.
Each signed condition specifies a repository, full commit ID, role, check name and required evidence.

| Action | Additional fields | Effect |
|---|---|---|
| `confirm` | `choice`, optional `via` | Approve, reject or object. A substitute must reference the exact referral ID. |
| `delegate` | `to` | Name one substitute from the source role. |
| `escalate` | `to` | Name the next role from the approved policy. |
| `defer` | `until` or `event` | Keep the review open until a future UTC date or a named event. |
| `withdraw` | `response` | Revoke the author's own response or referral for the same role and proposal. |
| `evidence` | `condition`, `check`, `report_id`, `report_hash` | Link a numbered condition to a published passing check and its report digest. |
| `resolve` | `choice` | Approve or reject after addressing the named history in `seen`. |

The reader checks the fetched policy, original question, account, role, repository and exact terms again.
A concurrent response that the resolution missed keeps the decision open.
An approval applies only when all required roles agree or the designated final role resolves the reviews.
All conditions in that repository must also hold. A failed, blocked or untested repeat check invalidates earlier passing evidence.
Incomplete history, stale authority or a missing signature cannot establish approval. A handover summary cannot renew approval.


## 11. What version 1 cannot hold for another reader

Version 1 was written for mobile app repos and for the three agent tools Tugboat supports. A Piper project meets these limits. Each needs a new contract version. [Version 2](team-repo-contract-v2-draft.md) removes them. The owner decided its design on 6 December 2026. It is not built yet.

| Limit in version 1 | Where | Effect on Piper |
|---|---|---|
| Platforms are `ios` and `android` only | `profile.json` `app_repos`, protected paths, estate, every record | A repo of another kind cannot be registered. Its records cannot be written. |
| Rule scopes are `company`, `ios`, and `android` only | `policies/` | A team can give a non-mobile repo company rules only. |
| Surfaces are `claude-code`, `copilot-cli`, and `copilot-vscode` only | `profile.json`, records | Codex cannot be named. A record from a Codex session cannot be written. |
| Every record belongs to a tracker story | `task` in every record | A Piper work item with no Jira or GitHub story cannot be recorded. |
| `tool_version` is a version of the writing tool, and no field names the tool | Every record | A reader cannot tell a Piper record from a Tugboat record. |
| `minimum_tool_version` is one version | `profile.json` | It cannot set a minimum for Piper and for Tugboat at once. |

The version 2 design, in short:

- A third platform, `general`, with the rule scope `policies/general/` and rule IDs `GEN-NNN`.
- `codex` as a surface.
- Tracker `none`, with a key the writer mints, for work with no story.
- A `tool` field in every record, beside `tool_version`.
- A minimum version for each tool in the profile.
- A `builder/` folder for Builder bundles, owned by Piper.
- Every reader checks the contract version before it applies anything.

## 12. History

| Version | Date | Change |
|---|---|---|
| 1 | 6 December 2026 | First written, from Tugboat 0.52.0. The format itself has been `tug.team-repo/1` since the first team repo. |
