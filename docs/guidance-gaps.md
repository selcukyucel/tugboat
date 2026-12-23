# Find missing and stale guidance

`tug bootstrap gaps` answers one question: what guidance is missing or stale?
It reads the declared, locked and installed guidance and the committed tree.
It works offline, uses no model and publishes or adopts nothing.

## Run the assessment

1. Run `tug bootstrap gaps` in the application repository.
2. Start with **Confirmed gaps**. Each finding names its evidence, who decides and the next step.
3. Read **Not assessed** before you treat an area as covered.

| Option | Result |
| --- | --- |
| `--json` | Print the data as `tug.gaps/1` |
| `--output FILE` | Also write one offline HTML page outside the checkout |
| `--compare FILE` | Show what changed since an earlier `--json` result |
| `RUN` or `--findings FILE` | Add the findings of a [scan or findings file](finding-routes.md) |
| `--inputs FILE` | Check [dependency records](bootstrap.md) for missing inputs and passed review dates |

## Read the result

| Group | Meaning |
| --- | --- |
| Confirmed gaps | The evidence shows that something is missing or broken |
| Not assessed | Access, a record or a scope is missing, so the answer is unknown |
| Accepted exceptions | A recorded risk that is still accepted, with its expiry date |
| Recommendations | Advisable changes that nothing requires |
| Intentionally not used | Optional layers and features that are absent or switched off |

A project with Core only has no gap for an absent Organisation, Team or Project layer.
**Guidance only** means that an agent reads it. **Enforceable check** names a command or check that can fail.

Each area and each layer shows how many subjects were checked and how many met the check.
One run covers one repository.
Coverage is `complete`, `partial` or `unknown`. There is no score and no compliance certificate.

A finding keeps its ID while its area, subject and problem stay the same.
With `--compare`, a finding that could not be checked again is `not rechecked`, never `resolved`.

## What is checked

| Area | Checks |
| --- | --- |
| Layers | Declaration, lock, installed files, access and newer approved revisions |
| Conflicts and duplication | Contradicting definitions, disputed notes and copied text |
| Requirements and controls | Requirements with no procedure, required rules with no automated check and unenforced policies |
| Reviewers | A configured review has a definition, an approved host and a setup check on this machine |
| Verification | Each check command, its latest recorded run and what changed after that run |
| Ownership, guidance and tests of modules | Sensitive modules with no owner, no scoped guidance or no verified test |
| Knowledge and decisions | Paths that no longer exist, changed evidence, proposed decisions and files changed after a decision |
| Approvals | Story decisions that need reassessment, disagree or have a deferred review that is due |
| Exceptions | Risk exceptions in effect, not in effect and expired |

## Know the limits

- A missing owner or test is a confirmed gap only where a protected path or security review path names the module.
  File names that suggest authentication, permissions, secrets, personal data or payments give a recommendation.
  Names can mislead, and sensitive code with a plain name is not found.
- Owners come from `CODEOWNERS` and, with a team repo, from the estate map.
- The test check matches test file names and recorded runs. It does not measure code coverage.
  A pass counts for a module while its files and the tests named after them are the ones that ran.
- A passing command becomes a recommendation when a source file changes after the run.
  It becomes a gap when the check profile changes.
- A file that changed after a decision is a prompt to confirm it, not proof that it is wrong.
- Check runs, story decisions and risk exceptions are recorded only with a team repo.
- Records are verified and replayed as `tug question show` does, from this machine only.
  Run `tug sync` first to get the records of teammates. Without a record store these results are unknown.
- The page can hold private paths, owners and guidance names. Treat it as private.

## Check the behaviour offline

Run `uv run python -m unittest discover -s tests -p test_gaps.py` from the Tugboat repository.
