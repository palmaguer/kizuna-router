# Kizuna — Local Agents with Ollama

To create a named local Ollama connection, discover models, and select role assignments and a fallback, run `./kizuna connect --config /absolute/path/runtime.json --interactive`. The [Kizuna CLI guide](KIZUNA_CLI.md#configure) also covers agent-driven configuration and refreshing model availability.

> **Work in progress:** The instructions below describe the original standalone `agentctl` workflow, not the full Kizuna system. The OpenCode adapter, configurable providers, and managed gateway are experimental; Codex and Claude Code integrations are not complete. See [IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) and [OPENCODE_ADAPTER.md](OPENCODE_ADAPTER.md) for current scope and safety limits. Generic OpenAI- and Anthropic-compatible inference is available experimentally through `python3 kizuna_manual.py --help`, but is not integrated into the agent workflow. It requires explicit `--accept-manual-residency`; Kizuna cannot verify or enforce residency, backend model identity, context limits, or memory usage on those endpoints.
>
> `python3 kizuna_config.py show --config PATH` displays supported Ollama runtime assignments, and `set-role --config PATH --role ROLE --profile PROFILE --dry-run` previews a role reassignment. Remove `--dry-run` to write it; `--interactive` is also available. Stop other configuration editors first: the change-detection check is not atomic with the final replace, and ACLs or extended attributes are not preserved. The current runtime and OpenCode adapter must be restarted or regenerated to pick up changes; changing the file does not switch loaded models.

Standalone CLI for phased coordination on Yama, independent of VS Code and Hermes. Requires macOS, Python 3.9+, and Ollama at `127.0.0.1:11434`. It does not install dependencies, download weights, or change Ollama configuration.

## Roles and models

`profiles.json` is the shared source for preparing and sending each request. Models are not selected in the prompt, and there is no silent fallback.

| Role | Ollama tag | Configured context |
| --- | --- | ---: |
| `coordinator`, `qa` (interprets evidence), `docs` | `qwen3.5:9b-64k` | 65536 |
| `architect` | `qwen4:35b-a3b-262k` | 262144 |
| `developer` | `qwen3.6:35b-a3b` | 32768 |
| `developer-fast` (explicit alternative) | `ornith:35b` | 32768 |
| `reviewer-gemma` (alternative for text documentation) | `gemma4:26b-a4b-it-q8_0` | 32768 |

`architect-128k` is recognized as an alternative preparation profile; it is not the model assigned to the `architect` role. For each response, `agentctl` verifies and records `requested_model`, `response_model`, digest, and resident context. The digest identifies the installed version at that time; pulling a tag again could change it.

## Quick start

```sh
cd /Users/palmaguer/Development/ai-workspace/experiments/kizuna-router
./model-switch status
./model-switch architect
printf '%s\n' 'I authorize the architecture phase. Design an in-memory store. Criterion: a missing key returns None.' | \
  ./agentctl run coordinator --input - > handoff.json
./agentctl dispatch handoff.json --approve architecture
```

Review `handoff.json` before approving. The 9B proposes the next step and can make mistakes about scope or request approval unnecessarily. `dispatch` accepts only a structured proposal matching your approval (`architecture`, `development`, `development-fast`, `documentation`); it does not execute commands contained in the text. If the proposal does not match, clarify the task or call the role directly. Use the [phase template](templates/TASK.md) to provide scope, criteria, and evidence.

Once there are no external requests using Qwen4, switch to development:

```sh
./model-switch developer --allow-unload
./agentctl run developer --input /ruta/fase.md --context /ruta/codigo.py
```

You can also combine preparation and execution: `./agentctl run developer --prepare --allow-unload --input /ruta/fase.md`. The lock is held for both operations and throughout inference. If the models are already prepared and you want light and heavy calls to overlap, use `run` without `--prepare`; the client permits overlap, but Ollama decides how to schedule execution.

## QA and documentation

```sh
./agentctl qa unit --workspace . --manifest qa.example.json > qa-report.json
./agentctl run qa --input qa-report.json
./agentctl run docs --input /ruta/fase.md --context /ruta/diff.txt \
  --context qa-report.json --context /ruta/del/proyecto/README.md
```

The developer proposes the code diff and test suite; `qa` runs only a named check in an operator-approved JSON manifest. The report preserves arguments, working directory, exit code, timeout, and the end of stdout/stderr; it indicates whether output was truncated. **A manifest and test suite execute local code; they are not a sandbox.** Do not use unknown code, commands, or paths, or run tests against real data. `agentctl run qa` only interprets the report: it does not run or change tests.

The `developer` and `docs` roles return proposed diffs. This CLI does not automatically write to other repositories, create commits, or install IDE integration. Requests are independent: provide only the task and necessary files with `--context` (UTF-8, 1 MiB combined maximum). Do not send secrets. `handoff.json` and `qa-report.json` may contain project information; keep them local or store them in `artifacts/`.

## Switching and recovery rules

- If the correct profile is already resident, switching does nothing. `switch` prepares the 9B if needed. Replacing a heavy model requires explicit `--allow-unload`: it first requests unloading from RAM, then waits for the model to disappear from `/api/ps`, and only then requests the new model. No model is deleted from disk.
- Locks in `~/.local/state/yama-agents/` cover this project's commands. Switching requires both lanes to be free; it returns `busy` if one of its own calls is in progress. There is no exclusivity guarantee against clients that call Ollama directly, such as VS Code, the Ollama UI, or a proxy. Confirm they are not using the model before authorizing its unload.
- Loads and calls renew `keep_alive` for 30 minutes for the model used. A no-op does not renew the period. If another client changes the state or a model expires, `run` without `--prepare` fails instead of implicitly loading it when it detects that the model is not resident. The tool refuses to operate if it sees an unmanaged tag, two heavy models, or an incorrect context.
- A disconnection, timeout, interruption, or unverifiable transition can leave a `*.pending` marker. Check `./model-switch status`. Only after confirming that Ollama is no longer processing the operation, run `./agentctl recover --confirm-idle`; it does not stop or load models. If loading failed after unloading the previous heavy model, there is no automatic rollback: check the state and choose the profile again.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The automated tests do not download weights. They check unload/load ordering, locking, rejection of unapproved routes, model identity, recovery, and QA exit codes. To check your installation with the real runtime, follow the quick start and check the tags/digests and both contexts in `./model-switch status`.

Verified on Yama with Ollama 0.40.21: 24 unit tests passed; real dispatch from the 9B to the Qwen4 262K architect; switching from Qwen4 to Qwen3.6 while keeping the 9B resident; QA execution and documentation proposals. Identity and context were checked, not sustained-load performance. The Ornith and Gemma alternatives are configured but were not exercised in this pass.
