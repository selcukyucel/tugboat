# Host observation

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

2. For hooks alone, skip connection probes. Use `none` for both answers and label them unverified.
   For a full check, run `tug profile show --read-only`. Read one issue in a configured scope through the tracker connection.
   Record `ok` for a successful read, `failed` for an error or sign-in prompt, or `none` for no probe.
3. For a full check, read one pull request list for this configured repository through the host's GitHub connection.
   Use the same result codes. Never substitute Git or the GitHub CLI.
   The results can still differ: a sign-in can be allowed to read issues and not pull requests.

4. **Run the check with your shell tool**, as one command of its own:

   ```sh
   tug doctor observe --surface <name> --tracker <result> --github <result>
   ```

   It must go through your shell tool. That is the point: when this agent tool runs Tugboat's hooks, the hook before that tool call leaves a mark, and the command looks for it. Do not ask the developer to type it.

5. **Run `tug doctor`** and read its two parts: "On disk" and "Observed in a session".

6. **Tell the developer** what the commands printed, starting with anything that failed and the repair each line names. Give the lines as they are. Do not change a setting, trust a folder, or install anything yourself.

# What the results mean

- For a supported hook, **"Hooks: NOT RUNNING"** means that in this agent tool nothing syncs at the start of a session and no action is checked, although the files are in place. The line names the usual cause and the repair. The developer makes that change, and you run this skill again in a new session.
- **A connection that is `failed` or `none`** does not stop the work. Without the tracker connection you cannot read a story or its acceptance criteria yourself: the developer pastes them.
- A result is kept for this agent tool only. Each agent tool the team uses needs its own run.
