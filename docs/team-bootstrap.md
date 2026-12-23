# Compare one feature across applications

Use `tug bootstrap team` in Terminal to prepare a new layered Team.
This command reads local commits and installed guidance.
It does not fetch repositories, run application code, use a model or install guidance.
It creates private proposals for separate owner review.

## Prepare a comparison

1. Save the following example as `~/checkout.json` outside the selected repositories.
2. Replace the example repositories, checkout paths, scopes and owners.
3. Set each `match` list to the exact phrases that identify one behaviour in your code or tests.
4. Set each `intent` to an exact phrase from the product brief.
5. Write the proposed guidance in `content`.
6. Check which evidence the Team can read.
7. Set `shared` to `true` only for sources that allow Team citations.

```json
{
  "schema": "tug.team-bootstrap/1",
  "team": "checkout",
  "owner": "checkout-lead",
  "max_bytes": 2000000,
  "apps": [
    {
      "repo": "acme/shop-ios", "checkout": "~/work/shop-ios",
      "platform": "ios", "owner": "ios-lead",
      "scope": "Sources", "modules": ["Sources/Cart"], "note_paths": ["Sources/Cart/**"]
    },
    {
      "repo": "acme/shop-android", "checkout": "~/work/shop-android",
      "platform": "android", "owner": "android-lead",
      "scope": "app/cart", "note_paths": ["app/cart/**"]
    },
    {
      "repo": "acme/shop-web", "checkout": "~/work/shop-web",
      "platform": "general", "owner": "web-lead",
      "scope": "src/cart", "note_paths": ["src/cart/**"]
    }
  ],
  "brief": {
    "repo": "acme/product", "checkout": "~/work/product",
    "owner": "product-lead", "file": "Checkout.md", "shared": true
  },
  "topics": [
    {
      "key": "pricing", "title": "Checkout totals", "target": "knowledge:pricing",
      "variants": {
        "server": {
          "match": ["server.total", "quote.grandTotal"],
          "intent": "The server owns pricing.",
          "content": "Display the total returned by the pricing service."
        },
        "local": {
          "match": ["calculateLocalPrice("],
          "content": "Check when the application calculates a total locally."
        }
      }
    },
    {
      "key": "delivery", "title": "Delivery cut-off", "target": "rule:COM-810",
      "variants": {
        "early": {
          "match": ["cutoff = 16"], "intent": "Orders close at 16 UTC.",
          "content": "Use 16 UTC as the delivery cut-off."
        },
        "late": {
          "match": ["cutoff = 17"], "content": "Use 17 UTC as the delivery cut-off."
        }
      }
    },
    {
      "key": "screen", "title": "Review a cart screen", "target": "skill:cart-screen",
      "project": "acme/shop-ios",
      "variants": {
        "swiftui": {
          "match": ["import SwiftUI"], "content": "Check the SwiftUI preview for an empty cart."
        }
      }
    }
  ]
}
```

The Git remote must identify the selected repository. The scan uses the local `HEAD` commit.
Use `general` for web applications. The optional `scope` selects a tracked file or directory.
The optional `modules` list selects Bootstrap directory groups within that scope.
Team knowledge notes identify each participating repository and its `note_paths`. These paths default to `["**"]`.
Keep restricted paths out of these fields, titles, owners and proposed text.

Use separate topics for terminology, API contracts, pricing, time zones, dependencies, incident lessons, architecture decisions, ownership and tests.
For example, match an endpoint name, a dependency import or a regression test name.
Tugboat records the first literal match per variant and file.
The scanner skips common line and block comments in application code.
It retains quoted strings, including API paths. It searches the product brief as text.
Language-specific syntax can affect these checks.
A match cannot establish runtime behaviour, intentional differences or defects. Review each cited line.
Only the brief supplies product intent. Omit `brief` and `intent` for an observation-only comparison.

The comparison accepts 2 to 16 applications, 50 topics and 128 terms, including variant names.
The maximum workload is 2,000 files and 16 MiB. Each file must fit the Bootstrap limit of 192 KiB.
Set `max_bytes` to reduce the total. Use a narrower scope if the preview exceeds the budget.

## Review the evidence

