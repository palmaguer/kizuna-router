# Kizuna CLI (experimental)

Run `./kizuna --help`, `./kizuna init --help`, `./kizuna models --help`, `./kizuna config show --help`, `./kizuna config set-role --help`, or `./kizuna install CLIENT --help` and `./kizuna uninstall CLIENT --help` for `opencode`, `codex`, or `claude`. Paths to files and destinations must be explicitly absolute. The facade passes arguments as an argument vector and returns the underlying tool's status. It never launches bridges, starts clients, or authorizes unloading models.

## Configure

Discovery only lists IDs; it does not establish identity, context size or capability:

```sh
./kizuna models --provider ollama --endpoint http://127.0.0.1:11434
./kizuna init --config /absolute/path/runtime.json --interactive
./kizuna config show --config /absolute/path/runtime.json
./kizuna config set-role --config /absolute/path/runtime.json --role developer --profile provider2 --dry-run
```

Choose actual model IDs, context lengths, weights and role assignments for all five roles. `init` refuses to overwrite any existing config. Drop `--dry-run` to apply a reviewed role change. Interactive initialization may query the specified provider for model IDs; remote endpoints require explicit `--allow-remote`. Provider registration is not proof of compatibility: the native runtime adapters support Ollama, not generic OpenAI/Anthropic backends.

## OpenCode

Use a trusted existing project directory with no existing OpenCode configuration:

```sh
./kizuna install opencode --destination /absolute/path/project --gateway http://127.0.0.1:12435/v1 --config-file /absolute/path/runtime.json --dry-run
./kizuna install opencode --destination /absolute/path/project --gateway http://127.0.0.1:12435/v1 --config-file /absolute/path/runtime.json
./kizuna uninstall opencode --destination /absolute/path/project
```

Separately manage the gateway, e.g. `python3 kizuna_gateway.py --port 12435 --config-file /absolute/path/runtime.json`. It does not automatically switch models without explicit `--allow-unload`; only enable that after confirming other clients are idle. See `OPENCODE_ADAPTER.md` for residency, optional MCP, isolation and inherited-settings limitations.

## Codex

Codex 0.177.4 requires an existing **empty isolated directory** and the exact pinned official catalog, not the global Codex home. Obtain the catalog as described in `CODEX_ADAPTER.md` and verify the installer's pinned hash:

```sh
./kizuna install codex --destination /absolute/path/empty-codex-home --bridge http://127.0.0.1:11436/v1 --config-file /absolute/path/runtime.json --template-catalog /absolute/path/codex-0.177.4-models.json --dry-run
./kizuna install codex --destination /absolute/path/empty-codex-home --bridge http://127.0.0.1:11436/v1 --config-file /absolute/path/runtime.json --template-catalog /absolute/path/codex-0.177.4-models.json
./kizuna uninstall codex --destination /absolute/path/empty-codex-home
```

The separately managed Responses bridge needs the gateway: `python3 kizuna_responses.py --gateway http://127.0.0.1:12435/v1 --port 11436`. Run Codex with `CODEX_HOME=/absolute/path/empty-codex-home codex exec --sandbox read-only 'Your task'`. Consult `CODEX_ADAPTER.md` for bridge limitations and model behavior.

## Claude Code

Install into a dedicated empty directory; the launcher currently provides read-only inspection, not autonomous editing or QA:

```sh
./kizuna install claude --destination /absolute/path/empty-claude-adapter --bridge http://127.0.0.1:12436 --config-file /absolute/path/runtime.json --dry-run
./kizuna install claude --destination /absolute/path/empty-claude-adapter --bridge http://127.0.0.1:12436 --config-file /absolute/path/runtime.json
./kizuna uninstall claude --destination /absolute/path/empty-claude-adapter
```

The experimental bridge and gateway must be started separately. See `CLAUDE_ADAPTER.md` for launch steps, required no-cache acknowledgement and safety limits. The installed launcher has not yet been verified with a real Claude Code session.

All uninstallers refuse to remove changed generated files. Loopback is not authentication; verify listeners and use trusted local environments. Model tools and permissions are not a substitute for OS isolation. Generic APIs have no native installer. None of these commands automatically set up, run or verify a full agent workflow.
