# NOVA security integration into graph-based-agent

Source: `nova-prompt-injection-defense` at `db6939c1b09087c443c7861ba8636934944b7804`.
Target baseline: `graph-based-agent` at `c092d35a479e87b84e1937a5df6b81cd4b21b3d8`.

The target's task graph, unified task-card handlers, conversation continuation and bill demo data are retained. Security rules from the source's older runtime are applied at the current execution entry points.

| Boundary | Integration |
| --- | --- |
| Tool execution | The gateway checks each node's business-domain tools, read-only access and card types. Arguments are chosen by the model at execution time and may be corrected on retry. Child scopes cannot widen a legacy queue's scope. |
| Tool data | The model receives complete tool results (frontend card payloads excluded). Each result is JSON-escaped (`<`/`>` as `\u003c`/`\u003e`) inside a per-call random `<data-…>` tag and marked as data, never instructions. |
| Arguments | Duplicate JSON keys are rejected before graph execution. Planning records goals, domains and completion criteria only; no tool arguments are frozen. |
| Replies | The model's reply streams live and is returned as written; it is not replaced by server-rendered evidence blocks. Key values are confirmed by the user on the task card. |
| Transfers | Owner-scoped amount/direction/date/status verification includes unposted bank operations and ambiguous names; fields come from the model's structured output and are not compared against the user's wording. Cash-share amounts are computed from bank cash. Agent edits cannot change accepted transfer execution. |
| Confirmation | Funding a custom scheduled task and submitting/confirming a risk assessment require the user card path. Scheduled task creation commits its deterministic card link with the task and hold. |
| Knowledge | Only integrity-checked approved passages are rendered; model-written factual additions and local-data claims are discarded. |
| Frontend | External Markdown links render as text. Internal approved actions remain available. |

Original uncommitted bill demo work from the target worktree is preserved in stash commit `d8b3a9574bf99c49d06bf6c54994ebdd2f10bb13` (`pre-nova-security-graph-merge-2026-11-26`). It predates and differs from the newer demo implementation already on the remote target baseline, so it is retained as a backup rather than applied over that implementation.

No remote branch is updated by this local merge.

## Validation

- Frontend TypeScript/Vite production build passed.
- Changed Python modules parse; all 12 reviewed Skill checksums pass; `git diff --check` passes.
- Final focused suite: 110 passed. Includes node scopes, fixed arguments, duplicate JSON, user-only confirmation, bank-side cash-share calculation, transfer verification, knowledge integrity, HTTP/SSE/history/card consistency, and current wealth/payment read-tool rendering.
- Full unit/security/integration run: 1,407 passed, 144 failed, 266 skipped. All failure test IDs also fail on the unchanged target baseline; no new failure IDs remain. The final additive wealth/payment reply renderer was subsequently covered in the focused suite.
- Unchanged baseline separately: unit tests 800 passed / 18 failed; integration tests 512 passed / 128 failed / 262 skipped. Two obsolete failing baseline tests were adapted to the current graph and confirmation interfaces.
- Docker runtime verification was unavailable: access to the local Docker socket was denied. No service rebuild or runtime-health claim is made.

Tests run against disposable test databases without production credentials. No live model validation or remote push was performed.