1. Run `tug bootstrap team ~/checkout.json`.
2. Check each source, revision, owner, citation audience, exclusion and workload.
3. Replace `PLAN` with the printed value in the following command.
4. Run `tug bootstrap team ~/checkout.json --confirm PLAN` only if you can authorise these inputs.
5. Inspect the observations, intent, conflicts and proposed changes.

Add `--limit 1` to pause after one new repository. Repeat the confirmed command to resume.
Tugboat saves private checkpoints under `TUG_HOME/bootstrap/`.
Changed commits, guidance or exclusions require a fresh preview.
A new commit keeps decisions for unchanged evidence, guidance and coverage.
A change to a cited file reopens the affected findings.
An unchanged file can retain its original citation while that commit remains in the selected history.
If the citation changes, review the new diff before saving the proposal.
A missing source leaves partial coverage. Tugboat withholds proposals that depend on incomplete evidence.

The following options extend the confirmed command. Replace `FINDING` with the value beside an open conflict.
Use `--resolve FINDING=early --reason "Product confirmed the brief"` to record an evidence-backed choice.
Use `--delegate FINDING=shipping --reason "Check summer hours"` to leave the question open for another owner.
Delegation records a private assignment. It sends no message.
A changed finding requires another decision.

## Review each destination

A Team proposal needs observations in every selected application and at least one accessible citation.
Team links use only sources marked `shared`. The offline scan cannot verify another person's remote access.
A single application match stays in Project. Set `project` to limit a topic explicitly.
A Team rule needs matching product intent. It starts as an advisory example.
Use `agent:checkout-reviewer` for a domain reviewer with Read, Grep and Glob.
Use `skill:check-totals` for a procedure. Referenced rules must already be adopted and accessible.

When applications have an Organisation, use the same approved Organisation revision in each application.
Add `"parent_owner": "governance"` at the top level.
The Team manifest retains that parent. A mandatory target such as `requirement:security-review` produces an exception request for the parent owner.
The parent requirement remains in force. Existing Team installations require a separate update workflow.

1. Check the diff for each destination and owner.
2. Append `--propose TOKEN` to the confirmed command for each proposal you reviewed.
3. Run the command to save the selected changes in separate private folders.
4. Repeat the same command after a failure.

Tugboat preserves completed proposals and refuses to overwrite edits.
Each Team folder contains a layer manifest and the selected files. Project folders contain only Project resources.
The command creates no Git branches or pull requests. Review the files before a separate repository change.
Attaching a layered Team does not enable signed publishing.
Team policy, coding tool approval and local hook trust remain separate.

## Submit each proposal

Tugboat creates no branch or pull request here. Submit each saved folder as its own pull request.

A proposed rule has `status: example` and applies nowhere. When its owner agrees, set `status: adopted`
in that pull request. The command names any compared application that does it differently. Check those first.
Knowledge notes, skills and agents apply as soon as an application locks the merged revision.

### Prepare a new Team repository

1. Create an empty Team repository with a first commit on `main`, then clone it.
2. On a branch, add `policies/ai-use.md` with `status: adopted` and the headings in the
   [team contract](team-repo-contract.md).
3. Add `permissions/ai-tools.json` with the coding tools you approve. Codex needs its own entry.
4. Commit, push and open a pull request.

Without an adopted AI use policy, coding tools cannot run discovery in connected applications.

### A Team proposal

Repeat these steps for each Team proposal folder.

1. Create a branch from `main`.
2. Copy the files of that one folder into it.
3. Commit, push and open a pull request for the owner shown.

Every folder holds the same manifest, so the pull requests can merge in any order.

### A Project proposal

1. Create a branch in the application that the proposal names.
2. Copy the `.tugboat` folder of the proposal into it.
3. If the application has no Project, run `tug layer new project --id NAME --preview`, then repeat with `--yes`.
4. For an installed application, run `tug lock update`. Review the lock, then run `tug sync --offline`.
5. Commit and open a pull request for the owner shown.

### An exception request

Send the `requests` file to the Organisation owner shown. The parent requirement stays in force until they change it.

After a merge, an administrator [approves the commit](layered-setup.md) for each application.
