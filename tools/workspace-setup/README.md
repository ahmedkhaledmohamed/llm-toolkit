# Set up your agent workspace

**No pre-existing configuration repository or access to anyone’s Personal repository is required.** Initialization creates a local Git setup project for your profiles, installer lock and instructions. Adding a remote repository is optional.

This is a source preview, not a published package command. Use the exact reviewed source revision containing this directory. The initial setup targets macOS/Linux file permissions and Cursor workspace skills; activity hook adapters target Cursor and schedule previews target macOS launchd. Install Python 3.9+, Git, GitHub CLI, Cursor's command-line launcher and, for the PM preset, Node.js 18+ through their supported sources. Authenticate your own source account separately.

## New user: create a local setup project

Download a reviewed source archive of LLM Toolkit, or clone its public repository and check out the reviewed revision. From that directory, generate a local profile. This fictional example uses Alex's identity, not the tool author's:

```sh
python3 tools/workspace-setup/workspace_setup.py init \
  --project "$HOME/agent-setup" \
  --preset pm --with-activity \
  --account-user alex-example --git-name "Alex Example" \
  --git-email alex@example.invalid --write
```

Replace the example identity with your own. Omit `--write` to preview first. The command initializes a local `setup/initial` branch, writes `profiles/personal.json`, `installer.lock.json`, `SETUP.md` and `.gitignore`, and stages those generated files for review. It does not commit or push. Review and commit the first snapshot under your own contribution policy; Git then provides local history independently of any remote. Existing repositories keep their branch, origin and staging. The minimal preset (omit `--preset pm --with-activity`) has no component repositories or activity tooling. The PM preset selects a pinned public framework and three starter skills; `--with-activity` adds a separately pinned public activity engine, initially disabled. Neither preset needs the private agent-skills source collection. Edit the profile to choose your own repositories, exact revisions, skills, assets, expected source accounts and Git identities before installation.

Then preview and install into a separate environment root while choosing the actual editor workspace:

```sh
python3 tools/workspace-setup/workspace_setup.py plan \
  --profile "$HOME/agent-setup/profiles/personal.json" \
  --root "$HOME/.local/share/agent-environments/personal" \
  --workspace-root "$HOME/Workspaces/Personal"

python3 tools/workspace-setup/workspace_setup.py apply \
  --profile "$HOME/agent-setup/profiles/personal.json" \
  --root "$HOME/.local/share/agent-environments/personal" \
  --workspace-root "$HOME/Workspaces/Personal" --fetch

python3 tools/workspace-setup/workspace_setup.py doctor \
  --profile "$HOME/agent-setup/profiles/personal.json" \
  --root "$HOME/.local/share/agent-environments/personal" --accounts
```

Plan does not download missing components; it reports their exact source requirements. Apply with `--fetch` checks the declared login before downloading component sources. For offline setup, supply verified checkouts using repeated `--source id=/path/to/source`. Only committed files at the selected revisions are exported. Different existing files or managed checkouts stop preflight rather than replacing customizations. A failed I/O/Git operation may leave partial new files; inspect before retrying.

Re-use the same profile and environment root for repeat installation or diagnostics. A saved workspace binding is reused when `--workspace-root` is omitted. No global editor configuration, credentials or source content is installed by the default isolated profile. An explicit non-isolated profile is a separate reviewed choice.

## Separate Personal and Work

Create a separate local setup project with `init --domain work --project /path/to/work-agent-setup` and the desired preset/identity flags. Install it into `.../agent-environments/work` with a different `--workspace-root`. Use the same parent installation directory for the standard Personal/Work pair; their overlap check reads only the paired setup metadata. Each installation keeps separate component copies, local configuration, queues and any profile-supplied contribution state. Do not copy a filled configuration from one domain into the other.

The activity option does not infer a Work account or host. Supply them locally through `--activity-owner` and repeated `--activity-host`, or leave capture disabled until bound. It uses the originating workspace roots; sharing a repository or changing shell directory does not merge queues. New development worktrees belong inside their originating workspace.

Hooks and schedules are previews only. Review and merge project hooks while preserving existing approval gates, test a real native event, then enable PR-only capture if desired. Installing files does not authorize destination writes or establish a hosted source connection. Optional runtime plugins, company integrations and credentials need their own authorized setup.

## Optional remote and wrapper

The local setup project can remain on your machine. To back it up or collaborate, attach a reviewed origin later with `git remote add origin <your-url>`, or supply `init --remote <your-url>`; neither option pushes automatically. Keep credentials, private bindings, queues and runtime state ignored. Review the profile and remote visibility before publishing.

A setup project may also provide a thin entry command, reviewed profile files, policy assets and an installer lock. It should fetch or receive the shared implementation, verify its immutable file hashes before import/execution, and call `main(..., profile_directory=..., bootstrap_root=...)`. The generic engine does not import a particular person's repository, account, identity or policy.

The owner's Personal wrapper keeps its existing `scripts/workspace-setup.py ... --environment personal|work` interface. Its lock uses an upstream ref for discovery and exact content hashes as the execution authority. A moving ref cannot silently upgrade that code: differing hashes stop the bootstrap. New source files must reach the discovery ref before online bootstrap is available. `--engine-source` supports reviewed offline code with the same hash checks. No network fetch occurs without explicit `apply --fetch`.

## Ownership and verification

This directory owns generic profile execution and local setup mechanics. Activity queue code remains in `tools/activity-review`; reusable workflow instructions remain in their maintained skill collection. A profile owns component selection, identities, account expectations, policy assets and private local bindings. No contribution gate or activity tool is invented when the profile does not declare one.

Tests cover a new user getting a local Git project without a pre-existing or remote repository, a different identity/source, independent installation, and refusal to infer identity. Owner-wrapper regression tests remain in its profile repository. File/fixture checks do not prove native runtime discovery, authentication, connector permissions or another physical machine's behavior.
