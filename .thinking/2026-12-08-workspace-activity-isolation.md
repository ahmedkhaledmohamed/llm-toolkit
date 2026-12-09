# Workspace activity isolation

## Problem Framing
The user clarified that activity capture must follow the originating editor workspace. Separating accounts or repositories alone would still allow unrelated activity from another workspace to enter the queue.

## Approach
The AI assistant revised capture to require an exact workspace root set and bind persisted state to that workspace. Reconciliation now refreshes only previously observed PRs rather than discovering authored PRs across an account.

## Key Decisions
The user approved a work review inbox and a separate local personal queue. Source host/account classification remains independent of workspace identity, and document destinations can remain unmapped until reviewed.

## Outcome
The revised implementation includes a Cursor event adapter, isolated scheduling previews and tests for missing, mixed and cross-workspace roots. New agent-created worktrees use workspace-local targets, with a creation helper and a guard for ordinary Git commands; real nested worktrees retain their parent workspace identity. Installation and activation remain subject to reviewed configuration, exact-diff approval and live runtime verification.
