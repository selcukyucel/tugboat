# Verify independent review runs

A receipt is a signed statement from a trusted host about the runs it observed.
Tugboat verifies the statement locally with OpenSSH.
The receipt establishes delegation only. It cannot pass a review or approve a product.

## Trust requirements

The host integration must observe the implementing agent and each review run directly.
It must identify actors, separate contexts, tool permissions, actual outputs, and the exact inputs used.
It must refuse to sign claims that it cannot verify.
The host must keep its signing key outside the checkout and inaccessible to every agent.
Never provide a signing service that accepts arbitrary statements from agents.

Tugboat supplies a verifier and an optional receipt publisher.
Your trusted host must supply authenticated execution identities, a separate service account and a dedicated SSH key.
Without an independent host integration, delegation remains unverified on all four hosts.

## Host discovery checks

Tugboat tested all three starter roles in a temporary project on 20 December 2026.
The tests checked the host inventories before any review ran.

| Host | Version tested | Observed result | Execution isolation |
| --- | --- | --- | --- |
| Codex CLI | 0.179.0 | The available roles included all three names and descriptions. | Unverified |
| Claude Code | 2.1.353 | The initialization response listed all three names and descriptions. | Unverified |
| Copilot CLI | 1.0.112 | The authenticated session offered all three agents. | Unverified |
| Copilot in VS Code | VS Code 1.151.0 | The editor listed all three project files with only read and search tools. | Unverified |

The VS Code test reads the editor's custom agent registry. It does not start Copilot Chat.
The signed receipt tests use temporary keys and simulated runs.
Neither test establishes that a live host isolated a review or enforced its permissions.

Run the following command from the source repository with the project environment active.

```sh
TUG_TEST_HOST_DISCOVERY=1 TUG_TEST_COPILOT_SESSION=1 \
  python -m unittest discover -v -s tests -p test_host_discovery.py
```

The Copilot session test uses your existing CLI login and opens an empty session.
The optional VS Code discovery test requires `TUG_TEST_VSCODE=1`.
It opens an editor window with a separate profile and can trigger a macOS Keychain prompt.
It uses the proposed `chatPromptFiles` API. Host updates can change this API.
Omit the optional flag for each test you want to skip. Missing executables also cause skips.
Check the test output for skips before reporting discovery.

## Team configuration

1. Confirm that the team approved the host in `permissions/ai-tools.json`.
2. Obtain its dedicated SSH public key through a trusted channel.
3. Add `permissions/review-hosts.json` to the team repository.
4. Replace the example value with the public key.
5. Run `tug team check .`.
6. Submit the change through the team's review process.
7. After the merge, run `tug sync` in the app checkout.

```json
{
  "schema": "tug.review-hosts/1",
  "hosts": {
    "claude-code": "<dedicated SSH public key>"
  }
}
```

The supported host IDs are `codex`, `claude-code`, `copilot-cli` and `copilot-vscode`.
A team's account signing keys are ineligible. No host receives approval automatically.

## Supervised review workers

Tugboat provides four optional Python adapters for a trusted host.
All four read the committed diff from a host-controlled Git mirror.
Each role runs in a separate process with a temporary working directory.
The workers use subscription sign-in. They never require a provider API key.
A subscription establishes model access. The host must still verify distinct actors and isolated contexts.
The publisher still needs its separate SSH signing key.

### Manual review

The supervisor raises `ManualReviewRequired` if the host cannot confirm an independent subscription review.
Show the reason and offer a manual review. Never retry through a provider API.
If no reviewer response exists, run `tug analysis record --blocked "Independent subscription review unavailable"`.
If a reviewer supplied a partial response, preserve it unchanged with all findings.
Keep unavailable security reviews and acceptance checks unverified.
Ask another reviewer to inspect the same commit, diff, checks and acceptance criteria.
Keep their findings separate from automated evidence. A manual review cannot issue a receipt or clear an automated requirement.
Prepare a fresh review after restoring independent access.

### Codex review worker

