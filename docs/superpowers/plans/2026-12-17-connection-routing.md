# Connection Routing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Register local and cloud connections, route each role through its configured model order, and obtain per-task confirmation before reusing the coordinator.

**Architecture:** Store connections separately from role assignments. Route by connection and model identity with a shared local residency policy. Expose structured routing failures to a client integration that returns a human decision for the pending task.

**Tech Stack:** Go, HTTP provider adapters, Pi extensions, OpenCode plugins, Codex and Claude Code MCP elicitation.

**Spec:** [Connection routing design](../../CONNECTION_ROUTING_DESIGN.md)

## Constraints and review focus

- Preserve the existing runtime file format for existing single-provider configurations.
- Check available memory and the upper bound for a load before issuing any local load. Unknown capacity, unknown allocation, or ambiguous prior work blocks the operation.
- Count shared memory once. Keep the coordinator resident and evict only Kizuna-managed models whose idle state can be established.
- Keep secrets out of configuration. Bind approval to one pending task in its originating session.
- Never retry a task with possible side effects after an uncertain upstream outcome.

## Tasks

- [x] Register named connections in a separate file through `connect`. Preserve legacy assignments and expose registered connection discovery through `models`.
- [x] Extend role setup and routing to reference connection-qualified model IDs and an ordered list of fallbacks. Use the same order in the CLI and gateway.
- [x] Admit cold loads for dedicated LM Studio on Apple Silicon when the operator supplies a validated peak unified-memory bound for the exact model variant and context. Check the live budget under the load lease, then verify residency, identity, and context. Local routes without a supported cold-load path require verified residency and advance to the next configured route when blocked.
- [x] Report exhausted routes with their reasons. In interactive macOS agent sessions, offer Retry, Use coordinator once when its model is verified resident, and Cancel through Kizuna's dialog. Return an error with the routing reasons when no confirmation channel is available.
- [ ] Extend cold-load admission to other runtimes and platforms once their memory budgets and protection for resident models can be verified.
- [ ] Expose a structured unavailable-route result with reasons, coordinator availability, and a one-time task reference. Wire Retry, Use coordinator once, and Cancel to native input inside Pi, OpenCode, Codex, and Claude Code.
