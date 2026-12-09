# Activity review installation

## Problem Framing
The user requested a reproducible activity-review setup across environments, with reusable code separated from workflow instructions and private bindings.

## Approach
The assistant added a pinned-source bundle exporter, offline installation preflight, disabled workspace binding and file/configuration diagnostics. A complete companion skill can be included with content hashes and source revisions so the destination needs no source-repository access.

## Key Decisions
The engine remains independently maintained, while an owner-specific bootstrap coordinates the selected repositories and profiles. Setup preserves differing existing files, leaves hooks/schedules as previews and makes no authentication or private-content transfer decisions.

## Outcome
Isolated checks exercise source pinning, relocation without source checkouts, complete skill resources, tampering/refusal, idempotence, path quoting and disabled activation. Native runtime behavior and another physical machine remain separate verification steps.
