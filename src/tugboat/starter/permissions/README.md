# Permissions

Tugboat uses two required files for agent settings and checks. A change here needs a pull request.

`hook-limits.md` explains the limits of those checks. Read it before you rely on them.

## Optional `decision-authority.json`

This policy identifies who can decide each type of question in each app repository.
Run `tug question review KEY ID --type TYPE` to see the roles and accounts from the last fetched team policy.
The command only shows a preview. A reported answer grants no approval.
The optional `confirmation` field defaults to `off`. Update all participants before enabling it.
Choose `ssh` for separate signatures with registered team keys.
Only a person runs `tug question confirm`, `evidence`, `resolve`, `delegate`, `escalate`, `defer` or `withdraw` in a terminal.
A substitute can review the named proposal only after the authorised reviewer publishes a delegation.

### Risk exceptions

Teams can add `exceptions` to a decision rule. Each entry names an adopted engineering rule and a specific evidence source.
Omitting this list permits no exceptions. Update all clients before adding this field.
Accepting a risk requires personal confirmation for the exact commit and failure. The technical result stays unchanged.

## `protected-paths.json`

Files the agent must not edit without asking. Each entry has:

| Field | Meaning |
|---|---|
| `pattern` | A path pattern inside an app repo. `*` matches within one folder name, `**` matches any number of folders. |
| `platform` | `ios`, `android`, or `any` |
| `reason` | Why the path is protected. The developer sees this text. |

Tugboat always protects its own generated files as well. They are not listed here.

At every sync Tugboat compiles this list for each app repo: the entries for `any` and for the repo's own platform.
Claude Code gets a rule that makes it ask the developer before it edits a protected file. Every agent tool gets the list in its instruction file, and `tug protected <path>` answers for one path.
A new entry is in force after the next sync. Nothing is committed in the app repo.

## `ai-tools.json`

The register of approved AI tools. It has three groups:

| Group | Holds |
|---|---|
| `agent_tools` | The agent tools the team works with, such as Claude Code |
| `models` | The models the team may use |
| `mcp_servers` | The MCP servers an agent tool may be connected to |

**One rule for all three groups.** A group with entries is the whole list: anything else in that group is not approved. An empty group, `[]`, means the team has not made that list yet, so nothing in it is ruled out. The starter leaves `models` empty for that reason.

Each entry has an `id`, a `name`, and an optional `note`.

An MCP server entry also says how the server is recognised on a developer's machine:

| Field | Meaning | Example |
|---|---|---|
| `hosts` | For a remote server: the host names of its address | `["api.githubcopilot.com"]` |
| `commands` | For a server that runs on the machine: the program, or the package it runs. A version after the name is ignored. | `["figma-developer-mcp"]` |

The name a developer gives a server in their own settings does not count. Anyone can call any server "github".

```json
{
  "schema": "tug.ai-tools/1",
  "agent_tools": [{"id": "claude-code", "name": "Claude Code"}],
  "models": [],
  "mcp_servers": [
    {"id": "github", "name": "GitHub MCP server", "hosts": ["api.githubcopilot.com"]}
  ]
}
```

The agent is given this list at the start of each session and is told not to add or suggest anything that is not on it. The setup check, which is not built yet, will report an MCP server that is configured on a machine and is not on the list.

Adding a tool, a model, or a server is a pull request in this repo that a person approves.

### Request approval for a coding tool

Hook trust and successful sync do not grant team approval.
Run `tug setup --check` in the app checkout to see the last synced approval status.
Each tool has its own ID. Approval for Copilot CLI does not cover Copilot in VS Code.

| Tool | Setup command |
|---|---|
| Claude Code | `tug setup claude-code` |
| GitHub Copilot CLI | `tug setup copilot-cli` |
| GitHub Copilot in VS Code | `tug setup copilot-vscode` |
| Codex | `tug setup codex` |

1. Run the setup command for your tool.
2. If the team excludes it, type `request`.
3. Review the change before confirming the pull request.
4. After merge, run `tug sync`.
5. Run the setup command again.

### Approve Codex for project bootstrap manually

To approve Codex as a team tool, append `{"id":"codex","name":"Codex"}` to `agent_tools` in `permissions/ai-tools.json`.
Preserve other entries. Check the model list and AI use policy separately.
Run `tug team check .` at the team repository root. Submit a pull request for review.
After merge, run `tug sync` in the app checkout. Check `tug setup codex --check`.
Open a new Codex chat and type **Bootstrap the project**.
