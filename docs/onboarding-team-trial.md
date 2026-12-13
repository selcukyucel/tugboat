# Onboarding trial · Phase 4

**13 December 2026 · [Tugboat 0.73.0](https://github.com/selcukyucel/tugboat/releases/tag/v0.73.0) · Live sessions open**

Can five people each finish one activity without coaching? [The onboarding plan](onboarding-plan.md#delivery-and-acceptance) defines the five roles.

## Rehearsal results

The isolated installation from the public tag matched release commit `f91083d`.
All 1,159 release tests passed. No automated run counts as a volunteer session.

| Check | Result |
|---|---|
| First organiser | The organiser command created the sample team folder and included the guide. The team check found zero problems. It warned that the project profile awaits the first init. |
| Joining developer | The test paused after repository setup and resumed in a new terminal process. A simulated Codex session verified sync and a command check. Git showed no app changes. |
| Readers | The public README links to the example guide. Each of the three activities reached its own example in the installed release. |
| Existing team | The read-only check found files from an earlier release and a sync-only Codex setup. The private team README had no guide. A local preview preserved the existing README. |

The existing team's browser trial needs a reviewed guide. Keep the public example separate from any private material.
Live permission prompts, participant access and independent completion remain untested.

## Run one session

1. Invite one volunteer who has not tried this activity.
2. Ask for permission to record anonymous timing and usability notes.
3. Give the volunteer only their starting point and task from the table.
4. Start timing when they open the starting point.
5. Let them use the supplied instructions without coaching.
6. Stop timing at the first useful result, a request for help or withdrawal.
7. Record the outcome, elapsed time, repeated prompts and first point of difficulty.
8. Ask which step they would change.
9. Remove private details before saving notes.

Keep results separate for the example and the live project. Use five different participants.
A participant can decline permission or stop at any time. Discard their notes if they withdraw.
Record only a category for a blocker. Never collect screen recordings, names, private task text, credentials or command logs.

## Participant tasks

Use the [sample team README](https://github.com/selcukyucel/tugboat/blob/v0.73.0/src/tugboat/starter/README.md) for a rehearsal.
For the live reader trial, provide the approved team README. A missing guide or denied access counts as a blocker.
Use a disposable project for setup. Get separate consent before using a live app checkout.
Do not ask participants to grant trust, publish changes, sign decisions or send messages for this trial.

| Participant | Starting point | Task to give the participant |
|---|---|---|
| First organiser | [Tugboat README](https://github.com/selcukyucel/tugboat/blob/v0.73.0/README.md) and an empty local folder | Prepare a sample team folder. Show where a new teammate would begin. |
| Joining developer | [Setup instructions](https://github.com/selcukyucel/tugboat/blob/v0.73.0/README.md#set-up), test app and team address | Join the project. Pause before connecting a tool. Return and show what still needs attention. |
| Product | Team README in a browser | Find a requirement that needs clarification. State the question you would ask. |
| QA | Team README in a browser | Identify the build, one failed check and one untested case. |
| Manager | Team README in a browser | Identify the blocker, the owner and the next review date. |

## Observer notes

Use **Independent**, **Help needed** or **Blocked**. Mark a repeated question only when the person already answered it.
A correct report that trust remains unverified is a useful developer result. Record permission tests separately.
If a person needs help, finish the timed attempt before offering support. Record any later attempt separately.

| Activity | Outcome | Time to first result or stop | Repeated prompts | First difficulty |
|---|---|---|---|---|
| Organiser | Pending | — | — | — |
| Developer | Pending | — | — | — |
| Product | Pending | — | — | — |
| QA | Pending | — | — | — |
| Manager | Pending | — | — | — |

Keep completed sheets outside the repository. Summarise anonymised findings only.
Leave Phase 4 open until all five activities have independent results. Review blockers before planning new features.
