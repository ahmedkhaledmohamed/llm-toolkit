# Activity review queue

Capture selected pull-request candidates and metadata-only artifact outcomes in a private local queue, prepare document changes, and review the exact text before applying. This standalone Python 3.9+ tool uses only the standard library, Git and an already authorized `gh` CLI. It never creates credentials, commits, pushes, merges, sends messages or changes a hosted document.


## Runtime capture, document updates and browser outcomes

The original Cursor PR-only preview does not observe Codex or document/browser work. Current previews support separate local Codex and Cursor contracts. No transcripts, prompts, thoughts, document bodies, raw tool payloads or browser history are stored or scanned. Hosted/cloud tools that do not emit these local events remain outside this adapter.

Google Docs capture is opt-in. Add reviewed source/account bindings to the private configuration using your own domain, account and actual connection names:

```json
{
  "artifact_sources": [
    {"kind":"google-doc", "domain":"work", "account":"example@company.example",
     "hosts":["docs.google.com"], "mcp_tools":["mcp__workspace__execute_write"]},
    {"kind":"web", "domain":"work", "account":"example@company.example",
     "hosts":["hub.company.example"], "mcp_tools":[]}
  ],
  "capture_runtimes": ["cursor", "codex"]
}
```

Before a supported document write, call `gmail.get_profile` through the same connection's corresponding `execute_read` tool. A matching account receipt is valid for one hour in this workspace only. A failed, mismatched or expired receipt prevents automatic document capture. The adapter supports `gdocs.create_document` and `gdocs.update_document`; updates need an applied edit and matching document identity. Partial, failed, no-op and read-only results are excluded. Other services need a separate adapter or explicit outcome handoff. The configured account/domain is policy, not inferred from a Google URL.

Receipts retain the document URL and action. They are observations of runtime results, not an independently verified document revision, proof of document ownership, measured impact or approval to publish. Duplicate tool events are deduplicated using hashes; distinct writes aggregate by artifact and local review day. Raw session/tool IDs are not stored.

Preview and install the native project configuration:

```sh
python3 activity_review.py --config /PRIVATE/config.json hook-preview --runtime codex
python3 setup_activity_review.py hooks --config /PRIVATE/config.json \
  --workspace-root /ORIGINATING/WORKSPACE --runtime codex
```

The installer previews by default; add `--apply` after reviewing the full configuration. Repeat with `--runtime cursor` for that editor. It preserves unrelated gates, privately backs up existing hooks, refuses to rewrite tracked hook files and adds local Git exclusions for untracked generated files. Capture installation does not enable the separate blocking worktree guard, change global hooks or enable scheduling.

**Codex native trust is separate.** Review the exact definitions in `/hooks` or Settings → Hooks. Do not bypass trust or set trusted hashes manually. A listed hook can be skipped until trusted. Independently opened worktrees require their own hook files; `capture_runtimes` opts the workspace's `worktree-add` helper into preparing them. Tracked/custom conflicts are reported without discarding the created worktree. Native trust review can still be needed per project. Existing worktrees are untouched; install into a selected nested worktree with the same explicit `hooks` command.

Use `status` to inspect an existing queue without creating state or migrating its schema. It opens SQLite in read-only mode, verifies the queue identity and does not create a source provider. An absent or incompatible queue is reported as unavailable. Per-runtime health includes received/accepted counts, last-seen time, the last ignore reason and reason counts collected since this version. Older events are not retroactively classified. Accepted outcomes are not expected for every event, so accepted/received is not a delivery-success rate. A controlled native tool call must advance the counter, followed by a real authorized outcome that creates the expected candidate/receipt. Replay tests and `enabled: true` are not proof of native delivery. Out-of-workspace events cannot write activity, identity or health state. Hook database waits are bounded and capture fails open.

```sh
python3 activity_review.py --config /PRIVATE/config.json status
python3 activity_review.py --config /PRIVATE/config.json review
```

Session-start context reminds agents to use an explicit handoff after authorized browser changes and verified account/readback:

