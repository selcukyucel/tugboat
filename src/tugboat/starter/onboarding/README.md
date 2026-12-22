# Start here

**[Join or resume this project](#join-or-resume-this-project)** · [Choose a setup](#choose-a-setup) · [Explore CHECKOUT-42](#explore)

[Project overview](../README.md) · Guide updated 22 December 2026

You only need a browser to read the fictional CHECKOUT-42 example.
You can try every activity without installing tools, signing in to a tracker or requesting permissions.
Bookmark an activity to return later.

| I want to… | Start with |
| --- | --- |
| Clarify a requirement | [Product](#product) |
| Check a build | [QA](#qa) |
| Find a blocker | [Manager](#manager) |
| Review a screen | [Designer](#designer) |
| Change the app | [Developer](#developer) |
| Understand the project | [Explore](#explore) |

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

1. Run `tug init --check` in the application folder with [Tugboat installed](https://github.com/selcukyucel/tugboat#set-up).
2. Follow the [checkout instructions](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#open-an-existing-checkout) to verify source approvals.
3. If local files are missing or setup stopped, run `tug init --resume`.
4. Run `tug init --check` again.

## Choose a setup

Starting a new project? Choose what you need to share.
Each option starts with Tugboat's built-in rules (Core) and your application in Git.
The counts exclude the application repository.

| What do you need? | Minimum setup | Extra repositories | Next step |
| --- | --- | --- | --- |
| Work alone | Core only | 0 | [Start locally](https://github.com/selcukyucel/tugboat#start-without-a-team) |
| Share guidance for one application | Core and Project files in the application | 0 | [Add Project guidance](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#add-project-guidance) |
| Share knowledge across repositories | Core and a Team repository | 1, or 2 if Team requires a parent Organisation | [Connect a Team](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#attach-or-change-a-shared-source) |
| Apply organisation standards | Core and an Organisation repository without Team | 1 | [Connect an Organisation](https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md#use-organisation-without-team) |

Each Team or Organisation source needs independent approval before use.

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

**Example · CHECKOUT-42** — The customer must see the delivery fee before paying.
The pricing service can return an estimate. The story leaves the wording for estimates open.

For your project, use these steps.

1. Open the [story](#team-links).
2. Compare the acceptance criteria with the proposed wording.
3. Ask the story owner whether an estimate is acceptable.

A useful reply might be “Show an estimate only when the amount has an Estimated label.”
Use the team's decision process for a formal approval.

[See the design question](#designer) · [Choose another activity](#start-here)

## QA

**Example · Build 184 · CHECKOUT-42** — Check which results belong to this build.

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

**Example · CHECKOUT-42** — The missing estimate label blocks release.
The checkout developer owns the fix. QA can prepare the offline test now.
Product will review the wording on 15 December 2026.

For your project, use these steps.

1. Open the [delivery report](#team-links).
2. Find the blocked outcome, owner and next review date.
3. Ask the owner which work can continue.

[See the build results](#qa) · [Choose another activity](#start-here)

## Designer

**Example · CHECKOUT-42** — An estimate looks identical to a confirmed fee.
The open question is whether a visible label also needs a screen reader announcement.

For your project, use these steps.

1. Open the [design and screenshots](#team-links).
2. Compare the confirmed, estimated and unavailable states.
3. Share the unresolved behaviour with Product.

[See the story](#product) · [Choose another activity](#start-here)

## Developer

**Example · CHECKOUT-42** — Verify the estimate label on the build that QA tested.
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

## Explore

Why did build 184 fail? Follow the fictional CHECKOUT-42 story on this page.

1. Read the [delivery fee requirement](#product).
2. Compare the [design question](#designer) with the [build results](#qa).
3. Find the [owner of the blocked release](#manager).
4. Check what the [developer](#developer) must verify.

For real work, return to the [project overview](../README.md) or [team links](#team-links).

**For maintainers** — Replace the empty entries under [Team links](#team-links) through a reviewed pull request.
Use dated links that the intended readers can access. Keep private evidence in its original system.
For readers who only use the tracker, share an approved summary there under the tracker's access controls.

[Choose another activity](#start-here)
