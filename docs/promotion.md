# Share a resource without losing local guidance

Use this offline procedure for an existing Team or Organisation layer.
A pin identifies the exact shared commit in an application lock.
A proposal is a private patch for one repository.
It cannot approve a commit, change the application lock or install files.

## Select the resource

1. Save the example as `~/promotion.json` outside the selected checkouts.
2. Replace the repository names, checkout paths, owners and evidence.
3. Set `source` to the application that has the version you want to share.
4. Set `shared` to `true` there only if the destination can receive the entire resource.
5. List the other known applications that use this parent.
6. List known applications without a checkout in `unknown`.

```json
{
  "schema": "tug.promotion/1",
  "destination": "team",
  "url": "https://github.com/acme/checkout",
  "owner": "checkout-lead",
  "target": "skill:cart",
  "source": "acme/shop-ios",
  "apps": [
    {
      "repo": "acme/shop-ios", "checkout": "~/work/shop-ios",
      "owner": "ios-lead", "shared": true,
      "evidence": "Cart regression test covers server totals"
    },
    {
      "repo": "acme/shop-android", "checkout": "~/work/shop-android",
      "owner": "android-lead", "history": "Product approved server totals in DEC-0021"
    },
    {
      "repo": "acme/web", "checkout": "~/work/web",
      "owner": "web-lead", "exception": "Regional totals use a separate service"
    }
  ],
  "unknown": ["acme/legacy"]
}
```

For Team to Organisation, set `destination` to `organisation`.
Use the Organisation URL and owner. Add `"team_owner": "checkout-lead"` to each application entry.
The source application selects its pinned Team resource. Team cleanup requires a declared Organisation parent.
Cleanup waits for each affected application to trust the Organisation resource.
An application outside the resource's platform scope keeps its existing pin.

Select up to 16 installed applications with committed configuration and locks.
Each application needs its own valid trust file and local Git objects.
A selected checkout that fails verification blocks the review.
Tugboat cannot discover all consumers offline. Always check the unknown audience with the destination owner.

The target can be a skill, read-only agent, rule, decision or repository-specific knowledge note.
Use `"compare": "skill:check-cart"` to compare a different ID in another application.
Different IDs remain separate. Equivalent definitions can share the parent version.
A compatible local override can keep a platform exception. Project path triggers stay local.
Skills with extra files and notes with separate evidence controls need independent review.
Core, tool grants, commands and manifest requirements stay outside this procedure.

## Review each stage

1. Run `tug bootstrap promote ~/promotion.json`.
2. Check the source revision, prior decisions, evidence, differences, exceptions and affected applications.
3. Confirm the destination scope with its owner.
4. Replace `TOKEN` with the displayed review token.
5. Run `tug bootstrap promote ~/promotion.json --propose TOKEN` to save the reviewed destination patch.
6. Submit that patch through the destination repository's normal review process.
7. Wait for independent approval of the merged revision in each application's trusted sources.
8. Run `tug bootstrap promote ~/promotion.json` again.
9. Review each Team cleanup patch before updating any dependent application.
10. Repeat the review after the approved Team revision becomes available.
11. Save each application patch with its own `--propose TOKEN`.

An existing equivalent destination needs a scope review only. That review creates no destination patch.
Use `--decline TOKEN --reason "Keep the current scope"` to record a refusal.
A refusal leaves the original in place. Changed evidence or a new revision requires a fresh review.
Owner names, evidence labels and history in the selection file describe the review. They grant no authority.

Tugboat saves the review history and patches under `TUG_HOME/bootstrap/`.
It checks each application against its locked configuration and current restrictions.
It checks both the original pin and the proposed combination of sources.
A stricter current policy can block an old pin. Stop if verification fails.

## Apply one reviewed patch

1. Open a clean review branch in the repository named on the patch.
2. Run `git rev-parse HEAD`.
3. Compare the result with the printed base commit.
4. Stop if the commits differ.
5. Replace `PATCH` with the printed path to `change.patch`.
6. Run `git apply --check --index "PATCH"`.
7. Run `git apply --index "PATCH"`.
8. Review the staged change with `git diff --cached`.
9. For an application, run `tug lock frozen`.
10. Run `tug sync --offline` in that application.
11. Check the effective configuration with `tug explain`.
12. Keep the lock and any local removal in the same commit.

For the example, run `tug context --intent cart --manifest` to check the selected skill.
Approved Codex installations use `.agents/skills`. Claude Code and both GitHub Copilot hosts share `.claude/skills`.
The preview reports host restrictions and installation paths. It cannot prove that a host loaded the files.
Team policy, host approval and local hook trust remain separate.

## Resume or roll back

After a failure, rerun the preview. Retry the unfinished token if it still matches.
The preview checks the saved patch against the reviewed change.
If verification fails, keep your edits separate and review the difference before applying any patch.
If the proposal folder is missing, repeat the printed `--propose` command to restore it.
Rolling back the source application preserves pending proposals for unchanged applications.
An application can retain its original files and valid pin during a partial rollout.

1. Reverse application changes first on a clean review branch.
2. Run `git apply --check --index -R "PATCH"` for the matching application patch.
3. Run `git apply --index -R "PATCH"`.
4. Run `tug lock frozen` before committing the rollback.
5. Stop if current restrictions prevent the previous configuration.
6. Run `tug sync --offline` after verification passes.
7. Restore any removed Team resource through Team review.
8. Check all remaining pins and unknown consumers before reverting a destination change.

Keep the shared version available while any consumer needs it.
