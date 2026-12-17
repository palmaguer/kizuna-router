# Kizuna — Local Agents with Ollama and LM Studio

## Install

Install the CLI from the checkout.

```sh
uv tool install .
kizuna --help
```

`pyproject.toml` registers one executable, `kizuna`. It works from any directory with the uv tool bin directory on your `PATH`. Use `uv tool install --reinstall .` to update a checkout-based installation.

## Configure

Run `kizuna connect --interactive` and select Ollama or LM Studio. Use `--provider lmstudio` or `--provider ollama` to skip that prompt. Setup discovers installed models and asks you to assign them to roles and select a fallback. Kizuna creates `~/.config/kizuna/runtime.json`, or `$XDG_CONFIG_HOME/kizuna/runtime.json` if `XDG_CONFIG_HOME` is set to an absolute path. Use `--config` with an absolute path to create a separate configuration. See the [Kizuna CLI guide](docs/KIZUNA_CLI.md#configure).

From your project, run `kizuna opencode`, `kizuna codex`, `kizuna claude`, or `kizuna pi`. Kizuna starts a gateway on localhost and launches the installed client with your configured coordinator. Exiting the client closes the gateway. All four clients also support persistent setup through `kizuna install` and `kizuna uninstall`. [Session and installation commands](docs/KIZUNA_CLI.md#agent-sessions)

The local role workflow below uses managed residency through Ollama or LM Studio. Experimental manual inference for generic OpenAI- and Anthropic-compatible endpoints is available through `python -m kizuna.inference.manual --help` with `--accept-manual-residency`. [Implementation scope](docs/IMPLEMENTATION_PLAN.md)
>
> `kizuna config show` displays the configured runtime assignments, and `kizuna config set-role --role ROLE --profile PROFILE --dry-run` previews a role reassignment. Remove `--dry-run` to write it; `--interactive` is also available. Stop other configuration editors first: the change-detection check is not atomic with the final replace, and ACLs or extended attributes are not preserved. The current runtime and OpenCode adapter must be restarted or regenerated to pick up changes; changing the file does not switch loaded models.

The CLI requires macOS, Python 3.9+, and one local endpoint per runtime configuration. Use Ollama or LM Studio 0.4.0 or newer. Install models in the backend before connecting Kizuna.

## Roles and models

The CLI and gateway share the user runtime configuration. The configured coordinator uses the light model. The architecture, development, QA, and documentation roles use the profiles you assign during setup. `kizuna switch` accepts a profile name or role. `kizuna run` verifies and records the requested model, response model, resident context, and model identity. Ollama reports a digest. LM Studio reports an inventory fingerprint derived from its model metadata.

Use `--config-file` with `kizuna gateway`, `kizuna status`, or the other runtime commands to select a separate runtime file. For an authenticated LM Studio server, set `LM_API_TOKEN` in the environment of Kizuna.

## Quick start

```sh
kizuna connect --interactive
kizuna status
kizuna switch architect
printf '%s\n' 'I authorize the architecture phase. Design an in-memory store. Criterion: a missing key returns None.' | \
  kizuna run coordinator --input - > handoff.json
kizuna dispatch handoff.json --approve architecture
```

Review `handoff.json` before approving. The coordinator proposes the next step and can make mistakes about scope or request approval unnecessarily. `dispatch` accepts only a structured proposal matching your approval (`architecture`, `development`, `documentation`); it does not execute commands contained in the text. If the proposal does not match, clarify the task or call the role directly. Use the [phase template](templates/TASK.md) to provide scope, criteria, and evidence.

Once external requests using the active heavy model finish, switch to development.

```sh
kizuna switch developer --allow-unload
kizuna run developer --input /ruta/fase.md --context /ruta/codigo.py
```

You can also combine preparation and execution: `kizuna run developer --prepare --allow-unload --input /ruta/fase.md`. The lock is held for both operations and throughout inference. If the models are already prepared and you want light and heavy calls to overlap, use `run` without `--prepare`; the client permits overlap, but the backend decides how to schedule execution.

## QA and documentation

The sample QA manifest runs this repository's tests. Install Kizuna in the active [test environment](#tests) before using the sample.

```sh
kizuna qa unit --workspace . --manifest examples/qa/checks.json > qa-report.json
kizuna run qa --input qa-report.json
kizuna run docs --input /ruta/fase.md --context /ruta/diff.txt \
  --context qa-report.json --context /ruta/del/proyecto/README.md
```

The developer proposes the code diff and test suite; `qa` runs only a named check in an operator-approved JSON manifest. The report preserves arguments, working directory, exit code, timeout, and the end of stdout/stderr; it indicates whether output was truncated. **A manifest and test suite execute local code; they are not a sandbox.** Do not use unknown code, commands, or paths, or run tests against real data. `kizuna run qa` only interprets the report: it does not run or change tests.

The `developer` and `docs` roles return proposed diffs. This CLI does not automatically write to other repositories, create commits, or install IDE integration. Requests are independent: provide only the task and necessary files with `--context` (UTF-8, 1 MiB combined maximum). Do not send secrets. `handoff.json` and `qa-report.json` may contain project information; keep them local or store them in `artifacts/`.

## Project layout

| Path | Responsibility |
| --- | --- |
| `src/kizuna/cli/` | Configuration and operator commands |
| `src/kizuna/config/` | User runtime configuration and configuration commands |
| `src/kizuna/runtime/` | Backend contract, model residency, switching policy, and locks |
| `src/kizuna/backends/` | Ollama and LM Studio inventory, model management, and inference |
| `src/kizuna/gateway/` | Chat Completions gateway and Responses and Anthropic bridges |
| `src/kizuna/inference/` | Manual inference through compatible providers |
| `src/kizuna/integrations/` | OpenCode, Codex, Claude Code, Pi, and MCP |
| `src/kizuna/workflows/` | Operator-approved QA and documentation workflows |
| `src/kizuna/roles/` | Role prompts included in the installed package |
| `docs/`, `examples/`, `tests/` | Guides, example configurations, and verification |

Existing checkout launchers such as `./agentctl`, `./model-switch`, and `python3 ./kizuna_gateway.py` remain available. See the [CLI migration table](docs/KIZUNA_CLI.md#runtime-commands) for equivalent commands. Existing OpenCode MCP launcher paths remain available, and new OpenCode configurations use the Python interpreter that installed Kizuna.

## Switching and recovery rules

- Kizuna keeps one lightweight coordinator and at most one heavy model resident. To replace a heavy model, the CLI and gateway keep the coordinator loaded, unload the old heavy model, verify its removal from the backend inventory, and load the replacement. Replacing a resident heavy model requires `--allow-unload`. If the coordinator has a different context, prepare its profile separately before switching the heavy model.
- Locks in `~/.local/state/yama-agents/` cover this project's commands. Switching requires both lanes to be free; it returns `busy` if one of its own calls is in progress. There is no exclusivity guarantee against clients that call the backend directly, such as another editor, the backend UI, or a proxy. Confirm they are not using the model before authorizing its unload.
- On Ollama, loads and calls renew `keep_alive` for 30 minutes for the model used. LM Studio uses its own residency settings. A no-op does not renew the period. If another client changes the state or a model expires, `run` without `--prepare` fails instead of implicitly loading it when it detects that the model is not resident. The tool refuses to operate if it sees an unmanaged tag, two heavy models, or an incorrect context.
- A disconnection, timeout, interruption, or unverifiable transition can leave a `*.pending` marker. Check `kizuna status`. Only after confirming that the backend is no longer processing the operation, run `kizuna recover --confirm-idle`; it does not stop or load models. If loading failed after unloading the previous heavy model, there is no automatic rollback: check the state and choose the profile again.

## Tests

Install the package in a development environment before running the tests.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
python -m unittest discover -s tests -v
```

The automated tests do not download weights. They check unload/load ordering, locking, rejection of unapproved routes, model identity, recovery, and QA exit codes. To check your installation with the real runtime, follow the quick start and check the tags/digests and both contexts in `kizuna status`.

Verified on Yama with Ollama 0.40.21: 24 unit tests passed; real dispatch from the 9B to the Qwen4 262K architect; switching from Qwen4 to Qwen3.6 while keeping the 9B resident; QA execution and documentation proposals. Identity and context were checked, not sustained-load performance. That run used the models configured on Yama.
