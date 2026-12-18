# Avalanche for OpenCode

[Avalanche](../internal/avalanche/opencode.json) defines Barret (coordinator), Red XIII (architect), Cloud (developer), Tifa (QA) and Aerith (documentation). OpenCode opens new sessions with Barret. The shared file contains the prompts and permissions for all five profiles.

## Direct OpenCode

Copy the linked file to the project root as `opencode.json` or merge its `agents` and `default_agent` entries into your existing configuration. Select a tool-capable model in OpenCode. To override a particular agent's model, set `agents.<id>.model` to a provider/model ID. For QA, append rules for authorized checks to `agents.tifa.permissions`, for example `{"action":"shell","resource":"go test ./...","effect":"allow"}` for a trusted Go project. The default profile only inspects files.

OpenCode 2.5.1 starts subagents in the background: the initial response contains a session ID, not the specialist report. Barret records that ID and ends its turn; the matching `<background-result kind="subagent">` wakes the session with the result. The one-child sequence and evidence requirements are prompt instructions, not enforced locks. Check the event trace and project files before relying on completion, especially after interruptions or when using a different model. A new session must reconcile any outstanding child before delegating.

## Resuming a plan

Ask Barret to implement a spec or give instructions in chat. Barret records work in `docs/plans/<initiative>.md` and delegates one package at a time. To resume in a fresh session, say “Resume docs/plans/export.md” with your plan's path, or “Continue” for a unique matching open plan. The checkout must include the plan and any partial changes. Barret checks the files and outstanding evidence before delegating more work. Required checks that fail or remain pending keep the task open.

## With Kizuna

Run `kizuna opencode` for a temporary session. The binary embeds the same Avalanche file and adds the gateway and role assignments. Rebuild the binary after changing the shared definition. Use the installer below for a persistent configuration with fixed profiles. The launcher keeps OpenCode data under `${XDG_DATA_HOME:-~/.local/share}/kizuna/opencode` across launches; its generated gateway configuration and other XDG directories remain temporary. Persistent session data can contain project conversation history.

This adapter targets the locally tested OpenCode v2.5.1 configuration format. It reads the same user runtime configuration as the gateway. Use `--config-file` to override the location. It uses adapter-specific prompts (not the proposal-only `internal/kizuna/roles/*.md` prompts) and writes only into an explicitly selected, existing project directory. The managed runtime supports local Ollama and LM Studio connections. Invalid runtime mappings fail at startup.

```sh
kizuna install opencode --destination /absolute/path/to/project --gateway http://127.0.0.1:11435/v1 --dry-run
kizuna install opencode --destination /absolute/path/to/project --gateway http://127.0.0.1:11435/v1
kizuna install opencode --destination /absolute/path/to/project --gateway http://127.0.0.1:11435/v1 --config-file /absolute/path/to/config.json
kizuna uninstall opencode --destination /absolute/path/to/project
```

Start and manage the gateway separately only when authorized; the installer does not start a service or manage models. Existing OpenCode project configurations cause a collision and are never overwritten; consequently there is nothing to back up. Uninstall removes an unchanged generated configuration and its receipt only. Edited or missing files cause refusal. The receipt is an accidental-change check, not authentication against a hostile local process. Avoid concurrent edits/installations and use a trusted directory. Inherited parent/global OpenCode settings, plugins and environment can affect behavior: use a clean isolated home and project when verifying, inspect effective settings, and do not rely on the generated config as a security boundary.

Start the gateway separately with the same `--config-file` when using canonical settings; changing the file requires reinstalling the project config and restarting the gateway as appropriate. The adapter does not verify the listener's configuration or identity, so matching files and running configuration are the operator's responsibility. Omitting the option uses the shared user runtime configuration.

The endpoint is syntactically restricted to a numeric IPv4 loopback address and excludes Ollama's standard port; **it does not authenticate the listener**. The operator must verify that the intended Kizuna gateway owns the port and that its runtime and profiles match. By default the gateway requires the configured model and light coordinator already resident at the configured contexts; it does not switch them automatically. Its explicit `--config-file ... --allow-unload` mode can replace the resident heavy model while keeping the light coordinator loaded. The gateway verifies the old heavy model has unloaded before loading its replacement. Only enable it after confirming that other clients are idle. Gateway leases are cooperative; direct clients, other local processes, alternative providers, and indirect local proxies can bypass them. Preventing bypass requires a separately configured, validated OS sandbox/network policy, and localhost-wide rules still permit forwarding via another service. No such sandbox is installed here.

Barret can edit plans under `docs/plans/` and delegate to the four named specialists. Red XIII inspects the project. Cloud edits files. Tifa inspects files and can run approved checks with the optional bridge. Aerith edits Markdown under `docs/` and the root README directly. The bridge's exact-patch approval applies only to its MCP tool. Shell access is denied by default. Developer's edit permission is broad, not a destructive-edit or protected-file safeguard; use a disposable worktree and review changes. Built-in `general` and `explore` are disabled, but inherited settings, plugins, other agents, and tools can change effective permissions. These are OpenCode-level controls, not an OS security boundary; shell denial alone cannot establish isolation. Do not run untrusted tasks or assume protected files are safe without independent isolation.

The original macOS experiment used OpenCode 2.5.1, a CLI-generated canonical config, and the gateway with scripted fake Ollama and non-default model IDs and contexts. It verifies native delegation, role tools, fixture reads and edits, and both MCP tool calls including their role-specific exposure. No real inference or residency is tested.

Run `KIZUNA_TEST_OPENCODE=1 go test ./internal/avalanche/test -run TestAvalancheResume -count=1` with OpenCode on PATH. A scripted loopback provider drives two real OpenCode processes with isolated histories. The direct session saves a plan. The generated configuration resumes from the checkout by invoking `kizuna_plan_status`, then delegates to Tifa and lets Aerith document and close the task. The test uses a simulated inference endpoint.

