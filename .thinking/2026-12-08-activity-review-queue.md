# Activity review queue

## Problem Framing
The user requested a portable way to capture daily work activity and prepare relevant document updates while preserving work/personal and private/public boundaries. Each proposed update must remain subject to explicit human approval.

## Approach
An AI assistant implemented a standard-library local queue with explicit source and destination mappings, authenticated read-only PR reconciliation, versioned proposals and a local Markdown adapter. The user selected a daily review model with event capture and reconciliation before review.

## Key Decisions
The user retained approval before publication and required separation of concerns. The implementation keeps each domain/account in separate private state, leaves unknown destinations unmapped, preserves edited drafts and decisions, and invalidates approvals when reviewed facts or destination text change.

## Outcome
Offline checks cover classification, source-account verification, deduplication, reconciliation failures, exact approval, local worktree application and review cadence. Runtime hooks and scheduling are prepared for review rather than installed; live source verification and destination selection remain activation steps.