```sh
python3 activity_review.py --config /PRIVATE/config.json record-outcome \
  --kind web --url https://hub.company.example/#topics/TOPIC-1 \
  --account example@company.example --action updated \
  --receipt browser-update-1 --workspace-root /ORIGINATING/WORKSPACE
```

Use `--kind google-doc` for a Google Docs browser update. Reuse the receipt key only when retrying that same outcome. This records an agent assertion, not native capture. It never parses arbitrary browser JavaScript. Merely discussed work, failed writes and another workspace's activity must not be recorded. Credentials and unsafe URLs are refused; web query strings are removed.

**Artifact outcomes are local review metadata. They are not included in the Work Hub PR-only `activity-review-v1` packet.** Hosted transfer and source verification remain separate integrations. No receipt imports, approves, applies, schedules or publishes anything. Pinned bootstrap profiles continue to install their selected older component until that activity-engine revision is separately reviewed and repinned.

Runtime contracts: [Codex hooks](https://developers.openai.com/codex/hooks) and [Cursor hooks](https://cursor.com/docs/agent/hooks), consulted 9 December 2026. Codex shell capture uses `PostToolUse`/`Bash`, including nested unified-exec calls from code mode; configured MCP wrappers use `PostToolUse`. Cursor uses `afterShellExecution` and `afterMCPExecution`. Shell capture is asynchronous in Codex; identity/document receipts stay ordered. Session-start context uses each runtime's own output schema. No handlers run on prompts, thoughts or conversation completion text.

## Reproduce this tool in another environment

An owner-specific bootstrap can coordinate the pinned component repositories, skills and local bindings. Otherwise use `setup_activity_review.py` for a standalone, offline-capable installation. This source add-on is not included by `pip install llm-toolkit`; its installer must be present in the exact reviewed source revision you select. The initial file-permission model supports macOS/Linux, the event adapters target local Cursor/Codex, and scheduled-job previews target macOS launchd. Other runtime/platform parity is unverified.

Prepare a bundle from reviewed committed sources on a machine with access to them:

```sh
python3 tools/activity-review/setup_activity_review.py bundle \
  --source /path/to/llm-toolkit --revision REVIEWED_ENGINE_COMMIT \
  --skill-source /path/to/agent-skills --skill-revision REVIEWED_SKILL_COMMIT \
  --output /path/to/activity-review-bundle
```

The command previews by default; add `--apply` to create the bundle. Revisions must be exact 40-character Git commits containing the installer/engine and selected skill. Working-tree edits are not exported. The skill is optional, but when selected its complete directory and supporting resources are included. Preserve the produced bundle directory and reported manifest checksum through a trusted transfer. The archive can be used without Git metadata, source-repository access or an existing Personal/workspace checkout on the destination. Do not execute a transferred installer until the bundle came from your reviewed/trusted source; hashes detect drift relative to that trusted copy, not publisher authenticity.

On the destination, inspect the installation plan, then repeat it with `--apply`:

```sh
python3 /path/to/activity-review-bundle/setup_activity_review.py install \
  --bundle /path/to/activity-review-bundle --checksum REVIEWED_BUNDLE_CHECKSUM \
  --destination /path/to/installed-activity-review
```

Bind each actual editor workspace separately using a private configuration path outside Git. This example uses fictional account/host values and prepares a disabled Personal queue:

```sh
python3 /path/to/installed-activity-review/setup_activity_review.py bind \
  --workspace-root /path/to/Personal --workspace-id personal --domain personal \
  --owner example-user --source-host code.example.invalid --runtime cursor \
  --config /private/config/personal/config.json --state-directory /private/state/personal
```

Again, preview first and add `--apply` only after review. A bundled companion skill installs in the selected workspace's runtime-specific skill directory. Existing differing files stop the entire preflight; local customizations are not replaced. The configuration stays private and disabled; hook/plist files are previews beside it, never active runtime settings or loaded jobs. Use distinct IDs, roots, account/host policy, config and state for Work. `--timezone` and `--review-time` can adapt the local review cadence. Neither account authentication nor source content is copied.

```sh
python3 /path/to/installed-activity-review/setup_activity_review.py doctor \
  --installation /path/to/installed-activity-review --config /private/config/personal/config.json
```

Doctor checks installed hashes, executable availability and configuration only. Authenticate the intended source account separately, review/merge the project hook preview while preserving existing gates, then verify a real event in that workspace before enabling capture. Review a proposed update and its destination before enabling any apply. Scheduling and hosted source adapters remain separate activation steps. Unexpected I/O failure may leave partial new files; inspect before retrying. No setup command starts a daemon, loads a schedule, installs dependencies, modifies global editor settings or publishes an update.

## Workspace and privacy boundaries

Use a separate configuration and state directory for each originating Cursor workspace, work/personal domain and source account. Capture requires the configured canonical workspace roots or real nested Git worktree roots inside them. Missing roots, ordinary unregistered subfolders, another workspace and mixed root sets are rejected before creating state. Changing the shell working directory does not change the originating workspace. A queue cannot be reopened under another workspace/domain/account, stored inside Git, or reached through symlinks. Its directory/database require private permissions. Configure `source_hosts` for the intended domain/account, or use explicit `repositories` as a narrower allowlist. Source hosts permit candidate capture without mapping every repository to a document; repository entries add explicit destination routing. Hosts outside that policy are skipped, even when their commands originated in this workspace. They are never forwarded into another workspace queue. Classification is your reviewed policy: the tool cannot determine an employer's information policy from repository visibility. Do not combine personal and work hosts in a single-domain queue.

PR capture initially records only unverified PR URL candidates. The source reader checks the authenticated login before requesting PR metadata and only verifies PRs authored by that login. Unverified candidates cannot become document proposals. It makes fixed GET requests for title, URL, head revision, open/closed/merged state, draft flag and update timestamp. It does not read PR bodies, code, comments, prompts, environment files or browser history. An open or merged PR is evidence of PR activity; it does not establish deployment, delivery or impact.

Work destinations allow only `work-private`. Personal destinations allow `personal-private` or `public`; public approval additionally requires an explicit sanitization review. A work queue cannot export to a public destination. Personal packets cannot use the work review interface. Do not attach work accounts or work repository mappings to a personal queue.

## Configuration

Copy `example.json` outside source control, replace every placeholder and leave capture/scheduling disabled until mappings are reviewed. Keep real URLs, document paths and account inventories in private runtime configuration. No tokens belong in config.

Set `workspace` to a stable local ID and the exact root set of the intended Cursor window, for example `{"id":"example-workspace","roots":["/ABSOLUTE/WORKSPACE/ROOT"]}`. These are the opened workspace roots, not a list of every repository it contains. Root aliases resolve to the same canonical paths. A nested Git worktree can stand in for its parent workspace root; roots outside the configured boundaries are never inferred from a shared Git remote. Multi-root windows must stay within and cover the reviewed root set. The first pilot can leave `repositories` and `destinations` empty with an explicit source host: observed PRs appear as unmapped rather than guessing where they belong. When routing an observed repository, add its URL, domain and destination names to `repositories`. To map a Markdown destination, add a named entry and reference its name in the source repository's `destinations` list:

```json
{
  "notes": {
    "kind": "markdown",
    "domain": "personal",
    "visibility": "personal-private",
    "account": "example-user",
    "root": "/ABSOLUTE/FEATURE/WORKTREE",
    "path": "notes.md",
    "repository": "https://code.example.invalid/example-user/project"
  }
}
```

The existing target file must be below 256 KiB. Applying requires an isolated named feature worktree, a matching repository remote and an unchanged file. Git publication remains a separate human-reviewed workflow.

A work-topic destination uses `kind: workhub-topic`, `domain: work`, `visibility: work-private`, the queue's source login in `account`, and an explicit stable `topic_id`. Configure `workhub_owner` separately as the intended sign-in email. Work packets contain verified work activity and topic proposals addressed to that sign-in; they do not include private filesystem paths. The generic packet format does not establish a live hosted connection.

## Review workflow

Run commands using the same explicit configuration each time:

```sh
python3 activity_review.py --config /PRIVATE/config.json reconcile
python3 activity_review.py --config /PRIVATE/config.json review
python3 activity_review.py --config /PRIVATE/config.json propose EVENT_ID notes
python3 activity_review.py --config /PRIVATE/config.json review --id PROPOSAL_ID
python3 activity_review.py --config /PRIVATE/config.json approve PROPOSAL_ID --version EXACT_HASH
python3 activity_review.py --config /PRIVATE/config.json apply PROPOSAL_ID --version EXACT_HASH
```

Use `propose ... --text-file /PRIVATE/draft.md` to replace the proposed complete document text. The default proposal adds one factual PR entry; an agent can prepare a more useful draft from authorized evidence, but cannot approve it on your behalf. Review every source/destination, visibility, before/after text and exact version. Use `--public-reviewed` only after inspecting a public export for private information. `reject` and `snooze --until` also require the exact version. Snooze uses a future ISO timestamp with timezone.

Repeated preparation preserves edited pending drafts, approvals, snoozes and rejected/applied decisions while the reviewed facts and destination remain unchanged. New title/head/state/draft facts invalidate prior approval; comment-only timestamp changes do not. Apply checks source identity and facts again, then checks the destination. A changed mapping also requires a new proposal. Local receipts and pre-write backups remain under the private state directory.

Only a successful local write receives `applied`. If a process stops in `applying` or a write outcome becomes `uncertain`, inspect the file, backup and receipt before recovering manually; do not blindly retry. The final file comparison and atomic rename reduce lost edits but are not a lock shared with an arbitrary editor. Keep the target editor quiescent during apply. This pilot has no retention/pruning command: remove old private records/backups deliberately under your own retention policy.

For work-topic drafts, `export-work` prints a work-only `activity-review-v1` packet with the originating workspace ID. Verified PRs without a document mapping are included with `topicId: null` so the destination can be chosen in the work inbox. Unverified URL candidates are omitted. Exports contain up to 100 entries; use `export-work --offset 100` (then 200, etc.) for later batches. Save packets outside Git and review/select them in the intended employee-private inbox. Local approval does not transfer as hosted approval: that application must present its current destination diff, obtain approval again and verify the PR before applying. Markdown is the only local write adapter; cloud documents require a separately authorized, account-bound adapter.

## Capture and cadence

`capture PR_URL --workspace-root /ORIGINATING/ROOT` (or `outcome` with the same arguments) records an explicitly identified authored PR. Repeat `--workspace-root` for each root of a reviewed multi-root window. This explicit CLI path is for agent handoff or a browser-created PR; supply the actual originating window, not the shell command's current directory. It is an intentional capture operation, never account-wide discovery.

`hook --runtime cursor` accepts Cursor shell/MCP envelopes; `hook --runtime codex` accepts Codex `PostToolUse` envelopes with session `cwd`, `tool_input` and `tool_response`. Only direct PR create/merge commands produce PR candidates. An explicit merge URL in the command works even without a URL in stdout; numeric merges also work with an explicit `--repo host/owner/repository` on a configured host. Failed commands are skipped. Cursor's shell event has no guaranteed exit code, so its candidates remain unverified until an authenticated GET. The adapter ignores unknown tool-result shapes and does not read transcript files, prompts or reasoning.

`hook-preview --runtime cursor|codex` prints the selected native schema without installing it. Review and merge capture entries additively, preserving all approval gates; use the explicit `hooks` installer above when appropriate. The Cursor preview also contains the separate worktree guard. Test the selected native runtime after its trust review. Browser/manual terminal actions and missing runtime events need the explicit outcome or PR `capture` handoff; reconciliation cannot discover missed activity.

`reconcile` refreshes **only the PR URLs already observed in this workspace** through fixed PR GET endpoints. It never searches for authored PRs, lists repositories, walks the filesystem, or discovers activity from other workspace sessions. Empty queues make no network requests. Individual failures remain visible and preserve prior evidence. A missed event must be captured explicitly; reconciliation cannot recover an event it never observed. This deliberate limit preserves workspace separation, including when the same repository is used in more than one window.

`schedule-preview` prints a launchd plist for inspection; it never installs or loads it. The five-minute tick checks Toronto local time, including DST. With both capture and schedule enabled, weekdays 16:30–16:44 reconcile sources and prepare mapped proposals; an optional local notification contains counts only. Each launchd job is named for its workspace and reads only that workspace's queue; jobs do not discover what happened in another window. The durable daily claim prevents duplicate reminders. A sleeping computer outside that window does not catch up, and a crash after claiming the date requires manual reconcile/review that day. No tick approves, applies or publishes anything. Disable the configuration and unload/remove the reviewed launchd job to stop unattended collection. Existing records remain for review.

## Worktree locations

New worktrees belong under the originating workspace: `<workspace>/.worktrees/<repository>/<task>`. Existing worktrees are not moved. The helper validates the target after resolving parent symlinks, refuses main/master as the new branch, fetches the selected main/master base and creates a new feature worktree without changing the source checkout:

```sh
python3 activity_review.py --config /PRIVATE/config.json worktree-add \
  --repository-root /EXISTING/REPOSITORY \
  --repository-name project --task update-notes \
  --branch feature/update-notes --base main \
  --workspace-root /ORIGINATING/WORKSPACE
```

This helper currently selects one configured root; use a single-root workspace profile. If the parent workspace is itself a Git checkout, `.worktrees/` must already be ignored there. The helper stops rather than silently modifying the parent checkout's ignore rules. A nested real Git worktree is recognized as the same originating workspace when opened in its own window; an outside worktree sharing the same Git repository is not.

The Cursor hook preview also includes a `beforeShellExecution` guard for ordinary direct Git worktree-add commands and simple shell compounds. It rejects outside paths, relative escapes, symlink escapes and unsupported Git options with an actionable error. Unlike the capture hook, this guard fails closed. It does not enforce a security sandbox against arbitrary scripts, aliases, shell wrappers or Cursor's native worktree manager; use the helper for agent-created worktrees. Cursor's documented `.cursor/worktrees.json` setup keys configure initialization, not the base directory. No editor storage setting is invented or changed here. Review existing native-manager behavior separately before relying on it to meet this layout.

## Agent responsibilities

1. Create new task worktrees with the workspace helper under `.worktrees/<repository>/<task>`. Keep existing worktrees and modified source checkouts intact.
2. Capture explicit authored PR outcomes using the originating workspace roots and correctly classified queue; leave unknown document routes unmapped. Activity from another window must not be discovered or copied into this one.
3. Before the daily review, reconcile sources and inspect failed checks. Read only the documents already authorized for the selected task.
4. Prepare concise source-linked drafts for the configured destinations. Preserve decisions, explain uncertainties, and distinguish activity from outcomes. Keep work evidence in work storage; prepare public adaptations separately from personal evidence only.
5. Present the exact diffs and versions to the human. Approval is per version and per destination; an agent must not invoke approval merely because a plan or earlier update was approved.
6. After approval, apply only that version and verify the resulting file or hosted record. Follow the destination's separate contribution/publication rules. Keep failed or uncertain writes visible.

## Verification

```sh
python3 -m unittest discover -s tools/activity-review -p 'test_*.py' -v
```

Run from the repository root. Offline fixtures exercise workspace root validation and state isolation, capture-only reconciliation, account/domain separation, deduplication, failed checks, preservation of edits, exact approval, changed sources/targets, local feature-worktree application, public review and Toronto cadence. Runtime hook installation, launchd delivery, real source access and hosted application connections require live verification after reviewed configuration.
