# Kizuna v1 — Implementation Plan

## Goal and scope

Deliver a local-first agent team with configurable model endpoints, model discovery and safe lifecycle management, integrated sequentially with OpenCode, Codex, and Claude Code. Keep all project artifacts and instructions in English. Local coordinators and specialists may use Ollama, llama.cpp, LM Studio or other compatible local endpoints. The current Yama models are an example, never a requirement. Future cloud coordinators are out of scope for v1.

## Non-negotiable constraints

- Do not modify the user's existing client configuration or agent instruction files without explicit approval; test using isolated temporary project/configuration directories. Do not rewrite existing user changes. Do not use secrets in files, outputs or tests.
- Preserve existing `agentctl`/`model-switch` behavior and existing tests unless explicitly migrated with a compatible path. Managed runtime support covers Ollama and LM Studio and requires a configured lightweight coordinator.
- Enforce one managed heavy model at a time only where the runtime provides a verifiable lifecycle adapter. Stop safely when an endpoint cannot prove lifecycle state; never silently claim enforcement for generic OpenAI/Anthropic APIs. External clients may bypass cooperative locks; document this boundary.
- Endpoint is local by default. A non-loopback endpoint requires explicit user confirmation before sending any task or context. Compatibility is not proof of model discovery, tool calling, streaming, residency or lifecycle control. Fail closed, show unknown capability, and report any substitution by an explicitly selected fallback.
- Coordinator, architect, developer, QA runner and docs roles have distinct duties. Developer owns tests; QA executes only approved manifests and reports real exit statuses. Docs review uses accepted diff plus real evidence. Prompts are not permission boundaries.
- Use test-driven development, targeted tests then complete regression tests. Never progress to the next client until the previous phase's tests and real harness discovery/delegation pass. If a gate is blocked, report the exact blocker rather than proceeding or claiming success.

## Phase 0 — Baseline and contracts

- Inventory existing code, roles, clients and configuration without exposing credentials. Record versions and baseline tests.
- Design canonical role/provider configuration, strict endpoints, model identity/context, optional small/light coordinator, and managed/unmanaged runtime capabilities. Choose TOML only if the Python version supports an available parser; no undocumented package installation.
- Define tests for safety, discovery, routing, backward compatibility, and an isolated client fixture. Establish permission/rollback strategy and no implicit edits to `AGENTS.md`, `CLAUDE.md`, or global client settings.

Gate: existing suite green; design and test setup documented.

## Phase 1 — Shared runtime and configuration

- Add an interactive setup plus non-interactive CLI and canonical config. Discover model IDs using Ollama native or compatible model-list APIs; allow explicit manual model ID when discovery is unavailable, clearly marked unverified. Never load or download models as part of discovery. Separate prompt task data from secrets.
- Support named connections with explicit role assignments and one general fallback. Refresh must report availability without changing assignments. At request time, use the configured fallback only when the assigned model is missing from the verified local inventory. Stop before inference when neither is available.
- Route roles to configured providers/IDs. Define light/heavy explicitly rather than infer from model size. Verify API identity and handle missing capabilities without fallback.
- Add a runtime adapter contract, with Ollama and LM Studio lifecycle control and generic OpenAI-/Anthropic-compatible inference clients. Generic endpoints do not promise model management; the task must fail closed if the configured heavy-model policy is not enforceable. Address locks across clients, inflight requests and crashes within the documented cooperative boundary.
- Update documentation and provide dry-run configuration. Create the runtime file outside the checkout during setup.

Gate: all unit/integration tests, including fake HTTP servers and security cases, plus non-mutating real endpoint discovery. No live workloads interrupted.

## Phase 2 — OpenCode pilot

- Build an adapter for the installed/documented version with canonical prompts and provider/model mapping; isolate project configuration and role permissions. Coordinator uses the user-selected local small model; developer is tool-capable, QA cannot edit source/test files, docs is limited to Markdown where enforceable. Describe limits honestly.
- Ensure every local heavy model invocation enters the lifecycle guard for its full duration; a prompt telling the native agent to use the guard is not enforcement. If OpenCode direct calls bypass the guard, implement and verify a controlled provider gateway or equivalent before claiming native integration.
- Add installer dry-run, collision detection, safe installation in a scratch project and uninstall/rollback where ownership is proven. No global config changes.
- Test native discovery, actual delegation to distinct configured model(s), actual tool use in a disposable test project, effective model identity, expected QA permissions and guards; inspect harness output rather than trusting agent statements. Test failed lifecycle and concurrent requests.

