# Kizuna CLI (experimental)

After [installing Kizuna](../README.md#install), run `kizuna --help`, `kizuna init --help`, `kizuna models --help`, `kizuna config show --help`, `kizuna config set-role --help`, or `kizuna install CLIENT --help` and `kizuna uninstall CLIENT --help` for `opencode`, `codex`, or `claude`. Explicit paths to files and destinations must be absolute. The command dispatches to the corresponding module with the original arguments.

## Configure

### Guided setup

Create a named connection to a local Ollama or LM Studio endpoint. The terminal lists the discovered models and asks you to select one for each role and one general fallback.

```sh
kizuna connect --interactive
# LM Studio uses the local server origin, without a /v1 suffix.
kizuna connect --provider lmstudio --endpoint http://127.0.0.1:1234 --interactive
```

Interactive setup prompts for the backend first. Press Enter for Ollama or enter `LM Studio`. Use `--provider`, `--name`, and `--endpoint` to skip the corresponding prompts. Select a model by number or exact ID. The coordinator is the light model. Other selected models, including the fallback when it differs from the coordinator, use the managed heavy lane. The common context defaults to 4096 tokens and can be set with `--context`.

The default location is `~/.config/kizuna/runtime.json`. An absolute `XDG_CONFIG_HOME` changes the location to `$XDG_CONFIG_HOME/kizuna/runtime.json`. Use `--config` with an absolute path to write a separate file.

### Setup from Codex, Claude Code, OpenCode, or another terminal agent

Ask the user for a connection name, a backend and its local HTTP origin, then run `kizuna models --provider ollama --endpoint URL` (use `--provider lmstudio` for LM Studio) to obtain the model IDs as JSON. Present those IDs and ask the user to select a model for each of the five roles and a general fallback. Pass the confirmed choices as individual arguments:

```sh
kizuna connect --config /absolute/path/runtime.json \
  --name workstation --endpoint http://127.0.0.1:11434 \
  --assign coordinator=light:1 --assign architect=worker:1 \
  --assign developer=worker:1 --assign qa=light:1 --assign docs=light:1 \
  --fallback backup:1
```

Replace the example IDs with discovered IDs. `connect` verifies the selections against a fresh listing and creates the profile only if the file does not already exist. Add `--dry-run` to preview the profile. Use the same file to install the selected client adapter and start the gateway.

For an authenticated LM Studio server, provide its token through `LM_API_TOKEN`. Each managed configuration selects one backend and origin.

### Refresh and fallback

```sh
kizuna refresh
```

Refresh prints the live inventory, each role's assigned and effective model, and fallback availability as JSON. It warns on stderr when a model is missing and preserves the original assignments. The gateway also checks the live inventory on each request. A missing assigned model routes to the configured fallback. If both are absent, the gateway stops before inference and returns HTTP 424. A model that comes back into the inventory is eligible on the next request. An unavailable endpoint, pending inference, or a failed inference still stops the request.

The gateway logs substitutions to stderr, and the response carries the effective fallback in the `X-Kizuna-Fallback-Model` header. The Codex and Claude Code bridges forward the header and the HTTP 424 status. For automatic loading of an installed fallback, start the gateway with the profile and `--allow-unload` after confirming other clients of the backend are idle. Without that option, the fallback must already be resident and pass the usual verification.

### Manual setup

Discovery only lists IDs; it does not establish identity, context size or capability:

```sh
kizuna models --provider ollama --endpoint http://127.0.0.1:11434
kizuna init --config /absolute/path/runtime.json --interactive
kizuna config show --config /absolute/path/runtime.json
kizuna config set-role --config /absolute/path/runtime.json --role developer --profile provider2 --dry-run
```

Choose actual model IDs, context lengths, weights and role assignments for all five roles. `init` refuses to overwrite any existing config. Drop `--dry-run` to apply a reviewed role change. Interactive initialization may query the specified provider for model IDs; remote endpoints require explicit `--allow-remote`. Provider registration is not proof of compatibility: managed residency is available for Ollama and LM Studio. Generic OpenAI and Anthropic discovery only lists models.

## Pi

With Pi installed and your configured backend running, open the agent from your project directory.

```sh
kizuna pi
```

The launcher selects the configured coordinator and starts a loopback gateway for the session. Use `/model` in Pi to select another configured model. Managed switching is enabled, so start the command while other backend clients are idle. The gateway, temporary Pi configuration, and session end when you exit Pi. Use `--config-file PATH` to select another runtime configuration. [Pi examples](../examples/pi/README.md)

## OpenCode

Use a trusted existing project directory with no existing OpenCode configuration:

```sh
kizuna install opencode --destination /absolute/path/project --gateway http://127.0.0.1:12435/v1 --config-file /absolute/path/runtime.json --dry-run
kizuna install opencode --destination /absolute/path/project --gateway http://127.0.0.1:12435/v1 --config-file /absolute/path/runtime.json
kizuna uninstall opencode --destination /absolute/path/project
```

Separately manage the gateway, e.g. `kizuna-gateway --port 12435 --config-file /absolute/path/runtime.json`. It does not automatically switch models without explicit `--allow-unload`; only enable that after confirming other clients are idle. See `OPENCODE_ADAPTER.md` for residency, optional MCP, isolation and inherited-settings limitations.

## Codex

Codex 0.177.4 requires an existing **empty isolated directory** and the exact pinned official catalog, not the global Codex home. Obtain the catalog as described in `CODEX_ADAPTER.md` and verify the installer's pinned hash:

```sh
kizuna install codex --destination /absolute/path/empty-codex-home --bridge http://127.0.0.1:11436/v1 --config-file /absolute/path/runtime.json --template-catalog /absolute/path/codex-0.177.4-models.json --dry-run
kizuna install codex --destination /absolute/path/empty-codex-home --bridge http://127.0.0.1:11436/v1 --config-file /absolute/path/runtime.json --template-catalog /absolute/path/codex-0.177.4-models.json
kizuna uninstall codex --destination /absolute/path/empty-codex-home
```

The separately managed Responses bridge needs the gateway: `python -m kizuna.gateway.responses --gateway http://127.0.0.1:12435/v1 --port 11436`. Run Codex with `CODEX_HOME=/absolute/path/empty-codex-home codex exec --sandbox read-only 'Your task'`. Consult `CODEX_ADAPTER.md` for bridge limitations and model behavior.

## Claude Code

Install into a dedicated empty directory; the launcher currently provides read-only inspection, not autonomous editing or QA:

```sh
kizuna install claude --destination /absolute/path/empty-claude-adapter --bridge http://127.0.0.1:12436 --config-file /absolute/path/runtime.json --dry-run
kizuna install claude --destination /absolute/path/empty-claude-adapter --bridge http://127.0.0.1:12436 --config-file /absolute/path/runtime.json
kizuna uninstall claude --destination /absolute/path/empty-claude-adapter
```

The experimental bridge and gateway must be started separately. See `CLAUDE_ADAPTER.md` for launch steps, required no-cache acknowledgement and safety limits. The installed launcher has not yet been verified with a real Claude Code session.

All uninstallers refuse to remove changed generated files. Loopback is not authentication; verify listeners and use trusted local environments. Model tools and permissions are not a substitute for OS isolation. Generic APIs have no native installer. None of these commands automatically set up, run or verify a full agent workflow.
