# LLM Toolkit contributor guidance

This repository owns the `llmtk` conversion CLI and separate agent utilities. Read README.md and the relevant tool's maintained source; do not treat a source update as a package release or live installation.

- `llmtk/cli.py` registers lazy-loaded subcommands. Conversion implementations live under `llmtk/`; Google authentication is shared through `llmtk/gdoc/auth.py`.
- `tools/activity-review/` owns workspace-bound capture, local proposals and runtime adapters. Keep source identity, workspace origin, observation, approval and publication distinct. Diagnostics must not initialize or migrate state.
- `tools/workspace-setup/` owns generic profile execution. Profiles own component pins, identities and local policy. Keep credentials, private bindings and content outside portable source. Preserve preview, conflict refusal and explicit activation boundaries.
- `tools/agent-tab/` is a standalone utility. Do not add dependencies or a service merely to update terminal status.
- `skills/` contains self-contained runtime installation templates. Preserve account routing, original files and external-processing boundaries in both templates. An organization-required connector cannot be replaced with local OAuth. Verify the intended account before writes and report when the tool cannot establish it.

Follow the owner's feature-worktree, exact-diff, sanitized contribution-record and publication policy. Preserve unrelated changes. Package releases, live hook activation, authentication and deployment require their own applicable authority; tests must not exercise real accounts or production actions.

Use Python 3.9+ for existing standalone tooling and preserve supported versions. Run the affected existing tests in disposable local boundaries. The setup CI runs `python3 -m unittest discover -s tools/workspace-setup -p 'test_*.py'` and `python3 -m unittest discover -s tools/activity-review -p 'test_*.py'`. Match validation to the changed component; fixture success is not native runtime or account acceptance.

Before transmitting material, inspect its destination: diagram rendering can send content to Kroki, URL ingestion can send a URL to Jina, and Google commands use the configured Google account. Preserve manual edits during round trips and distinguish content readback from actual formatting verification. Do not recreate or publish a document as a formatting-repair side effect.
