## investigation
Identify the actor, preconditions, invariant (what must stay true) and observable outcome for each material change.
Compare base and candidate. Trace callers through the entry point, state transitions, storage and downstream consumers.
Follow errors and cancellation. Try a counterexample. Look for contradictory evidence.
Check assertions, mock behaviour and omitted cases. Could the test pass with the requirement broken?
Check relevant latency, resource release, diagnostics and dependency changes.
Report observations, gaps and next checks only. Omit private reasoning.

## migrations
Open data from each supported version. Check defaults, partial writes and restart after interruption.
Trace rollback with the old reader. Check data loss, locking time and recovery signals.

## payments
Replay a request after a timeout that follows capture. Verify one stable idempotency key per purchase.
Compare provider and local records after retries and duplicate callbacks. Check reconciliation for missing receipts.

## authentication
Trace identity and permission checks at the protected operation. Try an expired session, a different owner and a revoked role.
Check denial before side effects. Check logs for exposed credentials.

## ui
Leave and reopen the screen during a load. Check for stale state, lost focus and retained observers.
Check accessibility labels, reading order and large text in loading, error and success states.

## async
Cancel before and after each suspension. Reverse completion order for concurrent requests.
Check for late writes, swallowed cancellation, races and resources that survive their owner.

## models
Trace every reader and writer of the shared model. Compare defaults, nullability and serialized values.
Check old cached objects and downstream consumers that still expect the previous shape.

## api
Replay old clients against the new response and new clients against the old endpoint.
Check version negotiation, missing fields, status codes, error decoding and retry limits.

## analytics
Check consent before collection and again before sending queued events. Revoke consent while offline.
Replay navigation and retries. Verify one event per action and no personal data in diagnostics.

## dependencies
Compare direct and transitive versions, permissions and supported platforms.
Check startup cost, memory use, resource cleanup and observable failure when a dependency is unavailable.
