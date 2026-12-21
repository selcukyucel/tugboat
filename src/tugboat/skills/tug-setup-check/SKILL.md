---
name: tug-setup-check
description: Checks from inside this session that Tugboat really works in this agent tool. Checks hooks, tracker permissions, search and GitHub access. Discovers custom fields during setup or on request. Use it when the developer asks to check the setup, after `tug init`, or when no Tugboat sync report appeared at the start of a session.
---

# Check the setup from inside this session

`tug doctor` reads files, so it knows what is configured on disk. It cannot see whether this agent tool really runs Tugboat's hooks. An agent tool can skip them and show no error: Copilot CLI does in a folder it does not trust, and VS Code does in a workspace it does not trust.

This skill finds out, from inside the session. You report what you see. You repair nothing.

For a field discovery request, use only the field discovery section.
For tracker diagnostics, use only the tracker diagnostics section.

## Steps

1. **Name the agent tool you are running in.** Use exactly one of these names:

   | You are | Name |
   |---|---|
   | Claude Code | `claude-code` |
   | GitHub Copilot CLI, in a terminal | `copilot-cli` |
   | GitHub Copilot in VS Code | `copilot-vscode` |
   | Codex with the optional full hooks | `codex` |

   For Codex, check `tug codex status` first. Sync-only mode has no command check or compaction hook.
   Run `tug setup <tool> --check` with the name from the table. Report team approval separately from hook checks.
   Report tracker confirmation separately. A successful read or hook check cannot verify a posting account.
   Use `tug-post-comment` for manual drafts only.
   If the team excludes this tool, show the setup command and explain how to type `request` in Terminal.
   Only the developer can confirm the request. Never submit it from this check.
   If the full hooks need review, ask the developer to check `/hooks` in Codex CLI.
   Never trust a hook on the developer's behalf.

   If you cannot tell, ask the developer.

2. **Try the tracker connection.** Run `tug profile show` and read the line "Tracker". Then read one thing through the connection of this agent tool: for Jira, one issue from the configured Jira projects through the Atlassian connection; for GitHub Projects, any one issue of this repo through the GitHub connection. Read only. Change nothing.

   | What happened | Result |
   |---|---|
   | The connection returned the item | `ok` |
   | The connection exists and gave an error, or asked for a sign-in | `failed` |
   | This session has no such connection, or you did not try | `none` |

3. **Try the GitHub connection** the same way: read one thing about this repo, such as its open pull requests, through the GitHub connection of this agent tool. Not through `git`, and not through the `gh` command: those are not the connection. The result is `ok`, `failed`, or `none`, as above. When the tracker is GitHub Projects, steps 2 and 3 use the same connection. The results can still differ: a sign-in can be allowed to read issues and not pull requests. Report each as you saw it.

4. **Run the check with your shell tool**, as one command of its own:

   ```sh
   tug doctor observe --surface <name> --tracker <result> --github <result>
   ```

   It must go through your shell tool. That is the point: when this agent tool runs Tugboat's hooks, the hook before that tool call leaves a mark, and the command looks for it. Do not ask the developer to type it.

5. **Run `tug doctor`** and read its two parts: "On disk" and "Observed in a session".

6. Run the tracker diagnostics below for a configured tracker.

7. **Tell the developer** what the commands printed, starting with anything that failed and the repair each line names. Give the lines as they are. Do not change a setting, trust a folder, or install anything yourself.

## What the results mean

- **"Hooks: NOT RUNNING"** means that in this agent tool nothing syncs at the start of a session and no action is checked, although the files are in place. The line names the usual cause and the repair. The developer makes that change, and you run this skill again in a new session.
- **A connection that is `failed` or `none`** does not stop the work. Without the tracker connection you cannot read a story or its acceptance criteria yourself: the developer pastes them.
- A result is kept for this agent tool only. Each agent tool the team uses needs its own run.

## Field discovery

1. Run `tug profile show`.
2. Use the configured connection to read field metadata for one configured Jira project or GitHub issue repository.
3. Run `tug stories fields` with metadata on standard input.

```json
{"tracker":"jira","scope":"SHOP","complete":true,"fields":[
 {"id":"customfield_10042","name":"Acceptance Criteria"},
 {"id":"customfield_10020","name":"Team cycle","schema":"com.pyxis.greenhopper.jira:gh-sprint"},
 {"id":"customfield_10016","name":"Story point estimate"}]}
```

4. Show ambiguous names and missing fields. Use stable IDs to distinguish candidates.
5. Use `tug-criteria-source` when the developer requests an acceptance field change.

For GitHub, use `github-projects` and a configured `owner/repository` scope. Use project field IDs.
Use the custom field schema identifier when available. Send no issue values, credentials or other data.
Use `complete: false` for partial lists. Suggestions do not change the project profile.

## Tracker diagnostics

1. Run `tug profile show`.
2. Verify the signed-in account through the configured tracker connection.
3. Check issue access in each configured project or repository. For unrestricted Jira, test only the relevant projects.
4. Test a read-only issue search in each scope. For Jira, run `tug stories jql --project SHOP` with the configured project key. Use its exact query.
5. Run field discovery for each accessible scope. Reuse the same metadata for the diagnostics.
6. Run `tug doctor tracker` with the results on standard input.

```json
{"tracker":"jira","connection":"ok","scopes":[
 {"scope":"SHOP","access":"ok","search":"ok","fields_access":"ok","complete":true,
  "fields":[{"id":"customfield_10042","name":"Acceptance Criteria"}]}]}
```

7. Report failures and unverified checks separately. Show the suggested remedies.

Use `ok` only for a successful operation, `denied` for an explicit permission denial, `failed` for other errors and `unknown` for untested access.
An empty search can verify the search operation. It cannot establish issue access.
Omit `fields` and `complete` when field access is unavailable. Supply an empty scope list if the connection fails.
Use only the configured connections. Never request more permissions, post a comment or modify an issue to test access.
