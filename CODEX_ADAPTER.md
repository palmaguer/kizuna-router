# Experimental Codex adapter

This adapter targets **Codex CLI 0.177.4**, Python 3.9+, and the canonical JSON runtime configuration. It generates a separate `CODEX_HOME`, not project or global Codex settings. The coordinator and four native agent definitions select the exact configured model tags; agents inherit the coordinator's `kizuna` Responses provider. Context windows come from the user configuration, not automatic detection. Changes to the canonical configuration require reinstalling into a new empty home and synchronizing the separately managed bridge/gateway.

Obtain the exact official version-tagged catalog before installation:

```sh
curl -fL https://raw.githubusercontent.com/openai/codex/rust-v0.177.4/codex-rs/models-manager/models.json -o /absolute/path/to/codex-0.177.4-models.json
shasum -a 256 /absolute/path/to/codex-0.177.4-models.json
# Expected: 46a084eb29fd60c0c70794695f30cf0a427f02622e5c5888001bd010de64d8cb
mkdir /absolute/path/to/empty-codex-home
python3 kizuna_codex.py install --destination /absolute/path/to/empty-codex-home --bridge http://127.0.0.1:11436/v1 --config-file /absolute/path/to/runtime.json --template-catalog /absolute/path/to/codex-0.177.4-models.json --dry-run
# After review, repeat without --dry-run.
CODEX_HOME=/absolute/path/to/empty-codex-home codex exec --sandbox read-only 'Your task'
python3 kizuna_codex.py uninstall --destination /absolute/path/to/empty-codex-home
```

The supplied catalog must match the pinned SHA-256 byte-for-byte. Its `gpt-5.5` entry provides the 0.177.4 schema and inherited Codex instructions, **not a claim that a local model is GPT-5.5**. Generated entries restrict input to text and set the default reasoning level to null and supported reasoning levels to an empty list. Codex 0.177.4 then sends an empty reasoning object, so the backend uses its own default; this does not turn thinking off. The bridge rejects explicitly selected efforts instead of silently discarding them. Other inherited metadata does not establish the model's actual capabilities. User-configured context is an assertion, not measurement. Compatibility with other Codex versions is unverified.

The bridge validates both returned custom calls and incoming custom-call history with a dependency-free, fail-closed **subset** of the pinned 0.177.4 Lark grammar, not a full Lark parser or a guarantee Codex will apply every accepted patch. It accepts LF-delimited add, delete, and update hunks, optional move, context and end-of-file markers; add requires a `+` line and update requires a `+` or `-` line. The end marker may omit its final LF. It rejects patches over 256 KiB UTF-8, CR and other control characters except tabs in content, and paths that are absolute, contain backslashes, colons or tabs, have empty, `.` or `..` components, or have leading/trailing whitespace. Some grammar-valid patches are therefore rejected. Invalid incoming history is rejected before forwarding; invalid model calls fail before emitting a call and latch the bridge closed. No parser dependency is installed.

**This validation is not a filesystem sandbox.** Relative paths can traverse symlinks or be affected by races, mounts, and platform behavior. Codex executes the tool; its sandbox and approval settings, if enabled, remain responsible for filesystem access. Independently isolate untrusted workloads and review changes.

Installation requires an explicitly selected existing empty non-symlink directory, refuses collisions, and writes exclusively. Dry-run does not write. Uninstall removes only the generated files if all still match the receipt, leaving runtime files Codex itself may create. Edited or missing generated files cause refusal. The receipt is an accidental-change check, not authentication; do not use a hostile or concurrently modified directory. Use a fresh home per session, protect it from other local users, and clean up the remaining session files yourself after review.

The adapter does not start or authenticate a listener, start the Responses bridge or gateway, load models, verify residency, or enforce consistent configurations across processes. The bridge URL must be a numeric IPv4 loopback HTTP `/v1` URL on an explicit port other than 11434; this does not prove which service owns the port. The integrated opt-in test exercises the bridge and guarded gateway against a scripted fake Ollama. A real-model experiment delegated an edit but the worker emitted an invalid patch and the bridge rejected it; successful real-model editing remains unverified.

Generated configuration uses read-only sandbox mode and on-request approvals for all roles. Developer may request changes; other roles are instructed not to edit or execute commands. Developer instructions adapt shared role principles while replacing the proposal-only unified-diff directive with a native apply_patch example; the shared `roles/*.md` documents are not directly loaded, so role integration remains incomplete. Prompt instructions do not guarantee model compliance or patch applicability. Instructions are not enforcement and these settings do not provide role-specific tool ACLs. Inheritance, project configuration, plugins, command-line overrides, approvals, and same-user processes can affect behavior. This is not a complete security boundary. Use a trusted disposable workspace, review approvals, and independently isolate untrusted workloads and network access.

## Verification

The opt-in test runs the actual installed Codex 0.177.4 in a fresh home and scratch workspace against a scripted loopback Responses server. It checks that a coordinator request carries `light-model:local` and that a native `developer` subagent request, with no model override in the spawn call, carries `heavy-model:local` to the same local provider. On macOS `sandbox-exec` denies outbound networking except loopback for the test; other loopback services remain reachable, so this is not listener authentication. No inference engine or cloud service participates.

```sh
KIZUNA_CODEX_E2E=1 KIZUNA_CODEX_TEMPLATE=/absolute/path/to/codex-0.177.4-models.json TMPDIR="$HOME/.hermes/cache/scratch" PYTHONDONTWRITEBYTECODE=1 /opt/homebrew/bin/python3 -m unittest discover -s tests -p test_kizuna_codex.py -v
```

The test pins `/opt/homebrew/bin/codex`, requires macOS `sandbox-exec`, and is skipped unless explicitly enabled. Normal unit tests use a small synthetic template with the hash check patched and do not validate Codex's full schema; the opt-in test exercises the pinned real schema with Codex itself.

The integrated bridge test additionally uses a fake Ollama and enables managed switching on its disposable gateway. It runs Codex with its internal sandbox disabled only inside an outer macOS sandbox that denies outbound non-loopback connections and writes outside the scratch tree, since nested seatbelt application fails on macOS. A scripted fake produces an `apply_patch` call that edits one disposable fixture, and the test verifies the exact diff and lane locks. The outer sandbox does not prevent reads elsewhere. It does not validate grammar preservation, real model inference, or Codex's own read-only sandbox:

```sh
KIZUNA_CODEX_BRIDGE_E2E=1 KIZUNA_CODEX_TEMPLATE=/absolute/path/to/codex-0.177.4-models.json PYTHONDONTWRITEBYTECODE=1 /opt/homebrew/bin/python3 -m unittest discover -s tests -p test_codex_bridge_e2e.py -v
```
