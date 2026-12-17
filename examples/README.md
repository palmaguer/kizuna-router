# Examples

[Install Kizuna](../README.md#install) and run the examples from this checkout.

- [Pi through Kizuna](pi/README.md) has paired runtime and Pi configurations for Ollama and LM Studio.
- [QA checks](qa/checks.json) is a sample manifest. Activate the [test environment](../README.md#tests), then run `kizuna qa unit --workspace . --manifest examples/qa/checks.json`.

Generate the active runtime configuration outside the checkout with `kizuna connect --interactive`. Select LM Studio with `--provider lmstudio`. Use that profile with `kizuna opencode`, `kizuna codex`, `kizuna claude`, or `kizuna pi` to launch a session. The example JSON files are for local smoke tests and experimentation. [Agent sessions](../docs/KIZUNA_CLI.md#agent-sessions)
