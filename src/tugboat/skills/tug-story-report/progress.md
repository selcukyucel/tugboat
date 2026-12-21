# Progress and overlapping work

Use the latest available local records at request time. Report their timestamps and any gaps. No remote pagination applies.

1. For cross-platform progress, run `tug stories progress SHOP-123` with the exact story key.
2. For possible duplicate work, run `tug task overlap SHOP-123 --path Sources/Checkout.swift` in the relevant checkout.
3. Repeat `--path` for each planned file. Omit this option when no path is known.
4. Add `--session ID` only for this chat's hook-supplied ID.
5. Report the available evidence and its limits. Never assume another session is still active.

Both commands use local records. They work without a tracker connection. Use full GitHub issue keys on GitHub.
A recorded pull request or QA handoff cannot establish approval or passing QA. Missing records cannot establish unfinished work.
Overlap warnings are advisory. Never change a claim or repository in response to a warning.
