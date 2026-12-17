# Kizuna — Local Agents with Ollama and LM Studio

## Install

From the checkout, create a Python environment and install Kizuna.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

`pyproject.toml` registers `kizuna`, `agentctl`, `model-switch`, and `kizuna-gateway`. These commands work from any directory with the environment active. For development, use `python -m pip install -e .` with a current pip.

## Configure

Run `kizuna connect --interactive` and select Ollama or LM Studio. Use `--provider lmstudio` or `--provider ollama` to skip that prompt. Setup discovers installed models and asks you to assign them to roles and select a fallback. Kizuna creates `~/.config/kizuna/runtime.json`, or `$XDG_CONFIG_HOME/kizuna/runtime.json` if `XDG_CONFIG_HOME` is set to an absolute path. Use `--config` with an absolute path to create a separate configuration. See the [Kizuna CLI guide](docs/KIZUNA_CLI.md#configure).

Run `kizuna pi` from the project where you want to work. Kizuna starts a local gateway and opens Pi with your coordinator and configured models. See the [Pi examples](examples/pi/README.md) for Ollama and LM Studio.

> **Work in progress:** The instructions below describe the original standalone `agentctl` workflow, not the full Kizuna system. The OpenCode adapter, configurable providers, and managed gateway are experimental; Codex and Claude Code integrations are not complete. See [IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) and [OPENCODE_ADAPTER.md](docs/OPENCODE_ADAPTER.md) for current scope and safety limits. Generic OpenAI- and Anthropic-compatible inference is available experimentally through `python -m kizuna.inference.manual --help`, but is not integrated into the agent workflow. It requires explicit `--accept-manual-residency`; Kizuna cannot verify or enforce residency, backend model identity, context limits, or memory usage on those endpoints.
>
> `kizuna config show` displays the configured runtime assignments, and `kizuna config set-role --role ROLE --profile PROFILE --dry-run` previews a role reassignment. Remove `--dry-run` to write it; `--interactive` is also available. Stop other configuration editors first: the change-detection check is not atomic with the final replace, and ACLs or extended attributes are not preserved. The current runtime and OpenCode adapter must be restarted or regenerated to pick up changes; changing the file does not switch loaded models.

The CLI requires macOS, Python 3.9+, and one local endpoint per runtime configuration. Use Ollama or LM Studio 0.4.0 or newer. Install models in the backend before connecting Kizuna.

## Roles and models

The CLI and gateway share the user runtime configuration. The configured coordinator uses the light model. The architecture, development, QA, and documentation roles use the profiles you assign during setup. `model-switch` accepts a profile name or role. `agentctl` verifies and records the requested model, response model, resident context, and model identity. Ollama reports a digest. LM Studio reports an inventory fingerprint derived from its model metadata.

Use `--config-file` with the gateway, `agentctl`, or `model-switch` to select a separate runtime file. To replace the former checkout-local presets, run `kizuna connect --interactive` and select the models available on this machine. For an authenticated LM Studio server, set `LM_API_TOKEN` in the environment of Kizuna.

## Quick start

```sh
kizuna connect --interactive
model-switch status
model-switch architect
printf '%s\n' 'I authorize the architecture phase. Design an in-memory store. Criterion: a missing key returns None.' | \
  agentctl run coordinator --input - > handoff.json
agentctl dispatch handoff.json --approve architecture
```

Review `handoff.json` before approving. The coordinator proposes the next step and can make mistakes about scope or request approval unnecessarily. `dispatch` accepts only a structured proposal matching your approval (`architecture`, `development`, `documentation`); it does not execute commands contained in the text. If the proposal does not match, clarify the task or call the role directly. Use the [phase template](templates/TASK.md) to provide scope, criteria, and evidence.

Once external requests using the active heavy model finish, switch to development.

```sh
model-switch developer --allow-unload
agentctl run developer --input /ruta/fase.md --context /ruta/codigo.py
```

You can also combine preparation and execution: `agentctl run developer --prepare --allow-unload --input /ruta/fase.md`. The lock is held for both operations and throughout inference. If the models are already prepared and you want light and heavy calls to overlap, use `run` without `--prepare`; the client permits overlap, but the backend decides how to schedule execution.

## QA and documentation

```sh
agentctl qa unit --workspace . --manifest examples/qa/checks.json > qa-report.json
agentctl run qa --input qa-report.json
agentctl run docs --input /ruta/fase.md --context /ruta/diff.txt \
  --context qa-report.json --context /ruta/del/proyecto/README.md
```

The developer proposes the code diff and test suite; `qa` runs only a named check in an operator-approved JSON manifest. The report preserves arguments, working directory, exit code, timeout, and the end of stdout/stderr; it indicates whether output was truncated. **A manifest and test suite execute local code; they are not a sandbox.** Do not use unknown code, commands, or paths, or run tests against real data. `agentctl run qa` only interprets the report: it does not run or change tests.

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
| `src/kizuna/integrations/` | OpenCode, Codex, Claude Code, and MCP |
| `src/kizuna/workflows/` | Operator-approved QA and documentation workflows |
| `src/kizuna/roles/` | Role prompts included in the installed package |
| `docs/`, `examples/`, `tests/` | Guides, example configurations, and verification |

The checkout launchers preserve older script paths, including paths referenced by existing OpenCode MCP configurations. New OpenCode configurations launch the MCP module with the Python interpreter used for installation. Keep that environment available to OpenCode.

## Switching and recovery rules

- Kizuna keeps one lightweight coordinator and at most one heavy model resident. To replace a heavy model, the CLI and gateway keep the coordinator loaded, unload the old heavy model, verify its removal from the backend inventory, and load the replacement. Replacing a resident heavy model requires `--allow-unload`. If the coordinator has a different context, prepare its profile separately before switching the heavy model.
- Locks in `~/.local/state/yama-agents/` cover this project's commands. Switching requires both lanes to be free; it returns `busy` if one of its own calls is in progress. There is no exclusivity guarantee against clients that call the backend directly, such as another editor, the backend UI, or a proxy. Confirm they are not using the model before authorizing its unload.
- On Ollama, loads and calls renew `keep_alive` for 30 minutes for the model used. LM Studio uses its own residency settings. A no-op does not renew the period. If another client changes the state or a model expires, `run` without `--prepare` fails instead of implicitly loading it when it detects that the model is not resident. The tool refuses to operate if it sees an unmanaged tag, two heavy models, or an incorrect context.
- A disconnection, timeout, interruption, or unverifiable transition can leave a `*.pending` marker. Check `model-switch status`. Only after confirming that the backend is no longer processing the operation, run `agentctl recover --confirm-idle`; it does not stop or load models. If loading failed after unloading the previous heavy model, there is no automatic rollback: check the state and choose the profile again.

## Tests

Install the package in the active environment before running the tests.

```sh
python -m unittest discover -s tests -v
```

The automated tests do not download weights. They check unload/load ordering, locking, rejection of unapproved routes, model identity, recovery, and QA exit codes. To check your installation with the real runtime, follow the quick start and check the tags/digests and both contexts in `model-switch status`.

Verified on Yama with Ollama 0.40.21: 24 unit tests passed; real dispatch from the 9B to the Qwen4 262K architect; switching from Qwen4 to Qwen3.6 while keeping the 9B resident; QA execution and documentation proposals. Identity and context were checked, not sustained-load performance. That run used the models configured on Yama.