Use `tugboat.codexreview.Supervisor(binary, repo, implementer, actors, model=approved_model)`.
Select the team's approved model explicitly. The app server must confirm ChatGPT sign-in before it receives the role or evidence.
The worker checks `CODEX_HOME` or the default Codex profile. Custom settings, skills or instructions can prevent isolation.
Use a separate sign-in profile when the usual profile contains customisations.

1. Run `CODEX_HOME="$HOME/.codex-review" codex login` in the worker account.
2. Sign in with ChatGPT.
3. Pass `profile=Path.home() / ".codex-review"` to the supervisor.

Keep the profile private to the worker. Never copy credentials into a checkout.
The worker starts a new Codex app server on standard input and output for each review.
It checks the returned model, provider, working directory and temporary thread before it sends evidence.
It requires a read-only sandbox without network access and rejects inherited instructions, forks and previous turns.
The sandbox restriction applies to tools. The app server still contacts the model provider.

The worker disables shell, subagent, hook, web search, image and goal features.
Codex 0.179.0 still advertised a messaging tool in the local test.
The worker rejects tool requests, approval requests and unexpected items, even when the final summary omits them.
It also checks the echoed evidence and the final message against the completed turn.
Use the thread ID as the context and the turn ID as the invocation.

### Claude Code review worker

Use `tugboat.claudereview.Supervisor(binary, repo, implementer, actors)`.
The worker checks Claude subscription sign-in with `claude auth status --json` before dispatch.
It uses safe mode and restricted mode in a temporary directory. It retains the worker account's home for sign-in.
The worker disables tools, skills, session persistence and external MCP servers.
It requires a matching session and an empty tool inventory.
Use the result event ID as the invocation.

### Copilot CLI review worker

Use `tugboat.copilotreview.Supervisor(binary, repo, implementer, actors, model=approved_model, editor=code_path)`.
Supply absolute paths for Copilot CLI and VS Code.
List both `copilot-cli` and `copilot-vscode` under `agent_tools` in the approved `permissions/ai-tools.json`.
The worker needs the current team clone in its Tugboat home to check approval before dispatch.
The CLI host signs the receipt. The editor supplies the model and needs separate tool approval.
Tugboat checks both approvals again when verifying the receipt.
The CLI runs offline in a temporary home. It receives no account credentials.
A local server accepts one request on a random loopback path.
It verifies the role, model, evidence and absence of tools or previous messages.
The packaged VS Code extension sends the verified request through the signed-in Copilot account after consent.
The CLI reports a custom provider because it talks to the local server.
The server checks the editor response and reserves its session and invocation against replay.
The worker also checks the CLI session, interaction ID, exact response and file change summary.

The CLI and editor share a deadline. If both time out, the worker checks the last complete reviewer message.
It preserves findings only after checking the request digest, invocation, model, session and review evidence.
Interrupted results cannot grant approval. Incomplete JSON cannot establish a finding.

Without a usable editor bridge the worker offers manual review. The CLI sign-in alone cannot establish isolation.

### Copilot in VS Code review worker

Use `tugboat.vscodereview.Supervisor(binary, repo, implementer, actors, model=approved_model)`.
Specify the absolute path to the VS Code launcher and an approved Copilot model ID.
Call `supervisor.run(scope, role, definition, material)` without an API key.

