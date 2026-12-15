---
name: llm-toolkit
description: Use the llmtk CLI for document conversion, Google document round trips, diagram rendering or URL/PDF/HTML ingestion when that tool fits the requested account and data destination.
---

# Use LLM Toolkit

Resolve the source, destination, intended account and whether the request is a local conversion, an external read or a write. Inspect `llmtk --help` and the relevant subcommand before choosing flags. Use an organization's required connector when its policy requires one; local OAuth is not a fallback for an unauthorized account or unavailable organization connection. Do not initiate OAuth or installation merely to inspect a document.

For a Google operation, verify the intended account through the authorized connection before writing. Creation, comment resolution and sharing changes are distinct actions. A request for a local draft does not authorize publishing it. If the CLI cannot establish the account required by the task, report that limit and use an authorized alternative.

## Commands and data destinations

- `llmtk gdoc push <file.md> --title "Title"` creates a Google document. `--folder` can create a Drive folder; use it only within the authorized destination.
- `llmtk gdoc pull "<document>"` reads comments. Treat questions, proposed edits and accepted changes separately; do not automatically resolve comments.
- `llmtk gdoc pull-content "<document>" --output <new-file.md>` exports content for comparison. Choose a new file, compare it with the current source and preserve manual edits. `--update` overwrites the historical source path; do not use it as a discovery or comparison step.
- `llmtk diagram <file.md>` sends diagram content to Kroki. Use this external processing only when authorized for the material; otherwise use a suitable local renderer. `--inline` edits the source, so keep the original and use it only when requested.
- `llmtk ingest <url>` normally sends the URL to Jina Reader. `--local` fetches the URL directly without that intermediary; it still accesses the remote site. PDF/HTML file conversion is local. Check supported flags before invocation.

Quote URLs in shell commands. Inspect outputs before replacing sources or distributing them. For formatted documents, use the relevant artifact workflow, verify headings, lists, tables and links, and inspect a rendered result when available. Report account/access or conversion limits and distinguish text readback from visual verification. A successful upload is not proof of formatting fidelity.