Gate: automated tests plus observed safe end-to-end real runtime/harness checks pass. If native routing cannot enforce guard, stop here and document the blocker.

## Phase 3 — Codex adapter (only after OpenCode gate)

- Respect Codex provider inheritance. Design a local-only session/bridge that preserves tool autonomy and the guard; do not claim per-subagent provider switching that is unsupported.
- Provide a skills-based command interface and isolated install/rollback. Preserve canonical roles and validate effective model and permissions.
- Repeat integration and regression tests and real session discovery/delegation, same safety gates as OpenCode.

Gate: full pass before Claude Code work.

## Phase 4 — Claude Code adapter (only after Codex gate)

- Implement native agent/skill adapter with documented restrictions and isolate all configuration. Document Ollama Anthropic-compatible API limitations and the upstream support boundary for non-Claude models.
- Verify real local model selection, safe native delegation, tool use and permissions, lifecycle guard and full suite; no hidden cloud fallbacks.

Gate: full pass and evidence report.

## Phase 5 — Release verification

- Validate fresh installation and removal in temporary projects, docs in English, migration from existing project, config changes and full test suite.
- Write a concise report distinguishing observed local behavior, simulated tests, remaining limits and any unverified client/runtime combination. Never describe unsupported provider APIs or prompt-only restrictions as hard enforcement.

## Phase status

- Phase 0: baseline completed. Initial suite: 24 tests passed; 2026-12-15. No Git repository was detected at the project location.
- Phase 1: in progress. The CLI supports guided and non-interactive named Ollama and LM Studio connection setup, role and fallback assignments, and inventory refresh. The managed gateway checks availability on each request and reports substitutions. Other OpenAI-/Anthropic-compatible local endpoints have an experimental manual-residency one-shot inference CLI, but are not integrated with native agents or lifecycle enforcement. Model listing does not establish inference or tool capability. The existing controller requires one configured light model. Do not treat Phase 1 as complete.
- Phase 2: baseline integration gate passed with limitations. An isolated real-model test with generated configuration and shared locks passed two separate coordinator tasks: Qwen3.5 9B delegated to Qwen4 262K and Qwen3.6 workers, each read a fixture, and managed switching unloaded light, unloaded Qwen4, loaded Qwen3.6 and reloaded light. One combined task encountered title contention; explicit titles and separate tasks worked. The coordinator made an invalid follow-up in one task; no claim of reliable end-to-end project work. The generated adapter's optional operator-approved QA/docs MCP bridge passed mock-backed OpenCode tests, not a real-model QA/docs phase. Proxy restored. Other clients can bypass cooperative locks; QA runs with operator privileges; docs concurrent-edit guards are best-effort. Evidence is ephemeral: ~/.hermes/cache/scratch/kizuna-live-canonical-f29zios1/evidence.jsonl. Relay buffers output.
- Phase 3: native delegation and scratch-file editing passed with actual Codex 0.177.4, Qwen3.5 9B coordinator and Qwen4 262K developer. Qwen3.6 produced invalid patches twice and is not verified for this role. The Responses bridge validates a strict patch subset and does not replace filesystem permissions. Tool permissions remain inherited from Codex; QA/docs are not verified as role-specific hard boundaries. Evidence (ephemeral): ~/.hermes/cache/scratch/live-codex-qwen4-bounded/.
- Phase 4: actual Claude Code 2.1.345 with local Qwen3.5 9B coordinator and Qwen4 262K worker completed native delegation and scratch-fixture Read through the opt-in no-cache bridge and guarded gateway. The model made an incorrect extra character-count claim; error-result translation remains mock-tested. Bridge lacks cache semantics and usage counts are synthetic. An isolated read-only launcher and installer exist; the launcher has not been verified end-to-end with the real client and cannot edit or run QA. Evidence (ephemeral): ~/.hermes/cache/scratch/claude-real-rerun-1216/evidence.jsonl.
- Phase 5: pending.