Each role opens a separate editor window with a new temporary workspace.
The worker uses a [dedicated sign-in profile](#prepare-a-copilot-sign-in-profile) when available.
Otherwise, it uses a temporary profile and extension directory.
The profile must have access to Copilot and the approved model.
On macOS, the temporary home can trigger a **Keychain Not Found** dialog.
Select **Cancel** if this occurs. Do not reset the Keychain.
Treat the review as unverified if the host cannot establish model access.

The extension asks for confirmation before it sends evidence.
Select **Run review** only if the team permits sending the diff and evidence to Copilot.
VS Code manages authentication and [model access consent](https://code.visualstudio.com/api/extension-guides/ai/language-model).
The extension sends one user message with the approved instructions and evidence through the Language Model API.
It supplies no tools or prior conversation. It rejects non-text output, repeated dispatch and expired requests.

The adapter checks the request digest, invocation ID, model and provider.
It records the editor session ID as the context and a host-generated UUID as the invocation ID.
These identifiers cannot prove who signed in. The trusted host must establish each actor's identity separately.

### Prepare a Copilot sign-in profile

The two Copilot workers use the same procedure. Set up each role in its authenticated worker account.
Keep the profile outside the checkout. Use a dedicated profile and leave Settings Sync off.
Never copy tokens or the developer's everyday editor profile.

1. Run these commands in the worker account for the `reviewer` role.

```sh
role=reviewer
dir="${TUG_HOME:-$HOME/.tugboat}/copilot-profiles/$role"
(umask 077 && mkdir -p "$dir/profile" "$dir/extensions")
code --new-window --user-data-dir "$dir/profile" --extensions-dir "$dir/extensions"
```

2. Sign in to the approved GitHub Copilot account in that window.
3. Install only the approved GitHub Copilot extensions if the editor requires them.
4. Check access to the approved model.
5. Quit that editor instance before starting a review.
6. Repeat the procedure for each required role with its own authenticated account.

Use `security-reviewer` and `acceptance-verifier` for the other review roles.
Use `prompt-evaluation` for synthetic trials. Each role has a separate directory.
The worker refuses busy profiles, unsafe permissions, linked profile directories and unrelated extension directories.
It keeps the workspace, review request and response files in a new temporary directory for each run.
The host must still verify each actor and restrict profile access. A profile name cannot prove identity.
If Copilot access or independent execution remains unavailable, use [manual review](#manual-review).

### Deployment requirements

**Trust boundary.** The worker must have no access to the publisher's key or private directory.
The host must authenticate the implementer and each separate review principal.
A process ID, role label or agent-supplied identity cannot establish the principal.
Use a pinned executable and an approved signed-in model provider.
The worker sends the supplied evidence and diff to that provider. Apply your data policy first.
The secret scan can miss sensitive data.

### Host integration sequence

1. Construct one supervisor for the selected host per candidate.
2. Provide an absolute executable path and the path to the host's Git mirror.
3. Obtain the implementer identity from the original execution.
4. Map each required role to its authenticated actor ID in `actors`.
5. Build the initial scope from the host's checks, approved definitions and policy.
6. Run the reviewer and any required security reviewer before recording acceptance.
7. Submit the original response with its [signed confirmation](#code-review-evidence).
8. Confirm the original criteria and record the acceptance report.
9. Run the acceptance verifier with the completed scope.
10. Call `supervisor.observation(snapshot, analysis_report)` with the final snapshot and the recorded analysis object.
11. Transfer that observation over a private authenticated channel to the publisher account.
12. Call `reviewhost.record(root, team, surface, observation)` inside the publisher's trusted ingestion process.

Run `tug analysis prepare --surface HOST` after the checks.
Run `tug analysis delegation --surface HOST --initial` to inspect the initial scope.
The host must compare the scope with its own records before dispatch.
The initial scope cannot produce the final delegation receipt or approval.
Use `tug analysis delegation --surface HOST` after recording the analysis and acceptance reports.

The initial scope uses the snapshot fields for team, task, repo, host, base, candidate, revision, roles, definitions, checks and evidence.
Include the security scope when required. Only the check records exist at this stage.
The completed scope includes the analysis, acceptance and verification fields.

Run each required role once.
Call `supervisor.run(scope, role, definition, material)` for every host. Remove the former `api_key` argument.
Use the approved TOML definition for Codex. Use the approved Markdown definition for Claude Code and both Copilot adapters.
The following material fields contain the evidence for each role. The optional `observations` field can supply observed behaviour or test output.

| Role | Material |
| --- | --- |
| All roles | `checks` maps each current check report ID to its complete record. |
| Reviewer and security reviewer | `rules` contains adopted rules, applicable accepted decisions and verified note evidence with revisions. |
| Acceptance verifier | `acceptance` contains the complete report. `originals` lists the ordered tracker criteria. `tests` lists the recorded passing test names. |

The supervisor adds `material.review_guides` from packaged guidance for all three roles.
Use `tug context --role reviewer --surface HOST PATH...` to identify applicable sources before dispatch.
Include affected dependency paths. Supply evidence for relevant callers and consumers through `observations`.

For each required source outside the diff, add `--dependency PATH` to `tug analysis prepare`.
Use up to 100 distinct paths relative to the repository root.
Each file must match the candidate commit and fit the 2 MiB evidence limit.
The optional `dependencies` list in the review request identifies these files.
The list affects review reuse and the signed request digest. Older requests can omit it.
A missing file blocks preparation. Losing access during review prevents a pass and preserves available findings.

For a request with declared dependencies, supply `material.dependencies` to the reviewer.
Map each requested path to a nonempty excerpt from the candidate.
The trusted host must verify the excerpts. The worker checks the keys and rejects missing excerpts before dispatch.
The worker never sends complete dependency files automatically.
Use `observations` for external service evidence and report any remaining gap.
Report withheld notes as gaps. Never copy their contents into the packet.
The worker has no file access. It must identify missing evidence and the next check.

The adapters reject incomplete text diffs, binary changes and mismatched evidence.
Use the original invocation ID for task usage records.
The publisher verifies timing, role coverage and the final snapshot before signing.
Never expose the ingestion function to app clients. Only the fingerprint request can cross the client boundary.

### Worker tests

#### Offline checks for all four adapters

Run these checks from the source repository with the project environment active and Node.js installed.

```sh
TUG_TEST_HOST_DISCOVERY=0 TUG_TEST_VSCODE=0 TUG_TEST_VSCODE_WORKER=0 \
  PYTHONPATH=src:tests python -m unittest -v test_offline_workers test_vscodereview.HeadlessTests test_vscodereview.ProtocolTests
```

The three CLI adapters launch local scripts. The Copilot CLI test uses the local HTTP provider on the loopback interface.
Node.js runs the packaged extension with a simulated VS Code API.
These checks need no editor, login, Keychain access or live model.
The tests use temporary Git repositories and SSH signing keys.

Each worker checks for unexpected publisher environment data and an inherited SSH agent socket.
The test simulates a different Unix user ID when it attempts to record observations and publish receipts.
The publisher must refuse both requests. The client must reject a receipt signed with the worker's own key.
The checkpoint must recommend inspection until it receives a receipt signed by the approved publisher.
The tests also cover policy skips, mandatory reviews, cancellations, invalid responses and time limits.

The simulated user ID tests the publisher's ownership check. It cannot establish operating system isolation.
Keep live execution and account isolation marked unverified until the host operator observes both in the deployment.

#### Installed host checks

The installed Codex app server rejected an unsigned profile before any review prompt.
Scripted sessions test successful reviews and signatures. The installed server test sends no model request.

Claude Code 2.1.353 accepted the worker startup options on 21 December 2026.
The startup test sent no prompt. The integration test used simulated execution events and a real SSH signature.
Copilot CLI ran three offline sessions with a scripted provider on 21 December 2026.
The no-update launch used bundled version 1.0.92. The discovery test previously used cached version 1.0.112.
Tugboat verified the actual CLI events and a test signature at the checkpoint.

VS Code 1.151.0 ran all three reviews with a local scripted provider and a test signing key.
This test bypassed the confirmation dialog and did not contact Copilot.
The editor test requires a separate opt-in through `TUG_TEST_VSCODE_WORKER=1`. It can trigger a macOS Keychain prompt.

Run the CLI worker tests from the source repository with the project environment active.

```sh
TUG_TEST_HOST_DISCOVERY=1 python -m unittest discover -v -s tests -p test_codexreview.py
TUG_TEST_HOST_DISCOVERY=1 python -m unittest discover -v -s tests -p test_claudereview.py
TUG_TEST_HOST_DISCOVERY=1 python -m unittest discover -v -s tests -p test_copilotreview.py
```

Live model execution, principal separation and production key isolation remain unverified.

## Host receipt publisher

The publisher is a one-shot program for the host operator.
A supervisor is the trusted process that launches agents and observes their inputs, permissions and outputs.
The publisher depends on that supervisor. It cannot observe an agent by reading the checkout.

### Prepare the service account

1. Install the reviewed Tugboat wheel in an isolated Python environment outside all checkouts.
2. Use a separate Unix service account that agents cannot access.
3. Create a private directory for one team and host with mode `0700`.
4. Store the dedicated signing key there as `host-key` with mode `0600`.
5. Register only the public key through the team configuration procedure above.
6. Reserve this directory for the supervisor and publisher.

The publisher uses `/usr/bin/ssh-keygen` without an interactive prompt or SSH agent.
The publisher checks ownership and file permissions before signing or returning a saved receipt.
It rejects a missing key, a symbolic link or a key with additional hard links.
These checks cannot prove that agents run under a separate account.
Use a canonical absolute directory path without symbolic links.
Protect the parent directories, service command and Python installation from agent writes.
Never run this program as the implementing agent or connect it to an agent-controlled observation directory.

### Record the observed runs

The supervisor writes a private JSON file named `ID.json` with mode `0600`.
The ID is the lowercase SHA-256 digest of the canonical snapshot JSON.
Publish each finished observation atomically. The four top-level fields are as follows.

| Field | Value |
| --- | --- |
| `schema` | `tug.host-observation/1` |
| `snapshot` | The complete snapshot independently confirmed by the supervisor |
| `implementer` | The observed implementing actor, invocation and context IDs |
| `executions` | One object for each required role, keyed by role name |

Each execution contains `run` and `inputs`. Only the reviewer execution also contains `analysis_digest`.
Use the receipt format below for `run`. Include the observed security and verifier results when required.
Set `analysis_digest` to the fingerprint of the analysis record that corresponds to the actual reviewer output.

Compute `inputs` with `tugboat.reviewhost.inputs(observed_snapshot, role)` from the inputs that the supervisor observed for that invocation.
This binds the candidate, base, team revision, definition and check digests.
The security scope or acceptance report and verification scope also apply to their respective roles.
Never derive observations solely from a client request, agent reply or role label.
If the host cannot establish isolation, withhold the observation.

### Request a receipt

1. Run `tug analysis delegation --surface claude-code --request-id` on the client.
2. Send only that fingerprint to the host through an authenticated channel.
3. Check that the caller can access the task before returning any receipt.
4. Supply the fingerprint on standard input to the fixed service command below.
5. Return standard output only on success.
6. Save the returned JSON as `receipt.json` on the client.
7. Run `tug analysis delegation --surface claude-code --file receipt.json`.

The operator sets the team URL, surface and private directory in the service configuration.
Use the exact team URL from the approved snapshot. Replace the example values for your deployment.

```sh
python -I -m tugboat.reviewhost --state /srv/tugboat/reviews \
  --team https://github.com/example/team --surface claude-code
```

The service reads one fingerprint followed by end of input. It rejects supplied receipt bodies.
It returns the saved signature on an identical retry.
It refuses changed observations for an issued receipt and repeated review invocation or context IDs across snapshots.
Keep `receipts.sqlite` private and persistent. Use one authoritative ledger for each team and host across all client machines.
The ledger contains signed evidence. Apply the team's retention and backup controls.
The client still verifies the signature, policy, checkout and evidence before it accepts the result.

## Verify the receipt

1. Complete the checks, code review, required security review and acceptance report on the same commit.
2. Run `tug analysis delegation --surface claude-code`.
3. Give the snapshot, original criteria, test evidence and report to a fresh verifier.
4. Ask the trusted host integration to compare the snapshot with its observations and sign the completed receipt.
5. Run `tug analysis delegation --surface claude-code --file receipt.json` with the host's response.
6. Run `tug checkpoint show`.

Replace `claude-code` with the actual host ID.
The snapshot identifies the team, task, app, base, commit, policy revision, required roles, installed definitions and report evidence.
Tugboat reads approval data from the fetched team commit. Local policy edits cannot approve a key.
Each checkpoint checks the signature and current snapshot again.
A changed candidate or policy requires fresh checks and reviews.

## Receipt format for host integrations

The file is a JSON object with exactly two fields, `receipt` and `signature`.
The maximum file size is 64 KiB.
The host signs the canonical JSON bytes of `receipt` in the SSH namespace `tugboat-delegation-v1`.
Use sorted object keys, ASCII escapes, compact separators and no trailing newline, as in `tugboat.strict_json.canonical_json`.
The `signature` field contains the full ASCII SSH signature, including the header and footer.

| Receipt field | Value |
|---|---|
| `schema` | `tug.delegation/1` |
| `snapshot` | The complete snapshot that the host independently confirmed |
| `implementer` | Object with `actor`, `context` and `invocation` IDs |
| `runs` | Object with exactly one entry per required role, keyed by role name |

Each run contains the three identity fields and four additional fields.
Set `read_only` and `isolated` to true only when the host enforced both restrictions.
Use ISO 8601 timestamps with time zones for `started` and `finished`.
The run limit is 20 minutes.
The reviewer runs between the checks and the recorded analysis.
The security reviewer runs between the checks and the acceptance report.
The verifier starts after the acceptance report.

Use distinct opaque IDs for each actor, context and invocation, including the implementer.
Each ID contains 1 to 160 ASCII letters, digits, dots, underscores, colons or hyphens.
Never include tokens, prompts or private user data.
A host must assign fresh review context and invocation IDs across tasks.

Tugboat saves the receipt locally with the acceptance report.
The local team history retains hashes of review context and invocation IDs to reject reuse.
These checks cover one Tugboat home. The host must enforce uniqueness across machines.
Task cleanup removes the receipt and retains the hashes.

## Security review result

When policy requires security review, the snapshot includes a `security` object.
Its `paths` list covers the committed diff, including deleted paths and both names of a rename.
Its `rules` list contains the matched security policy rules.
Its `checks` object maps report IDs to check names and outcomes.

The host must include the observed result in `receipt.runs["security-reviewer"].result` before signing.
The result belongs to that invocation. A separate unsigned file cannot supply the result.
The host must preserve adverse findings even if it cannot verify all tests.
The following example shows a failed review.

```json
{
  "status": "failed",
  "inspected": ["Shop/Fee.swift"],
  "rules": ["permissions"],
  "evidence": [
    {
      "report": "20261220T120000Z-123456abcdef",
      "check": "test",
      "observation": "The fee tests cover signed-in users only."
    }
  ],
  "findings": [
    {
      "severity": "high",
      "title": "Missing access check",
      "detail": "The fee is visible to signed-out users.",
      "rule": "permissions",
      "path": "Shop/Fee.swift",
      "line": 1,
      "evidence": "The access flag is always true on line 1."
    }
  ],
  "limitations": ["The tests ran on a simulator only."]
}
```

1. Use the actual check report IDs and names from the snapshot.
2. List only paths and rules that the reviewer inspected.
3. Include applicable engineering rules alongside matched security policy rules.
4. Set each finding's severity to `high`, `medium` or `low`.
5. Use `null` for the line number when no line applies.
6. Use one line per text value.
7. Remove secrets and transcripts before signing.

| Condition | Recorded security result |
|---|---|
| The policy skips review | Skipped, with the policy reason |
| Required evidence of delegation or the signed result is missing | Blocked |
| The reviewer reports findings | Failed, even if the reviewer claimed a pass |
| A claimed pass lacks coverage, cites unsuccessful checks, lacks check evidence or lists limitations | Untested |
| The reviewer reports blocked or untested without findings | The stated status, with mandatory limitations |
| The reviewer reports passed with complete coverage, successful check evidence and no findings or limitations | Passed |

Tugboat rejects invalid locations, unknown checks, stale evidence references and altered signatures.
It verifies references and coverage. The reviewer remains responsible for interpreting test behaviour.
A security pass grants no acceptance approval.

Run `tug checkpoint show` to inspect the findings.
Selecting `leave-unchanged` preserves the verdict.
A repair requires fresh evidence for the new commit.
Run `tug task report KEY` to inspect earlier security results alongside their acceptance records.
Tugboat rechecks the stored receipt against the original team revision.
The signed receipt stays local. Other machines need their own verified evidence.
Use the security invocation ID as the usage entry ID on the linked acceptance report.

## Independent acceptance verification

The main agent records its acceptance report first.
A fresh read-only verifier compares each original criterion with observed behaviour and tests for the same commit.
The host includes the verifier's result in `receipt.runs["acceptance-verifier"].result`.
The host must confirm the actual test execution and the verifier's observations before signing.

The snapshot's `verification` field identifies each criterion by number and a fingerprint of its exact text.
It includes the author's claim, the tracker comparison status, the current test report ID and the fingerprint of the passing test index.
Tugboat checks the tracker comparison against the criteria source in the approved team profile.
A missing comparison, changed criterion or unavailable source prevents a pass.

### Example verifier result

```json
{
  "criteria": [
    {
      "number": 1,
      "digest": "<criterion fingerprint from the snapshot>",
      "status": "met",
      "observation": "The order summary shows the delivery fee on a separate row.",
      "tests": [
        {
          "report": "<current test report ID>",
          "test": "com.shop.FeeTest.showsFeeRow"
        }
      ],
      "limitations": []
    }
  ]
}
```

1. Compare each original criterion with the observed result independently.
2. Return one row per criterion using the exact number and digest from the snapshot.
3. Use `met`, `not-met`, `unverified`, `blocked` or `not-applicable`.
4. Describe the behaviour in `observation`. Use null when no observation is available.
5. Cite each supporting test by its exact name and report ID.
6. List missing evidence and contradictions in `limitations`.
7. Explain each exclusion in `observation`.
8. Request additional tests through `tug checks run`.
9. Repeat the reviews and acceptance report after a new check run.

Tugboat rejects duplicate rows and incorrect criterion fingerprints.
An omitted criterion stays unverified. A `not-met` assessment fails verification.
A blocked assessment remains blocked.
A runtime `met` assessment requires an observation and the same recorded passing test as the report.
Any limitation, conflicting assessment or unsupported reference prevents a pass.
An exclusion requires agreement with the author and a reason.

### Assertion evidence

Acceptance and QA reports use `tug.report/16` for contract 1 and `tug.report/17` for contract 2.
The criterion ID hashes the exact extracted text as canonical JSON.
The source digest hashes the source descriptor and ordered texts together.
Each row retains the original decision, effective status, reference and evidence gap.
The signed verification scope includes both decisions.

For Android, configure the test reporter to emit these JUnit properties inside each relevant test case.
Emit the outcome from the assertion that checks the actual state.
Use the complete extracted criterion as the label in `tug.outcome`.
Record the expected and actual values separately in `tug.assertions`.
Use a JSON object with one entry for each observed subject.
Each entry needs two nonempty strings, `expected` and `actual`.
Generate the actual value from the test observation. Never copy the expected value into the actual field.

```xml
<testsuite name="com.shop.PaymentTest" tests="1">
  <testcase classname="com.shop.PaymentTest" name="staysInactive">
    <properties>
      <property name="tug.attempt" value="1"/>
      <property name="tug.environment" value="Android API 35 emulator"/>
      <property name="tug.outcome" value="After failed payment, the subscription stays inactive."/>
      <property name="tug.assertions" value='{"subscription.active":{"expected":"false","actual":"false"}}'/>
    </properties>
  </testcase>
</testsuite>
```

Use `subscription.active` for an inactive subscription after payment failure.
If the criterion also requires an error message, include `error.visible` with both values set to `"true"`.
An error banner alone cannot establish subscription state.
The independent verifier checks the meaning of each observation against the original criterion.

The runner checks JUnit execution markers and suite counts.
A disabled case, suppressed result or unknown execution status cannot support a claim.
It saves a local assertion file bound to the run, task, repository and commit.
The check summary contains its SHA-256 digest.
A missing file, failed assertion, retry, skip or detected partial suite prevents a pass.
Uninstrumented runners cannot establish runtime outcomes.
QA export requires the tracker observation and both local test files for runtime claims.
Repeat the tracker comparison if the observation is missing.
Repeat checks and acceptance if the test index or assertion file is missing or changed.
Keep secrets out of test names, environments, outcomes and assertion values.

### Named test evidence

The check runner stores fingerprints of passing test names locally.
The checks report contains a fingerprint of that index.
The receipt contains the cited test names. Keep secrets and personal data out of test names and observations.

For Android JUnit reports, use the complete class name, a dot and the test method name.
For XCTest output, use the exact name between quotes in the passing test line.
Tugboat requires the number of observed passing names to match the platform's result count.
Unsupported output, missing test names and aggregate totals alone cannot verify behaviour.
Only the verifier can assess whether the cited test actually covers the criterion.

Run `tug checkpoint show` to see the result for each criterion.
Run `tug task report KEY` to inspect its recorded evidence.
Without the matching local test index, Tugboat cannot confirm the named tests.
The developer's choice and product approval remain separate.

## Checkpoint and reuse

Tugboat checks the signed receipt again each time you open the checkpoint.
It checks the exact commit, base, team revision, agent definitions, criteria and reports.
Each configured check must have a current result.
A partial rerun replaces only the steps that ran. Reviewers cannot cite a replaced result.

A pending replacement review prevents a passing recommendation.
You can still inspect findings or request one repair.
Leaving the code unchanged preserves the verdicts.

1. Run `tug checks run` after you commit a repair.
2. Run `tug analysis prepare --fresh --surface HOST` to start a new review.
3. Complete the required reviews and the acceptance report.
4. Obtain a new signed receipt from the host.
5. Run `tug analysis delegation --surface HOST --file receipt.json`.
6. Run `tug checkpoint show`.

Use the host identifier in place of `HOST`.
The task report lists the original invocation IDs. Rechecking a receipt adds no usage or cost.

## Code review evidence

Each replacement worker must use the same private, persistent `TUG_HOME` on the supervisor machine.
Tugboat reserves each role before dispatch in `review-worker/attempts.sqlite`.
A timeout consumes the reservation. Use `tug analysis prepare --fresh --surface HOST` for a new review.
Independent machines need a common dispatch service to prevent duplicate work across machines.

1. Update the team reviewer from [the starter definition](../src/tugboat/starter/agents/reviewer.md).
2. Run `tug analysis prepare --surface HOST` after the candidate checks.
3. Give the supervisor the initial scope, including `review_request`.
4. Compare that scope with the host's own evidence.
5. Run the reviewer once.
6. Send `supervisor.confirmation()` through the authenticated private channel to the publisher.
7. Call `reviewhost.confirm_review(root, team, surface, statement)` inside the publisher account.
8. Return the signed JSON to the supervisor.
9. Save the original response and parsed confirmation together as `.tugboat/analysis/review.json`.
10. Run `tug analysis record --file .tugboat/analysis/review.json`.

Never expose the confirmation signing function to the client.
Only the authenticated supervisor can supply the statement. Keep the private key on the publisher.
The following example runs on the supervisor after the publisher returns its signed JSON.
The variable `response` holds the original object from `supervisor.run(...)`.

```python
envelope = {"response": response, "proof": json.loads(signed_confirmation)}
```

The confirmation binds the request and response digests, team, repository, host and reviewer identity.
Tugboat verifies the signature with the approved host key before completion and reuse.
The final delegation receipt still requires all applicable roles and their original evidence.

If the worker stops before confirmation, submit the original response alone.
A response can say `complete` even when the host did not confirm completion.
Tugboat keeps its findings and records an untested or blocked outcome.
Use `--blocked` alone only when no valid response exists.
A truncated diff alone cannot support full coverage. A tool-free worker cannot claim file reads.

Reports 18 and 19 support team contracts 1 and 2 respectively.
The `review` field stores the request, accepted response, SHA-256 digest and any signed confirmation.
The validator rejects possible secrets. Never put secret values in evidence.
The optional `questions` array in `tug.review-response/1` preserves unresolved questions separately from findings.
Each entry requires a requested `path`, a `question` and a `next_check`.
The response digest covers the entire array. Earlier responses without this field remain valid.
Set `complete` to false when missing evidence prevents verification.
For example, identify the inaccessible provider contract and request a check of retry keys.
Cite applicable rule IDs, accepted decisions and note references in each coverage reason.
For a knowledge conflict, cite the note at the team revision and the conflicting code at the reviewed revision.

The ordered reviewer findings precede additional findings from local checks.
Legacy reports retain their original fields. Missing confirmation prevents automatic reuse.
