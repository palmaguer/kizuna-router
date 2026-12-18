package kizuna

const help = `Kizuna — local model orchestration

Usage: kizuna COMMAND [options]

Configuration:
  connect                 Register local or cloud connections
  refresh                 Report model availability and fallback use
  init                    Create a runtime config from explicit assignments
  models                  List model IDs from registered connections or an endpoint
  config show|set-role    Show or update saved role assignments

Runtime:
  status                  Show configured models and which ones are loaded
  switch PROFILE          Prepare a model by profile or role
  run ROLE                Run a task with the model assigned to a role
  dispatch REPORT         Run an approved coordinator handoff
  qa CHECK                Run a named check from a trusted manifest
  recover                 Clear guards left by interrupted operations
  gateway                 Start the model gateway on loopback

Additional tools:
  manual                  Run one request through a manually managed compatible API
  responses|anthropic     Start a standalone client protocol bridge on loopback
  guarded-qa              Execute a check with explicit acknowledgement of its effects
  docs                    Preview or apply one operator-approved Markdown patch
  mcp                     Serve operator-approved QA and documentation tools
  claude-run              Run a prompt through a persistent Claude adapter

Agent integrations:
  opencode|codex|claude|pi              Launch an agent with a temporary gateway
  install opencode|codex|claude|pi      Generate persistent client settings
  uninstall opencode|codex|claude|pi    Remove unchanged generated settings

Run kizuna help for the project guide or kizuna COMMAND --help for command details.
`

const guide = `Kizuna — local model orchestration

Kizuna connects Ollama or LM Studio to your terminal workflows. A runtime
config records the backend endpoint, model profiles, and assignments for
the coordinator, architect, developer, QA, and docs roles.

Get started
  1. Start Ollama or LM Studio with models already installed.
  2. Register connections with kizuna connect --interactive. List models
     with kizuna models --registered and assign roles with
     kizuna config set-role --registered --role ROLE --model CONNECTION=MODEL.
     Set ordered fallbacks with repeated --fallback-route CONNECTION=MODEL.
  3. From your project, run kizuna opencode, kizuna codex, kizuna claude,
     or kizuna pi. Install your chosen client and make it available on PATH.
     Kizuna launches it with the coordinator model and a temporary gateway
     on loopback. Exiting the client closes the gateway.

Configuration
  The default config is ~/.config/kizuna/runtime.json. An absolute
  XDG_CONFIG_HOME changes it to $XDG_CONFIG_HOME/kizuna/runtime.json.
  Use --config with configuration commands or --config-file with runtime
  and agent commands to select a different file.
  Use kizuna config show to see assignments, kizuna status to see loaded
  models, and kizuna refresh to see which roles would use the fallback.
  The gateway uses the configured fallback if an assigned model is missing
  and the fallback is available.

Run tasks from the terminal
  kizuna run coordinator --input TASK.md
  kizuna qa unit --workspace . --manifest checks.json

Persistent client setup
  kizuna install CLIENT generates client settings for a gateway you start
  separately. Use kizuna uninstall CLIENT to remove unchanged generated files.

Run kizuna --help for the command list. Run kizuna COMMAND --help for options,
file locations, and how the command uses them.
`
