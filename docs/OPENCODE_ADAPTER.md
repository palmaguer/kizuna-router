# Experimental OpenCode adapter

This adapter targets the locally tested OpenCode v2.5.1 configuration format. It reads the same user runtime configuration as the gateway. Use `--config-file` to override the location. It uses adapter-specific prompts (not the proposal-only `roles/*.md` prompts) and writes only into an explicitly selected, existing project directory. The canonical runtime supports only local Ollama providers, not generic OpenAI or Anthropic backends; unsupported or invalid mappings fail rather than falling back. This is not a generic endpoint integration.

```sh
python3 kizuna_opencode.py install --destination /absolute/path/to/project --gateway http://127.0.0.1:11435/v1 --dry-run
python3 kizuna_opencode.py install --destination /absolute/path/to/project --gateway http://127.0.0.1:11435/v1
python3 kizuna_opencode.py install --destination /absolute/path/to/project --gateway http://127.0.0.1:11435/v1 --config-file /absolute/path/to/config.json
python3 kizuna_opencode.py uninstall --destination /absolute/path/to/project
```

Start and manage the gateway separately only when authorized; the installer does not start a service or manage models. Existing OpenCode project configurations cause a collision and are never overwritten; consequently there is nothing to back up. Uninstall removes an unchanged generated configuration and its receipt only. Edited or missing files cause refusal. The receipt is an accidental-change check, not authentication against a hostile local process. Avoid concurrent edits/installations and use a trusted directory. Inherited parent/global OpenCode settings, plugins and environment can affect behavior: use a clean isolated home and project when verifying, inspect effective settings, and do not rely on the generated config as a security boundary.

Start the gateway separately with the same `--config-file` when using canonical settings; changing the file requires reinstalling the project config and restarting the gateway as appropriate. The adapter does not verify the listener's configuration or identity, so matching files and running configuration are the operator's responsibility. Omitting the option uses the shared user runtime configuration.

The endpoint is syntactically restricted to a numeric IPv4 loopback address and excludes Ollama's standard port; **it does not authenticate the listener**. The operator must verify that the intended Kizuna gateway owns the port and that its runtime and profiles match. By default the gateway requires the configured model and light coordinator already resident at the configured contexts; it does not switch them automatically. Its explicit `--config-file ... --allow-unload` mode can replace the resident heavy model while keeping the light coordinator loaded. The gateway verifies the old heavy model has unloaded before loading its replacement. Only enable it after confirming that other clients are idle. Gateway leases are cooperative; direct clients, other local processes, alternative providers, and indirect local proxies can bypass them. Preventing bypass requires a separately configured, validated OS sandbox/network policy, and localhost-wide rules still permit forwarding via another service. No such sandbox is installed here.

The coordinator delegates; architect, QA, and docs inspect and report; developer can edit files directly. All roles deny shell and default-deny unlisted permissions. Without the opt-in bridge below QA and docs only propose work. Developer's edit permission is broad, not a destructive-edit or protected-file safeguard; use a disposable worktree and review changes. Built-in `general` and `explore` are disabled, but inherited settings, plugins, other agents, and tools can change effective permissions. These are OpenCode-level controls, not an OS security boundary; shell denial alone cannot establish isolation. Do not run untrusted tasks or assume protected files are safe without independent isolation.

The opt-in test uses actual OpenCode, CLI-generated canonical config, and the real gateway with scripted fake Ollama and non-default model IDs and contexts. It verifies native delegation, role tools, fixture reads and edits, and both MCP tool calls including their role-specific exposure. No real inference or residency is tested.

Run the isolated macOS test with `KIZUNA_OPENCODE_E2E=1 PYTHONDONTWRITEBYTECODE=1 TMPDIR="$HOME/.hermes/cache/scratch" python3 -m unittest discover -s tests -p 'test_opencode*e2e.py' -v`. It pins `/opt/homebrew/bin/opencode` and requires version 2.5.1 and `sandbox-exec`.

## Operator-approved MCP bridge (opt in)

Create two trusted JSON files **outside** the workspace. The manifest uses the `agentctl` format; for example `{"smoke":{"argv":["/usr/bin/python3","-m","unittest"],"timeout":60}}`. The policy contains absolute paths, an explicit list of approved manifest names, and exact reviewed patches inline:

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

The operator independently reviews the complete command, test code, preimage hash, and diff. This example hash and diff are placeholders, not an approval. Each patch targets one existing UTF-8 Markdown file; the bridge validates the entire policy and previews each patch at startup, and snapshots the manifest and diffs in memory. Preimage checking makes a patch normally one-shot; a stale patch prevents startup, so remove/update it in a newly reviewed policy before restarting. Calling an unapproved identifier or passing extra arguments fails. Manifest and policy may not reside in the workspace. The installed destination must equal the policy workspace.

```sh
python3 kizuna_opencode.py install --destination /absolute/project --gateway http://127.0.0.1:11435/v1 --mcp-policy /absolute/operator/policy.json --dry-run
# Repeat without --dry-run only after review.
```

The bridge accepts at most 1 MiB per JSON input line (including its newline) and per policy or manifest file. Oversized lines are discarded through the next newline; malformed, duplicate-key, non-finite, invalid UTF-8, and excessively nested JSON is rejected. The Python JSON decoder's recursion limit determines the nesting ceiling; it is not a fixed protocol depth. Initialize requires a protocol version, capabilities object, and client name/version before tools are enabled. Notifications receive no response and do not execute tools.

MCP QA runs the exact approved argv (the executable must be absolute) under macOS `/usr/bin/sandbox-exec`, with no shell wrapper. If unavailable or setup fails, execution fails closed; there is no unsandboxed fallback. The sandbox denies network and writes except a fresh scratch directory, denies reads under the operator's home except the selected workspace and scratch, and provides a minimal environment, closed stdin and no inherited extra descriptors. Checks that need workspace writes or network will fail. Use a workspace that does not include sensitive home directories.

Stdout and stderr are drained concurrently to in-memory tails of at most 16,384 raw bytes each, decoded as UTF-8 with replacement; encoded returned text can exceed that byte count. Truncation flags indicate discarded output. Timeout kills the process group and reports 124; setup errors report 125. Inherited pipes are drained only while immediately readable and no later than the deadline; surviving descendants' output may be omitted. The runner attempts to kill the original process group even on normal exit, but detached descendants can survive and keep scratch open. Sandbox restrictions still apply to descendants, but this is not a process, CPU, memory, or scratch-size limit. Other `agentctl.run_check` callers are not sandboxed.

The optional bridge registers two local stdio tools, `kizuna_qa_run` (`check`) and `kizuna_docs_apply` (`patch_id`). Only QA and docs respectively receive explicit permission. MCP permissions and prompts are not independently enforced by the server: any client able to launch it with that policy can invoke either tool. The bridge and documentation tool run unsandboxed; Markdown writes have best-effort race checks, not atomic protection against hostile concurrent writers, and may not preserve metadata beyond mode bits. Policy and manifest are trusted operator inputs, not authentication: another same-user process can alter them, bridge code, executables, workspace or config before startup. Snapshotting only fixes policy data for a running process. Inherited OpenCode settings and plugins may grant additional capabilities.

The QA sandbox is **not confidentiality isolation**: reads outside the operator's home are broadly permitted, workspace reads are permitted, and output returns to the model. Secrets in those locations can leak through output; approved programs can also spawn processes. Sandbox-exec is macOS-specific and does not protect against the invoking user, root, kernel vulnerabilities, or unsandboxed processes. Use a trusted, quiescent disposable workspace, review all executable and test code, and use independent isolation for hostile code or sensitive data.
