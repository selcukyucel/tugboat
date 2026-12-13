# Phase 5 intake · Provisional

Checked 2026-12-13T19:51:18Z. No question blocks the design.

## Facts

- The owner wants reusable team guidance and dated repeat runs. (.north-starr/phase-5-brief.md)
- Normal onboarding, updates and sync must never start a scan. (docs/onboarding-plan.md)
- Tugboat already routes notes by app and path. (src/tugboat/knowledge.py)
- The current reviewer checks a task change. Its output affects task records. (src/tugboat/analysis.py)
- The original skill inspects all modules and writes tool configuration. (.north-starr/phase-5-brief.md)
- The owner wants earlier and newer implementations of the same use case identified during gradual migration. (.north-starr/phase-5-brief.md)
- Only accepted decisions in the applicable repository or project supply decision guidance. (src/tugboat/decisions.py)
- Rules distinguish adoption from strength. (src/tugboat/rules.py)

## Inferences

- A reviewed finding can use the current note format. (.north-starr/check_examples.py)

## Assumptions

- A maintainer can choose one registered app and one local commit. (docs/onboarding-plan.md)
- A separate session can restrict the model to a screened input packet. (docs/onboarding-plan.md)
- Private local storage can hold resumable progress until review or deletion. (docs/onboarding-plan.md)

## Unknowns

- Who can request a scan and own its findings for each app? (docs/onboarding-plan.md)
- Which isolated tool, model and data region may handle approved source? (docs/onboarding-plan.md)
- What limits on time, cost and incomplete coverage should stop the first pilot? (docs/onboarding-plan.md)

## Deferred

- Team review and distribution belong to Phase 6. (docs/onboarding-plan.md)
- Shared timestamps and intentional repeat runs belong to Phase 7. (docs/onboarding-plan.md)

## Conflicts

None.

## Interfaces and missing details

- Tugboat CLI — captured
- Local Git — large tree limits
- Coding tool and model — identity, isolation, region, quota, model snapshot
- GitHub team repository — reviewers, concurrent requests

## Source hashes

- .north-starr/phase-5-brief.md · sha256:237fa7f79bbe0c3aee9092ed4438ad61f49ed478b57c9d11543c2c78cf3bc94f
- docs/onboarding-plan.md · sha256:19cd68eb39212236fccbcf404abed4953a6b80eb638525b7f9bd70a91e49a790
- .north-starr/check_examples.py · sha256:c52af1ebcdd5808841dcfd612ed4e9cb56c70dda553319c65d83d7f670e20382
- docs/team-repo-contract.md · sha256:9db65f213cc3419553abaa2913c29633aad8bdf5fbc8b1cdd368e54a6e0fab8f
- pyproject.toml · sha256:e50084d154118e99ac984e394ac969729eeee9ab35710fdd63dbd59119662394
- src/tugboat/analysis.py · sha256:7512faeae593511b6b4efdc34ec271d7cbddbc78c69a511d2d7bdc06705c42cd
- src/tugboat/knowledge.py · sha256:e455b1135f83e81c665c934f906db7df677b86b1826146a9f385cee202b8ec81
- src/tugboat/teampr.py · sha256:a8654c88c0ffc3e93d2b38bd47e98eb1815008795bb38ae8e1a6849f4c132529
- src/tugboat/teamcopy.py · sha256:8e3a271e4e1c0dd9885215bcb5a921b3007a9c76111b3770ce856ff080e6d3ad
- src/tugboat/formats.py · sha256:9f4143d5f782b4626e51925034717a6180727617db9d8a45dde0e556fa7406fa
- src/tugboat/frontmatter.py · sha256:8f08b4328c82d18254b0f3f94edb1ba583b027f6da67f5deb9fca7a08f72a077
- src/tugboat/aiuse.py · sha256:606d4a568aabe66fa33c304c1311fb9e3ca325627640289ca30ca6c517ef6345
- src/tugboat/aitools.py · sha256:842701d8e0bb0ffaf4db4b83095be4d07851be539089df2289b69efe450f6857
- src/tugboat/strict_json.py · sha256:2b814d9c31cda559b081453aab138cd9d85a762cd2ed1fb7c0590b2ddbd0d01a
- src/tugboat/secretscan.py · sha256:ec1e370513e99cdd741152f4a1d84ab41ccd63e877a8f438874435f131d867c8
- src/tugboat/gitrun.py · sha256:fde7087a99697b735dc9947a8fd2df297b6bf18b53090119712cacaca52106af
- src/tugboat/profile.py · sha256:ca4ba8e245aa6dbb6877fac7be3749584925f3fccf813700d3b51add99e28474
- src/tugboat/sync.py · sha256:a19f863611ff10733ef29967980e1cbcb1e7130e6914a214c0ae6d4351de3f5b
- src/tugboat/decisions.py · sha256:89d26c9aa1894c8a34e6b8104f8bff28f0ed7115c7e0c89df6daa93b2ec364c8
- src/tugboat/rules.py · sha256:e3551377df5fbe74c920ee70ba57ba6d854b1fc67bf017bade26381f44f2c686
- src/tugboat/starter/decisions/README.md · sha256:6adc7d1105f7cf160555096231e19e946f5cc35a2b01f41e6afcdb0998bee996
- src/tugboat/starter/policies/README.md · sha256:1d215982445b2dc4f2b73adf40306c017e38e5a5b890717263d058b6b1bd5c9f

Design only. Human review is pending. No scan, publication or implementation is authorised by this proposal.
