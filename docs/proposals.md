# Review proposals without adopting observations

A finding describes current practice. A proposal describes a possible change. An accountable owner decides whether to approve that change.
Frequency does not establish policy. Record contradicting examples and incomplete coverage separately from the proposed text.

The shared review store never enters active configuration. Approval, publication, and application adoption have separate states.

## Configure trusted review authority

The approved Team branch must contain permissions/proposal-review.json. A local file or unmerged edit cannot grant authority.
The application must already be registered with that Team repository.

~~~json
{
  "schema": 1,
  "apps": {
    "acme/shop-ios": {
      "owners": {"OWNER": ["instructions/example.md"]},
      "mandatory": {}
    }
  }
}
~~~

Replace acme/shop-ios with the registered application name. Replace OWNER with the accountable owner's account in the approved signers file.
Owners receive authority only for the exact destinations listed. The mandatory map contains destination paths and required content digests.
Use proposal_review.digest(content) to calculate each mandatory content digest. The value includes canonical JSON string encoding.
A digest-only parent is required and mandatory. An object with content and enforcement fields can distinguish advisory enforcement from mandatory inheritance.
A child cannot retire a mandatory parent, change its content, or weaken its inheritance or required enforcement.

Add or change this policy through the Team's normal review procedure. Fetch its approved revision before requesting a decision.
The policy uses the same fetched approved-branch trust boundary as other Team configuration. It does not trust the clone's working files.
Owner keys come from the signers file at that same approved revision. Key validity restrictions remain active.
Permissions, signer trust, authority resources, and their protected destinations require their separate approval paths.

## Export a Bootstrap finding

1. Run the finding list command.

~~~sh
tug bootstrap review RUN --list
~~~

2. Write the explicit proposed text in draft.txt.
3. Export the selected finding.

~~~sh
tug bootstrap export RUN --finding FINDING --content-file draft.txt --owner OWNER --resource-kind instruction --destination instructions/example.md
~~~

Replace RUN, FINDING, and OWNER with the scan ID, finding ID, and accountable owner.
Export requires a completed, current scan with an unblocked finding. It rechecks the source snapshot.
The resulting draft keeps the observation separate. It starts unverified, proposed, advisory, and default.
Export does not approve a rule or publish a file.

Run `tug bootstrap classify RUN` first to [find the owner and destination](finding-routes.md).
A later correction there updates the exported draft. The draft then needs validation and approval again.

## Review and edit a draft

1. List the local records.

~~~sh
tug proposal status
~~~

2. Save an editable proposal.

~~~sh
tug proposal show ID > proposal.json
~~~

3. Edit proposal.json and record the validation result.
4. Import the new version.

~~~sh
tug proposal import proposal.json
~~~

5. Select, reject, or defer the proposal when appropriate.

~~~sh
tug proposal review ID --decision defer --actor REVIEWER --rationale 'Review the documented contradiction first.'
~~~

Local selection, rejection, and deferral do not need Team approval. They never establish policy.
Changed proposal fields invalidate previous approvals. Finding IDs stay stable, while proposal revisions and decision history preserve previous versions.
Use tug proposal history to inspect that history. Partial reviews remain available between sessions.

## Obtain the owner's approval

Approval requires passed validation, verified evidence, trusted authority, and the owner's signature for the exact request.

1. Save the public signature request.

~~~sh
tug proposal request ID --output request.json
~~~

2. Have the accountable owner sign that request with their approved key.

~~~sh
ssh-keygen -Y sign -f /path/to/owner-key -n tugboat-proposal-review request.json
~~~

3. Review the exact before and after states.

~~~sh
tug proposal review ID --decision approve --actor OWNER --signature request.json.sig --rationale 'Reviewed the evidence and documented exceptions.'
~~~

4. Type the displayed finding ID to confirm the decision.

Tugboat verifies signatures with public keys. It does not sign requests, read private keys, use an SSH agent, or access Keychain.
The request binds the complete proposal, evidence references, owner, approved policy, signing keys, and destination snapshot.
An edited request, wrong key, revoked owner, changed policy, or changed destination cannot reuse that approval.
The CLI rechecks the store and trusted inputs after confirmation. Repeated decisions create no duplicate records.

## Evidence and proposal fields

Imports require key, source, source_revision, observation, content, evidence, coverage, exceptions, confidence_rationale, owner, resource_kind, destination, validation, adoption, enforcement, and inheritance.
Unknown fields are rejected. Use the show command on an exported draft to obtain the complete format.

Evidence references have kind, path, revision, and sha256 fields. Kinds are code, test, document, and interview.
Source and evidence revisions must be complete immutable Git commit IDs in the registered application's source repository.
The source commit must still match HEAD. Referenced committed bytes and current file bytes must match the recorded SHA-256 digest.
No raw private evidence enters the review record. Keep private inputs in their source repository and use shareable summaries and reference labels.

Resource kinds are knowledge, decision, rule, command, instruction, skill, agent, hook, permission, signer, authority, mcp, document, and requirement.
Validation is unverified, passed, or failed. Requested adoption is proposed, adopt, or retire.
Enforcement is advisory or required. Inheritance is mandatory, default, or additive.
These fields remain separate. Observed frequency never changes adoption, enforcement, or inheritance automatically.

## Verify publication and application adoption

Publication remains a separate authorised operation. The review command does not publish resources or change application pins.
After external publication, verify its pull request and revision.

~~~sh
tug proposal publication ID --actor OWNER --stage submitted --revision HEAD_COMMIT --reference https://github.com/acme/team/pull/123
tug proposal publication ID --actor OWNER --stage merged --revision MERGE_COMMIT --reference https://github.com/acme/team/pull/123
tug proposal status
~~~

Verification uses gh with GH_TOKEN or GITHUB_TOKEN. It uses a temporary configuration directory and disables interactive authentication.
Without an environment token, verification stops before accessing GitHub credentials. It never falls back to Keychain.
The pull request must belong to the approved Team repository and target main. Its state and exact commit must match the request.
The local Git snapshot must contain the approved text. A merged revision must be part of approved Team history.
Fetch the required approved revision before recording a merge. A merge requires the matching verified submission record.
Every publication transition requires current owner authority, a valid signed approval, evidence checks, and explicit confirmation.

Status reads the actual application state. A matching supplied string cannot claim adoption.
The recorded merge must be in the pinned Git history. The pinned destination and installed Team file must contain the approved text.
Pending, selected, rejected, and deferred proposals cannot report adoption. Invalid signatures and changed installed files also prevent that result.
A verified merge can remain not-pinned. Host execution and instruction loading still require their normal diagnostics.

## Private storage and host behavior

The store is under TUG_HOME/proposal-review, or ~/.tugboat/proposal-review when TUG_HOME is absent.
Its subdirectory identifies the canonical working directory. Run commands from the application root to resume the same review.
Use --store PATH before the subcommand to select another private store outside the checkout.
Use --app PATH before the subcommand to identify another registered application checkout.
Storage checks account ownership and file modes. It uses an exclusive writer lock and atomic replacement.

Codex CLI, Claude Code CLI, Copilot CLI, and Copilot in VS Code share this CLI and record format.
This feature adds no host instruction paths, skill paths, hooks, tool permissions, or local hook trust approvals.
Team policy, owner signatures, host tool approval, and local hook trust remain separate checks.
Offline tests use disposable Git repositories, temporary signing keys, and simulated GitHub responses. Live host and GitHub behavior require separate verification.
