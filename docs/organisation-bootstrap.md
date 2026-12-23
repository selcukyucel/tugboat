# Build Organisation guidance from existing standards

`tug bootstrap organisation` compares the sources you select and proposes small changes to an Organisation layer.
It reads local commits, uses no model and activates nothing.

A practice that several teams share is evidence. It is not a decision.
Only a decision quoted from a document that the approved authority names can become mandatory.

## Before you start

1. Create the layer with `tug layer new organisation ../standards --id acme --preview`, then `--yes`.
2. Commit the files and push them to `main`.
3. Clone the application and document repositories that you want to include, and check that you may read them.
4. Fetch each document repository. Documents are read from the default branch of `origin`, never from local commits.

## Write the input file

Save it outside every selected checkout, for example as `~/organisation.json`.

```json
{
  "schema": "tug.organisation-bootstrap/1",
  "organisation": "acme",
  "owner": "engineering-lead",
  "target": "~/work/standards",
  "apps": [
    {"repo": "acme/shop-ios", "checkout": "~/work/shop-ios", "platform": "ios",
     "owner": "ios-lead", "team": "shop", "product": "checkout", "scope": "Sources"},
    {"repo": "acme/pay-web", "checkout": "~/work/pay-web", "platform": "general",
     "owner": "web-lead", "team": "payments"}
  ],
  "documents": [
    {"key": "privacy", "repo": "acme/legal", "checkout": "~/work/legal",
     "file": "policies/privacy.md", "owner": "privacy-office"}
  ],
  "areas": {"privacy": "privacy-office", "technology": "platform-lead"},
  "proposers": ["your-github-login"],
  "consumers": ["acme/legacy-billing"],
  "topics": [
    {
      "key": "logging", "title": "Structured logging", "area": "technology", "target": "rule:COM-001",
      "variants": {"structured": {"match": ["Logger("], "content": "Use the structured logger."}}
    },
    {
      "key": "consent", "title": "Consent before analytics", "area": "privacy", "target": "rule:COM-002",
      "enforcement": "required",
      "variants": {"consent": {"match": ["recordConsent("], "content": "Record consent before any analytics call."}},
      "decision": {"document": "privacy", "quote": "Record consent before analytics.",
                   "variant": "consent", "inheritance": "mandatory"}
    }
  ]
}
```

| Field | Use |
| --- | --- |
| `apps` | 1 to 16 applications to sample. Add `shared: true` only if Organisation readers may see its citations |
| `documents` | Up to 30 committed files. They stay private unless `shared` is `true` |
| `areas` | Who you say owns each decision. It grants nothing until the authority merges |
| `proposers` | GitHub logins that may submit. The approved file replaces this list |
| `topics` | What to compare. Each `target` is one resource, and each `variant` is one way teams do it |
| `consumers` | Other applications you know about. Their effect is reported as unknown |
| `interview` | A saved `tug bootstrap interview --scope organisation`. Its answers are shown, not used as decisions |

Areas are `architecture`, `technology`, `ai-use`, `ai-tools`, `security`, `privacy`, `obligation`, `review` and `ownership`.

## Run the assessment

1. Run `tug bootstrap organisation ~/organisation.json`. Check the sources and exclusions.
2. Repeat with the printed `--confirm TOKEN`.
3. Read the groups: confirmed standards, observed patterns, exceptions, conflicts, missing decisions and items outside Tugboat.
4. Read each proposed diff and the impact on your applications.

Add `--limit 1` to pause after one application. Repeat the command to resume.
A new commit in any selected source needs a new preview.

## Agree the authority first

The file `organisation-authority.json` on `main` of the Organisation says who owns each area,
which documents are authoritative and who may propose. Your input file cannot grant any of this.

1. Submit the **Decision authority** proposal with `--submit TOKEN`.
2. Ask the owners to check and merge it. In GitHub, protect `main` and require their review.
3. Fetch the Organisation checkout and run the assessment again.

A private document is listed as a SHA-256 digest of `owner/repository:path`. The terminal shows which is which.

## What can be proposed

| Target | Needs a confirmed decision | Without one |
| --- | --- | --- |
| `rule:ID` | Adopted, with your inheritance and enforcement | Inactive example, if the area has an approved owner |
| `decision:DEC-0001` | Accepted | Proposed, if the area has an approved owner |
| `skill:name`, `agent:name` | Yes. Agents get Read, Grep and Glob only | Not proposed |
| `requirement:security-review` | Yes | Not proposed |
| `policy:ai-use`, `policy:ai-tools`, `policy:protected-paths`, `policy:security-review` | Yes | Not proposed |
| Anything else, such as `external:branch-protection` | Reported only. Enforce it where it already lives | |

For `policy:ai-tools` give `tools`. For `policy:protected-paths` give `paths` with `pattern` and `reason`.
For `policy:security-review` give `paths` and optionally `always`. For `policy:ai-use` give the page as `content`,
with the headings `## Data that must never enter a prompt`, `## Accounts` and `## Accountability`.

Decision authority, shared guidance, and access and protection are three separate proposals.
An adopted resource is never replaced. An inactive draft can be replaced by a confirmed decision.

## Check the impact

Tugboat resolves the proposed layer with each selected application's installed Team and Project.
It reports newly blocked coding tools, newly mandatory items, overridden defaults, newly protected files,
configurations that would no longer lock, and older pins that would be refused.

An application cannot use coding tools for discovery while any shared source lacks an adopted AI use policy.
Decide that policy before you connect applications to the Organisation.

## Submit and follow a proposal

1. Run the confirmed command with `--submit TOKEN`. You need `gh`, signed in as an approved proposer.
2. Ask the Organisation owner to review the pull request. Tugboat never merges it.
3. Run `tug bootstrap organisation ~/organisation.json --status` to see what happened.

Use `--propose TOKEN` instead to save a local patch with a review note and send nothing.
Submitting pushes one new branch from the reviewed `main`. Your checkout does not change.
It stops if a source changed, `main` moved, or you are not an approved proposer.
A rejected change is not submitted again unchanged.

| Status | Meaning |
| --- | --- |
| Proposed | A branch or pull request waits for review |
| Merged | It is on `main` of the Organisation. No application uses it yet |
| Trusted | An administrator approved that commit in the application's trust file |
| Pinned | The application's lock uses it |

After a merge, an administrator [approves the commit](layered-setup.md) for each application,
and each application previews and applies its new lock. To roll back, revert the merge through a pull request,
then approve the revert and refresh the locks that moved.

## Privacy

Pull requests and layer files carry links only for sources marked `shared`.
Private applications appear as counts, and private documents as a digest and an owner.
The wording and titles you write are published as written, so check them.

## Check the behaviour offline

Run `uv run python -m unittest discover -s tests -p test_organisation_bootstrap.py` from the Tugboat repository.
