# Capture activity from the actual runtime

## Problem Framing
The user expected daily work to enter a workspace-specific review queue, but the initial pilot only recognized a narrow editor-shell PR event. Document updates and work performed through a different agent runtime produced no records, while native delivery had never been verified.

## Approach
The assistant checked the current runtime contracts and added separate post-tool adapters, metadata-only document receipts and an explicit handoff for browser outcomes. Account receipts, workspace checks and source allowlists precede automatic document capture; no conversation or document bodies are retained.

## Key Decisions
Runtime health distinguishes received events from accepted outcomes, and configuration alone is not described as proof of delivery. Native trust and existing approval gates remain under user control; project-hook setup is additive, and worktree conflicts preserve the worktree while reporting incomplete capture setup. Artifact observations remain separate from the hosted PR-only import protocol and human publication approval.

## Outcome
Offline tests cover the supported envelopes, account drift, failed or partial operations, deduplication, private storage, database contention and real Git-worktree setup. A portable rehearsal uses fictional events and explicitly does not establish live runtime capture. Source publication and live configuration changes await the exact-diff checkpoint; native trust and a controlled event remain required.