Run `go test ./internal/kizuna -run TestClientSessionLaunchers` to verify the Go launcher against a simulated OpenCode client. Run `go test ./internal/kizuna/mcp/...` to exercise MCP discovery, permissions, QA history, plans, and patch approval.

## Operator-approved MCP bridge (opt in)

Create two trusted JSON files **outside** the workspace. The manifest uses the `kizuna qa` format and accepts an optional description for discovery, for example `{"smoke":{"argv":["/usr/bin/true"],"timeout":60,"description":"Verify basic tool availability"}}`. The policy contains absolute paths, an explicit list of approved manifest names, and exact reviewed patches inline.

```json
{
  "workspace": "/absolute/project",
  "manifest": "/absolute/operator/qa.json",
  "checks": ["smoke"],
  "patches": {
    "docs-1": {
      "path": "README.md",
      "preimage_sha256": "REPLACE_WITH_64_LOWERCASE_HEX_DIGITS",
      "diff": "--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-old\n+new\n"
    }
  }
}
```

Review the complete command, test code, preimage hash, and diff before listing them in the policy. Each patch targets one existing UTF-8 Markdown file. The installer validates patch preimages and the bridge loads the approved manifest entries and diffs into memory. The running bridge rejects stale patches on preview or apply. An already applied patch can stay in the policy when restarting the bridge to retrieve QA history. Calling an unapproved identifier or passing extra arguments fails. Use `"checks": []` or `"patches": {}` when those operations are unused. An empty manifest object is valid when there are no checks. The installed destination must equal the policy workspace.

```sh
kizuna install opencode --destination /absolute/project --gateway http://127.0.0.1:11435/v1 --mcp-policy /absolute/operator/policy.json --dry-run
# Repeat without --dry-run only after review.
```

The bridge accepts at most 1 MiB per JSON input line (including its newline) and per policy or manifest file. Oversized lines are discarded through the next newline; malformed, duplicate-key, non-finite, invalid UTF-8, and excessively nested JSON is rejected. The Go decoder limits JSON nesting to 256 levels. Initialize requires a protocol version, capabilities object, and client name/version before tools are enabled. Notifications receive no response and do not execute tools.

MCP QA runs the exact approved argv (the executable must be absolute) under macOS `/usr/bin/sandbox-exec`, with no shell wrapper. If unavailable or setup fails, execution fails closed; there is no unsandboxed fallback. The sandbox denies network and writes except a fresh scratch directory, denies reads under the operator's home except the selected workspace and scratch, and provides a minimal environment, closed stdin and no inherited extra descriptors. Checks that need workspace writes or network will fail. Use a workspace that does not include sensitive home directories.

Stdout and stderr are drained concurrently to in-memory tails of at most 16,384 raw bytes each, decoded as UTF-8 with replacement; encoded returned text can exceed that byte count. Truncation flags indicate discarded output. Timeout kills the process group and reports 124; setup errors report 125. Inherited pipes are drained only while immediately readable and no later than the deadline; surviving descendants' output may be omitted. The runner attempts to kill the original process group even on normal exit, but detached descendants can survive and keep scratch open. Sandbox restrictions still apply to descendants, but this is not a process, CPU, memory, or scratch-size limit. Other callers of the shared check runner are not sandboxed.

The Go installer launches `kizuna mcp` using the absolute executable path recorded at installation. OpenCode adds the server prefix `kizuna_` to each stdio tool name. Direct MCP callers use the names without the prefix, including `qa_run` and `docs_apply`.

| OpenCode tool | Arguments | Avalanche agents | Result |
| --- | --- | --- | --- |
| `kizuna_qa_list` | None | Barret, Tifa | Approved check names, commands, timeouts and descriptions when provided |
| `kizuna_qa_run` | `check` | Tifa | Sandbox result and a `run_id` for the QA handoff |
| `kizuna_qa_result` | `run_id` | Barret, Tifa | Saved result, including start and finish times and the Git status captured before execution when available |
| `kizuna_docs_preview` | `patch_id` | Aerith | Exact approved diff after validating the current file |
| `kizuna_docs_apply` | `patch_id` | Aerith | Applies the exact approved diff |
| `kizuna_plan_status` | `path` (such as `docs/plans/export.md`) | Barret, Aerith | Open and completed checkboxes, labelled notes such as dependencies and evidence, and the Markdown source |

QA results, including failed runs and captured output, are stored in private files under `${XDG_STATE_HOME:-~/.local/state}/kizuna/qa-runs` and can be retrieved across bridge restarts with the same workspace and policy path. Share the run ID in the QA handoff. The Git snapshot reports the branch and working-tree status within the workspace and can be unavailable or truncated. It records Git status labels and paths, which can remain identical after edits to an already modified file. Plan status reports what is recorded in the Markdown. Use the QA evidence and current files to confirm task completion.

The generated permissions apply in OpenCode. A direct MCP client with access to the policy can invoke the bridge tools. The bridge and documentation tool run unsandboxed. Markdown writes use best-effort race checks and may preserve only mode bits. Treat the policy and manifest as operator inputs. Another same-user process can alter them, bridge code, executables, workspace, or config before startup. Inherited OpenCode settings and plugins may grant additional capabilities.

The QA sandbox is **not confidentiality isolation**: reads outside the operator's home are broadly permitted, workspace reads are permitted, and output returns to the model. Secrets in those locations can leak through output; approved programs can also spawn processes. Sandbox-exec is macOS-specific and does not protect against the invoking user, root, kernel vulnerabilities, or unsandboxed processes. Use a trusted, quiescent disposable workspace, review all executable and test code, and use independent isolation for hostile code or sensitive data.
