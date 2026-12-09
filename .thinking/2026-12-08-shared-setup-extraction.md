# Shared setup engine and local Git projects

## Problem Framing
The user approved extracting reusable setup execution from the owner-specific repository and clarified that a new user should receive a local Git setup project, with a remote optional.

## Approach
The assistant moved generic profile execution into the shared toolkit and replaced embedded owner defaults with explicit profile inputs. A direct initializer creates a local versioned setup project, installer lock and instructions without requiring private repository access.

## Key Decisions
Profiles own identities, account expectations, source selections and policy assets. Initialization stages only generated setup files for review, never commits or pushes automatically, and preserves existing repository state; credentials and runtime data stay excluded.

## Outcome
Local fixtures cover an independent user's identity, source and project lifecycle, alongside the owner's wrapper regression tests. Temporary rehearsals use actual pinned public components while leaving live accounts, native activation and second-machine behavior unverified.
