# Connection, routing, and fallback confirmation

This document describes the full design. See the [CLI guide](KIZUNA_CLI.md) for the registered routing commands available today.

The current implementation supports ordered routing, verified resident local models, idle eviction under memory pressure for dedicated LM Studio, and a shared macOS confirmation dialog for interactive launches of all four clients. Cold-load admission is available for dedicated LM Studio on Apple Silicon with a validated peak bound. The table describes the planned confirmation interfaces inside the clients.

## Register connections and assign roles

1. `kizuna connect --interactive` saves a named connection. For a local connection, select the runtime adapter and endpoint. For a cloud connection, select the protocol and endpoint and provide a credential reference.
2. Role setup queries the registered connections and shows their available models grouped by connection. Choose a primary model and an ordered list of optional fallback models for each role. A selection identifies both its connection and model ID.
3. Start an agent session and submit a task. Kizuna resolves the requested role to its primary model.

## Route the task

When a local route needs a model load, Kizuna checks the shared RAM and VRAM budget. If it cannot verify that the load fits, it may unload only idle models it manages, keeps the coordinator loaded, and checks again. A load with an unverified memory budget is blocked. This applies to both primary and fallback local models. See the [memory decision](adr/0001-verify-memory-before-loading-local-models.md).

A resident local model in a registered route is adopted by default when its current identity and context can be verified. An explicit opt-out prevents adoption. The coordinator remains protected, including when the same model is assigned to another role. Dedicated LM Studio supports idle eviction under a configurable host memory floor for resident inference. It combines an exclusive, authenticated endpoint, the inference leases, and runtime telemetry. An idle snapshot is insufficient for eviction if another client can start inference before the unload reaches the runtime. See [Dedicated LM Studio](KIZUNA_CLI.md#dedicated-lm-studio).

When the primary route cannot start, try the fallback routes in the order configured for that role. Either a local or a cloud route may come first. If all candidates fail before the task starts, return the attempted routes, the reason each was skipped or failed, and the coordinator option when its model is available. If work already started or its outcome is uncertain, report that state so the task can be inspected before any replay.

```mermaid
flowchart TD
    A["connect: register local or cloud connections"] --> B["Discover models by connection"]
    B --> C["Assign each role a primary and optional fallbacks"]
    C --> D["Agent submits a task for a role"]
    D --> E["Try the primary route"]
    E --> P{"Does the local model need loading?"}
    P -->|No| F{"Can the route start?"}
    P -->|Yes| Q{"Verified fit in RAM and VRAM?"}
    Q -->|Yes| R["Load the model"]
    Q -->|No| S["Unload idle managed models; keep coordinator"]
    S --> T{"Verified fit after checking again?"}
    T -->|Yes| R
    T -->|No| H
    R --> F
    F -->|Yes| G["Run the task with the requested role"]
    F -->|No| H{"Configured fallback left?"}
    H -->|Yes| I["Try the next fallback in configured order"]
    I --> P
    H -->|No| J{"Client can ask the user?"}
    J -->|No| K["Return a structured error"]
    J -->|Yes| L["Show failed routes and available actions"]
    L -->|Retry| E
    L -->|Use coordinator once| M["Recheck coordinator availability"]
    M -->|Available| G
    M -->|Unavailable| L
    L -->|Cancel| N["Stop this task and show the reason"]
```

## Show the same choice in each agent

The client pauses the failed task and shows the role, the primary and fallback failures, and the coordinator's model name. The user decision applies only to that task.

| Client | Proposed presentation |
| --- | --- |
| Pi | The Kizuna extension opens a terminal selection dialog with the three actions. [Pi extensions](https://docs.pi.dev/latest/extensions) |
| OpenCode | The Kizuna TUI plugin opens a selection dialog in the session that owns the failed task. [OpenCode TUI plugins](https://opencode.ai/docs/build/plugins/cli/) |
| Codex | A Codex integration presents a structured choice in the active thread. An MCP elicitation form is a candidate when the client supports it. [Codex App Server](https://learn.chatgpt.com/docs/app-server) |
| Claude Code | A Claude Code integration presents the same choice in the active terminal session. An MCP elicitation form is a candidate when the client supports it. [Claude Code elicitation](https://claude.com/changelog/mcp-elicitation) |

- **Retry** starts again with the primary route and checks current availability and memory. It can help after the user starts a runtime or frees memory. Each retry requires a new choice if all routes still fail.
- **Use coordinator once** authorizes just the pending task. Kizuna checks that the coordinator's model is still available, then uses it with the originally requested role, context, and permissions. The saved assignment stays the same. If the coordinator model is unavailable, show the updated reason and offer Retry and Cancel.
- **Cancel** ends the pending task and returns the failure reason. Dismissing the prompt has the same effect.

The gateway returns a structured error when it has no client capable of presenting the choice and returning the user's response. Plain HTTP clients and scripts receive that error without waiting for terminal input. Cloud inference endpoints participate in routing; confirmation belongs to the agent client through which the user started the task.
