# Release checks

Use the release procedure in the README. Run only offline tests for releases.
Do not launch VS Code or other installed coding hosts for release verification.
Do not enable optional host tests or run them separately to clear skips.
Never access the macOS Keychain or approve credential prompts.
Use a publishing method that does not use Keychain. Stop before publishing if none is available.
