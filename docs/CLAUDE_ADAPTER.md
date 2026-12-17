# Experimental local Claude Code adapter

This adapter installs a private snapshot of the canonical runtime role mappings and launches Claude Code in print mode. It does not install Claude, start a service, edit Claude settings, or write a `CLAUDE.md`. It currently supports **read-only inspection**, not implementation: the launcher exposes only `Agent,Read`, auto-allows `Read`, and denies other permission requests. The generated developer definition contains `Edit` for API compatibility, but the launcher's global tool set does not grant it. QA cannot run commands; it is not the project's guarded QA implementation. Prompts and tool declarations are not security boundaries.

## Setup and run

Use a trusted macOS machine with `/usr/bin/sandbox-exec`, Claude Code (the bridge was exercised with 2.1.345), a canonical runtime configuration, and the project's guarded gateway. Start the gateway separately using the instructions for that component. In a separate terminal start the experimental Anthropic bridge against that gateway, explicitly enabling its Claude Code compatibility mode:

```sh
python -m kizuna.gateway.anthropic --gateway http://127.0.0.1:GATEWAY_PORT/v1 --port BRIDGE_PORT --claude-code-no-cache
```

Replace both ports with actual numeric ports. See `ANTHROPIC_BRIDGE_EXPERIMENT.md` for restrictions and recovery. The bridge is unauthenticated; loopback does not prove the listener's identity. Verify both listeners and the gateway's upstream independently. Neither installation nor launch verifies the bridge is the intended process or was actually started with `--claude-code-no-cache`; the launch flag below is your explicit acknowledgement of that prerequisite.

Create an **empty, dedicated absolute directory**, outside your workspace's `.claude` directory, and use absolute paths. A dry run validates the input without writing. Installation refuses a nonempty directory and never merges with existing config:

```sh
mkdir /absolute/path/to/empty-kizuna-adapter
python -m kizuna.integrations.claude install --config-file /absolute/path/to/runtime.json --bridge http://127.0.0.1:BRIDGE_PORT --destination /absolute/path/to/empty-kizuna-adapter --dry-run
python -m kizuna.integrations.claude install --config-file /absolute/path/to/runtime.json --bridge http://127.0.0.1:BRIDGE_PORT --destination /absolute/path/to/empty-kizuna-adapter
python -m kizuna.integrations.claude run --destination /absolute/path/to/empty-kizuna-adapter --workspace /absolute/path/to/trusted-workspace --claude /absolute/path/to/claude --claude-code-no-cache --prompt 'Delegate to developer to inspect the relevant files and report findings.'
python -m kizuna.integrations.claude uninstall --destination /absolute/path/to/empty-kizuna-adapter
```

Uninstall checks both the exact canonical receipt bytes and the adapter data digest before removing those two files; unrelated files remain. A modified or missing file causes refusal. The receipt is a change detector, **not** an authenticated signature; an attacker who can replace both files can forge it. Installation may leave a partial file after an I/O error; inspect it manually rather than deleting unknown files. The pre-existing generation API remains available: `python -m kizuna.integrations.claude --config-file /absolute/path/to/runtime.json --bridge http://127.0.0.1:11436`.

## Limitations and safety

* Launcher uses an ephemeral HOME, a minimal environment with a dummy local key, `--restricted`, strict MCP config, no session persistence, and no inherited credentials. It uses macOS sandbox-exec to deny outbound network except the selected loopback TCP port, and denies keychain service lookup. This is **not filesystem isolation**: the process can potentially read accessible files including credentials, communicate via local mechanisms, and write accessible paths. It is not a defense against a malicious executable, malicious local listener, sandbox escape, or a compromised workspace. Use an independently isolated VM/container for stronger containment. The bridge and gateway run outside the launcher sandbox and need their own controls; no claim is made about their network reachability.
* The default tool restriction is an operational constraint, not a formally verified security boundary. Do not use an untrusted CLI or give it sensitive files. The launcher does not modify global settings or `CLAUDE.md`; its sandbox does not protect those files against an adversarial process.
* The experimental bridge discards prompt cache markers: **no Anthropic prompt caching**. Its usage counters are synthetic zeros, not token or billing measurements. It rejects unsupported wire features and buffers gateway streams. The launcher uses the smallest configured role context as one conservative `CLAUDE_CODE_MAX_CONTEXT_TOKENS` hint. Claude Code may ignore it for recognized model IDs, and one setting cannot independently configure each child model's compaction; no per-role compaction alignment is guaranteed. Backend reasoning may still occur.
* Native role routing and a scratch `Read` were exercised with Claude Code 2.1.345 through bridge and gateway using scripted fake Ollama; a separate authorized real-model smoke has also been reported. Neither proves reliability on other versions or real workloads. No production readiness or security audit is claimed. Run `KIZUNA_CLAUDE_INTEGRATION=1 python -m unittest discover -s tests -p 'test_claude_bridge_integration.py' -v` for the existing isolated fake-upstream integration.
