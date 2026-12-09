# Tech radar

The team's view of the libraries its apps use: `radar.json`.

```json
{"schema": "tug.radar/1",
 "entries": [{"name": "Alamofire", "ecosystem": "swiftpm", "ring": "adopt", "platform": "ios", "reason": "Our HTTP client."}]}
```

| Field | Meaning |
|---|---|
| `name` | SwiftPM: the package identity or its repository URL. CocoaPods: the pod name. Maven: `group:artifact`, or `group:*` for a whole group. |
| `ecosystem` | `swiftpm`, `cocoapods`, or `maven` |
| `ring` | `adopt` (use it), `trial` (use it with care), `assess` (ask first), or `hold` (do not add it) |
| `platform` | `any`, `ios`, `android`, or `general` |
| `reason` | Why, in one or two sentences |

The code analysis reports a dependency on `hold` that a change adds. A dependency on `assess`, or not named here, is reported to the developer, and is not a finding. Nothing is blocked.

Change the radar through a pull request.
