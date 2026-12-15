# Start here

[Project overview](../README.md) · Guide updated 13 December 2026

Choose what you want to do first. You can switch roles at any time.
You only need a browser to read this guide.
Bookmark the link for your activity to continue later.

| I want to… | Start with |
| --- | --- |
| Clarify a requirement | [Product](#product) |
| Check a build | [QA](#qa) |
| Find a blocker | [Manager](#manager) |
| Review a screen | [Designer](#designer) |
| Change the app | [Developer](#developer) |
| Understand the project | [Explore](#explore) |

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

1. Open the [build report](#team-links).
2. Match the build number before using its results.
3. Identify the first failed or untested check.

[See the acceptance criteria](#product) · [Choose another activity](#start-here)

## Manager

**Example · CHECKOUT-42** — The missing estimate label blocks release.
The checkout developer owns the fix. QA can prepare the offline test now.
Product will review the wording on 15 December 2026.

1. Open the [delivery report](#team-links).
2. Find the blocked outcome, owner and next review date.
3. Ask the owner which work can continue.

[See the build results](#qa) · [Choose another activity](#start-here)

## Designer

**Example · CHECKOUT-42** — An estimate looks identical to a confirmed fee.
The open question is whether a visible label also needs a screen reader announcement.

1. Open the [design and screenshots](#team-links).
2. Compare the confirmed, estimated and unavailable states.
3. Share the unresolved behaviour with Product.

[See the story](#product) · [Choose another activity](#start-here)

## Developer

**Example · CHECKOUT-42** — Verify the estimate label on the build that QA tested.
Check the agreed wording before changing the interface.

1. Open the [Tugboat setup instructions](https://github.com/selcukyucel/tugboat#set-up).
2. Run `tug init` in the app repository.
3. Choose **Develop a change** if the activity menu appears.
4. Review the automatic update choice if prompted.
5. Follow the permission prompts for your tool.

Type `y` to enable automatic Tugboat updates. Press Enter to keep manual updates.
The update choice applies across projects on your machine. Tugboat remembers your choice.
Run `tug update --auto-status` to check it. Run `tug update --no-auto` to disable automatic updates.

If onboarding stops, run `tug init --resume` in the same app folder.
Use `tug init --check` to see the next step without changing any files.

[See the test plan](#qa) · [Choose another activity](#start-here)

## Explore

Start with the [project overview](../README.md). The repository name identifies your team.
Read the [team decisions](../decisions/) to learn why the team made earlier choices.
If no reports exist yet, use the checkout examples above to try each activity.

**For maintainers** — Replace the empty entries under [Team links](#team-links) through a reviewed pull request.
Use dated links that the intended readers can access. Keep private evidence in its original system.
For readers who only use the tracker, share an approved summary there under the tracker's access controls.

[Choose another activity](#start-here)
