# Route findings to an owner

`tug bootstrap classify` recommends a resource type, an owning layer and a reviewer for each finding.
It works offline and uses no model. It never writes guidance, creates a repository or changes Tugboat Core.

## Classify a completed run

1. Complete a [Bootstrap scan](bootstrap.md).
2. Run `tug bootstrap classify RUN` with the run ID.
3. Check the cited source and contrary evidence for each finding.
4. Save your choice for one finding.

~~~sh
tug bootstrap classify RUN --finding KEY --choice accept --rationale 'Checked with the cart owner.'
~~~

Use `accept`, `decline`, `defer` or `investigate`. Choices stay in private storage under `TUG_HOME/bootstrap/`.
An accepted choice records your view only. Use [proposal review](proposals.md) for approval.
Add `--json` for `tug.finding-routes/1` output.

To decide many findings at once, use the [review page](assessment-report.md).

## Read a recommendation

Type and layer are separate answers. So are inheritance, adoption and enforcement.

| Answer | How Tugboat decides |
| --- | --- |
| Type | What the finding describes, such as a behaviour, choice, command or procedure |
| Layer | Documented authority first, then the affected applications |
| Action | A match by stable ID, then by content: reuse, extend, update, keep separate or ask an owner |
| Reviewer | An account that the Team policy lists for that file, otherwise the owner |
| Inheritance | `mandatory` only for a rule or requirement with a verified document. An owner must confirm it |

Adoption stays `proposed` and enforcement stays `advisory`. A frequent practice cannot change either one.
A similar name appears as a lead. It never changes the action.

| Status | Meaning |
| --- | --- |
| `ready` | No open question |
| `needs review` | The type, scope or evidence is uncertain. The output says why |
| `deferred` | The recommended layer is not connected. Keep the recommendation for later |
| `blocked` | A conflict names two sources, or the finding depends on one that is blocked |
| `duplicate` | Another finding already proposes the same value |
| `separate policy` | Protected paths, signers, AI tools and authority keep their own review |

A note or decision for another application never counts as a match for this one. An ID that it already uses is a conflict.
Four Core skills accept only references to adopted rules: `tug-analyse-code`, `tug-acceptance-report`, `tug-checkpoint` and `tug-post-comment`.
Replacement text for one of them is a conflict. Propose a rule or use a new skill name.

A conflict blocks only the findings that refer to it. Decline one of two conflicting findings to release the other.
A conflict with a mandatory parent stays until its owner changes the parent.

A traditional Team has no Project layer. Findings about one application go to the Team repository, limited to that application.
Build commands stay in the application's `tugboat-checks.json`.

## Correct a recommendation

Add `--type`, `--layer`, `--owner` or `--destination` to an `accept`, `defer` or `investigate` choice.

~~~sh
tug bootstrap classify RUN --finding KEY --choice accept --rationale 'Shared by both apps.' --layer team --owner OWNER
~~~

Tugboat runs every check again. It refuses Core, files that no reader would load, and unresolved conflicts.
If you exported the finding, the correction updates that private proposal and removes its approval.
Use `--store PATH` if you exported to another store.

Choices survive a rerun while the finding, its cited files and its closest resources stay the same.
After a change, the output asks you to review the finding again.

## Classify findings from documents

A scan reports patterns and possible traps. Supply other findings, such as commands or obligations, in a file.
Run `tug bootstrap classify --findings findings.json`. Add a run ID to compare both together.
Shared layered installations support this file input too.

~~~json
{
  "schema": "tug.findings/1",
  "findings": [
    {
      "key": "privacy-consent",
      "title": "Consent before analytics",
      "observation": "Analytics waits for recorded consent.",
      "forms": ["constraint"],
      "evidence": [{"kind": "document", "path": "docs/privacy.md", "revision": "COMMIT", "sha256": "DIGEST"}],
      "authority": {"scope": "organisation", "owner": "privacy-office", "document": "docs/privacy.md"}
    }
  ]
}
~~~

Replace COMMIT with the full commit ID and DIGEST with the SHA-256 digest of that committed file.
Tugboat compares the digest with the file at that commit and at `HEAD`. A mismatch lowers confidence.

| Optional field | Use |
| --- | --- |
| `forms` | `behaviour`, `practice`, `choice`, `constraint`, `check`, `command`, `role` or `procedure`. For access: `protected-path`, `ai-tools`, `signer` or `authority` |
| `target` | A stable ID, such as `command:test` or `rule:IOS-001` |
| `command`, `enabled`, `tools` | The proposed value for a command, requirement or agent target |
| `content` | Proposed text, compared with existing content |
| `apps`, `paths`, `platform` | The affected scope. `apps` defaults to this application |
| `contrary` | Short descriptions of evidence against the finding |
| `references` | Findings or resources that this one depends on, such as `command:lint` |
| `authority`, `owner` | A documented obligation and its owner, or a known owner |

The file cannot request adoption, enforcement or mandatory inheritance.

## Check the behaviour offline

Run `PYTHONPATH=src:tests uv run python -m unittest test_bootstrap_classify` from the Tugboat repository.
The [labelled findings](../tests/finding-routes.json) list the expected answer for each case.
