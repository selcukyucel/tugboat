# Start here

**[Join or resume this project](#join-or-resume-this-project)** · [Choose a setup](#choose-a-setup) · [Explore fictional CHECKOUT-42](#explore)

[Project overview](../README.md) · Guide updated 23 December 2026

You only need a browser to read the fictional CHECKOUT-42 example.
You can try every activity without installing tools, signing in to a tracker or requesting permissions.
Activities and professional roles personalise guidance. They grant no permissions.
Bookmark an activity to return later.

| I want to… | Start with |
| --- | --- |
| Clarify a requirement | [Product](#product) |
| Check a build | [QA](#qa) |
| Find a blocker | [Manager](#manager) |
| Review a screen | [Designer](#designer) |
| Change the app | [Developer](#developer) |
| Create or improve guidance | [Create guidance](#create-guidance) |
| Try a fictional checkout | [Explore](#explore) |

## Join or resume this project

If someone invited you, use the project's existing setup.
For a reading task, choose an activity above or open the [team links](#team-links).

**Missing access?** Ask the organiser privately for the guide or an approved summary.
For development, also request the application repository, branch and access instructions.
Do not post private links, code, logs or credentials in public.

**Already have the application checkout?** Open the project branch in your local copy.
If the lock file is absent, confirm the branch and setup with the organiser.
For an existing Team profile without a lock file, follow the [Developer steps](#developer).

If the checkout contains `.tugboat/tugboat.lock`, keep the selected sources and follow these steps.

1. With [Tugboat installed](https://github.com/selcukyucel/tugboat#set-up), run `tug init` in the application folder on the guided version. On v0.93.0, run `tug init --check`.
2. Follow the [checkout instructions](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#open-an-existing-checkout) to verify source approvals.
3. If instructed, run `tug init --resume` to install local tool files and hooks from the lock.
4. Run `tug init --check` to verify the installation.

## Choose a setup

Starting a new project? Choose what you need to share.
In the guided version of `tug init`, select **Develop a change** and answer **How will you use Tugboat?**
Each option starts with Tugboat's built-in rules (Core) and your application in Git.
The counts exclude the application repository.

| Your answer | Minimum setup | Extra repositories | Next step |
| --- | --- | --- | --- |
| I work independently. | Core only | 0 | [Start locally](https://github.com/selcukyucel/tugboat#start-without-a-team) |
| We share one application repository. | Core and Project files in the application | 0 | [Add Project guidance](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#add-project-guidance) |
| We share guidance across several repositories. | Core and a Team repository | 1, or 2 if Team requires a parent Organisation | [Connect a Team](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#attach-or-change-a-shared-source) |
| We manage standards across multiple teams. | Core and an Organisation repository without Team | 1 | [Connect an Organisation](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#use-organisation-without-team) |

Each Team or Organisation source needs independent approval before use.
Generated tool files, caches, settings and local task history stay on this machine.
Publishing signed records, shared approvals and handover between machines require Team services, permissions and a trusted signer.
Check tool approval and local hook trust separately.

## Team links

The examples below use a fictional checkout story. They describe no live work.
For this project's current information, use a dated team link below.
If a link is missing, ask the person who shared this guide for the approved story or report.

| Material | Source | Last reviewed |
| --- | --- | --- |
| Story and acceptance criteria | No story linked yet | — |
| Test plan and build report | No build linked yet | — |
| Delivery risks and owners | No delivery report linked yet | — |
| Design and screenshots | No design linked yet | — |

If a link denies access, ask its owner for access or an approved summary in your tracker.
Check the review date before you use a report. Ask the owner for an update if the date is missing or old.
This page cannot grant access, send requests or approve a decision.

## Product

**Fictional example · CHECKOUT-42** — The customer must see the delivery fee before paying.
The pricing service can return an estimate. The story leaves the wording for estimates open.

For your project, use these steps.

1. Open the [story](#team-links).
2. Compare the acceptance criteria with the proposed wording.
3. Ask the story owner whether an estimate is acceptable.

A useful reply might be “Show an estimate only when the amount has an Estimated label.”
Use the team's decision process for a formal approval.

[See the design question](#designer) · [Choose another activity](#start-here)

## QA

**Fictional example · Build 184 · CHECKOUT-42** — Check which results belong to this build.

| Check | Result | Next action |
| --- | --- | --- |
| Exact fee appears before payment | Passed | Keep the evidence for build 184. |
| Estimate has an Estimated label | Failed | Attach a screenshot to the issue. |
| Pricing service unavailable | Untested | Test checkout without a service response. |

For your project, use these steps.

1. Open the [build report](#team-links).
2. Match the build number before using its results.
3. Identify the first failed or untested check.

[See the acceptance criteria](#product) · [Choose another activity](#start-here)

## Manager

**Fictional example · CHECKOUT-42** — The missing estimate label blocks release.
The checkout developer owns the fix. QA can prepare the offline test now.
Product will review the wording on 15 December 2026.

For your project, use these steps.

1. Open the [delivery report](#team-links).
2. Find the blocked outcome, owner and next review date.
3. Ask the owner which work can continue.

[See the build results](#qa) · [Choose another activity](#start-here)

## Designer

**Fictional example · CHECKOUT-42** — An estimate looks identical to a confirmed fee.
The open question is whether a visible label also needs a screen reader announcement.

For your project, use these steps.

1. Open the [design and screenshots](#team-links).
2. Compare the confirmed, estimated and unavailable states.
3. Share the unresolved behaviour with Product.

[See the story](#product) · [Choose another activity](#start-here)

## Developer

**Fictional example · CHECKOUT-42** — Verify the estimate label on the build that QA tested.
Check the agreed wording before changing the interface.

For a new project, [choose a setup](#choose-a-setup).
For a checkout with a lock file, [check or resume setup](#join-or-resume-this-project).

For an existing Team profile without a lock file, confirm the repository with the organiser first.

1. Open the [Tugboat setup instructions](https://github.com/selcukyucel/tugboat#set-up).
2. Run `tug init` in the application repository.
3. Select **Develop a change** if the activity menu appears.
4. If **How will you use Tugboat?** appears, select **I am joining a project that already uses Tugboat.**
5. Select **Connect to an existing Team repository** if prompted.

Check team policy and tool approval separately from local hook trust.
Trust a hook only after reviewing the commands it runs on your machine.

If prompted, type `y` to enable automatic Tugboat updates. Press Enter to keep manual updates.
The update choice applies across projects on your machine. Tugboat remembers your choice.
Run `tug update --auto-status` to check it. Run `tug update --no-auto` to disable automatic updates.

If onboarding stops, run `tug init --resume` in the same app folder.
Use `tug init --check` to see the next step without changing any files.

[See the test plan](#qa) · [Choose another activity](#start-here)

## Create guidance

Guidance is what your team and coding tools should know before they change the app.
Start from what you have. Every step previews first, and nothing becomes active by itself.

| You have | First step | Full steps |
| --- | --- | --- |
| One application | Ask the coding tool to **bootstrap this repository and help me create its Project layer** | [Project guidance](https://github.com/selcukyucel/tugboat#create-project-guidance-from-findings) |
| An idea and no code | Run `tug bootstrap interview` | [Start without code](https://github.com/selcukyucel/tugboat/blob/main/docs/bootstrap.md#start-without-code) |
| Several applications of one product | Run `tug bootstrap team FILE` | [Compare applications](https://github.com/selcukyucel/tugboat/blob/main/docs/team-bootstrap.md) |
| A standards document for many teams | Run `tug bootstrap organisation FILE` | [Organisation guidance](https://github.com/selcukyucel/tugboat/blob/main/docs/organisation-bootstrap.md) |
| Instructions that coding tools already read | Run `tug bootstrap import --path PATH` | [Import guidance](https://github.com/selcukyucel/tugboat/blob/main/docs/bootstrap.md#import-existing-guidance) |

Before you accept a finding, see who should own it.

- Run `tug bootstrap classify RUN` for [a suggested owner and type](https://github.com/selcukyucel/tugboat/blob/main/docs/finding-routes.md).
- Run `tug bootstrap report RUN` to [review every finding on one page](https://github.com/selcukyucel/tugboat/blob/main/docs/assessment-report.md).

Then keep it useful.

1. Run `tug bootstrap gaps` to [find missing and stale guidance](https://github.com/selcukyucel/tugboat/blob/main/docs/guidance-gaps.md).
2. Run `tug bootstrap refresh` after a change to [reassess what it affects](https://github.com/selcukyucel/tugboat/blob/main/docs/bootstrap.md#reassess-a-change).
3. Run `tug bootstrap promote FILE` to [share one resource](https://github.com/selcukyucel/tugboat/blob/main/docs/promotion.md) without breaking applications that pin it.

A suggestion, an approved draft, a merged change and an installed version are different things.
An owner approves each change in its own repository. This page grants no approval.

[Choose another activity](#start-here)

## Explore

**Fictional walkthrough · CHECKOUT-42 · Build 184**

A customer sees a delivery fee before payment. The amount can still change.
Can the customer tell an estimate from a confirmed fee?

Choose a scenario. Use Tab to move between links and Enter to follow a link.
All choices and reports are on this page. Only the links marked **Real setup** leave the example.
You need no installation, checkout, account, model or private data.
The example runs no commands, collects no events and changes no tasks, settings, approvals or tracker records.

- [Solo app](#fictional-solo-app) — I work independently. Project provides the app’s test command.
- [Shared payment guidance](#fictional-team) — We share guidance across several repositories.
- [Mandatory review](#fictional-organisation) — We manage standards across multiple teams.

### Fictional solo app

**CHECKOUT-42** · The app shows **Delivery £4.00** for both a confirmed fee and an estimate.

- **Test command** — Project defines `swift test` in `.tugboat/config.yaml`.
- **Payment terms** — The Project glossary says to mark a provisional fee **Estimated**.
- **Review** — Core and Project supply no shared review requirement in this example.

[Investigate the solo label](#fictional-solo-label) · [Try skipping review in the solo app](#fictional-solo-review) · [Restart](#explore)

#### Fictional solo label

The app formats the amount correctly but ignores the estimate flag.
The customer needs to see **Estimated delivery £4.00** until the fee is final.
The correction belongs in this app and its label test.

[Open the fictional solo report](#fictional-solo-report) · [Restart](#explore)

#### Fictional solo review

There is no shared approval to skip or grant. The failed label check still blocks this release.
A local test result only describes what the app displayed.

[Open the fictional solo report](#fictional-solo-report) · [Restart](#explore)

#### Fictional solo report

**CHECKOUT-42 · Build 184 · Illustrative local results only**

| Check | Result | Reason | Next action |
| --- | --- | --- | --- |
| Confirmed fee | Passed | The screen showed £4.00 before payment. | Keep this case in the local tests. |
| Estimate label | Failed | The estimate looked final. | Add Estimated to the provisional fee. |
| Release | Blocked | The app still fails the label check. | Retest the corrected screen before release. |
| Pricing offline | Untested | No offline result was recorded. | Simulate a missing price response. |

[Real setup for a solo app](https://github.com/selcukyucel/tugboat#start-without-a-team) · [Restart](#explore)

### Fictional Team

**CHECKOUT-42** · The web app says **Estimated delivery £4.00**. The mobile app says **Delivery £4.00**.

- **Test command** — Project defines `swift test` for the mobile app in `.tugboat/config.yaml`.
- **Payment terms** — The Team glossary supplies **Estimated** to both applications.
- **Review** — This Team shares terminology. It sets no mandatory review requirement in this example.

[Investigate the Team label](#fictional-team-label) · [Try skipping Team review](#fictional-team-review) · [Restart](#explore)

#### Fictional Team label

The web app follows the shared glossary. The mobile app omits **Estimated**.
The mobile formatter needs a correction. Changing the glossary would also affect the web app.

[Open the fictional Team report](#fictional-team-report) · [Restart](#explore)

#### Fictional Team review

The glossary defines the wording. It grants no approval.
Skipping a discussion leaves the two apps inconsistent. The mobile label still needs a fix.

[Open the fictional Team report](#fictional-team-report) · [Restart](#explore)

#### Fictional Team report

**CHECKOUT-42 · Build 184 · Illustrative comparison only**

| Check | Result | Reason | Next action |
| --- | --- | --- | --- |
| Confirmed fee | Passed | Both apps showed £4.00 before payment. | Keep both examples for comparison. |
| Estimate label | Failed | Only the web app used Estimated. | Correct the mobile formatter. |
| Release | Blocked | The mobile wording conflicts with the Team glossary. | Compare both apps after the fix. |
| Pricing offline | Untested | Neither app has an offline result. | Check both apps without a price response. |

[Real setup for shared Team guidance](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#attach-or-change-a-shared-source) · [Restart](#explore)

### Fictional Organisation

**CHECKOUT-42** · The checkout app needs a label fix and an independent security review.

- **Test command** — Project defines `swift test` in `.tugboat/config.yaml`.
- **Payment terms** — The Project glossary calls a provisional fee **Estimated**.
- **Review** — Organisation makes `security-review` mandatory for this app. No Team repository is involved.

[Investigate the governed label](#fictional-organisation-label) · [Try skipping mandatory review](#fictional-organisation-review) · [Restart](#explore)

#### Fictional Organisation label

The provisional fee lacks **Estimated**. Correcting the label addresses the display failure.
Even a passing label test cannot supply the missing independent review.

[Open the fictional Organisation report](#fictional-organisation-report) · [Restart](#explore)

#### Fictional Organisation review

Suppose Project sets `security-review` to false. Organisation requires the same check to be true.
Tugboat rejects the conflicting override before installation because Project cannot weaken a mandatory requirement.
Choosing Product, QA, Manager, Designer or Developer changes the activity. It cannot remove this requirement.
The fix is to remove the override and obtain an independent review. This example grants no approval.

[Open the fictional Organisation report](#fictional-organisation-report) · [Restart](#explore)

#### Fictional Organisation report

**CHECKOUT-42 · Build 184 · Illustrative results under the mandatory policy**

| Check | Result | Reason | Next action |
| --- | --- | --- | --- |
| Confirmed fee | Passed | The screen showed £4.00 before payment. | Retain the confirmed fee test. |
| Estimate label | Failed | The screen omitted Estimated. | Correct the label and retest. |
| Security review | Blocked | No independent review exists. The conflicting override cannot replace it. | Remove the override and obtain the required review. |
| Pricing offline | Untested | No test covered a missing price response. | Check the unavailable state. |

[Real setup for Organisation standards](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#use-organisation-without-team) · [Restart](#explore)

## For maintainers

Replace the empty entries under [Team links](#team-links) through a reviewed pull request.
Use dated links that the intended readers can access. Keep private evidence in its original system.
For readers who only use the tracker, share an approved summary there under the tracker's access controls.

[Choose another activity](#start-here)
