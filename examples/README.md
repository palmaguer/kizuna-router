# Examples

Install Kizuna in a Python environment using the [installation guide](../README.md#install). Run the examples from this checkout with that environment active.

- [Pi through Kizuna](pi/README.md) has paired runtime and Pi configurations for Ollama and LM Studio.
- [QA checks](qa/checks.json) is a sample manifest. Use it explicitly with `agentctl qa unit --workspace . --manifest examples/qa/checks.json`.

Generate the active runtime configuration outside the checkout with `kizuna connect --interactive`. Select LM Studio with `--provider lmstudio`. The example JSON files are for local smoke tests and experimentation.
