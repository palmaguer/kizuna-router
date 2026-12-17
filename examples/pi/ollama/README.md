# Ollama backend for Pi

With the local Ollama server running, check that `qwen3.5:9b` is installed and inspect which models are resident. Use the following from the Kizuna checkout.

```sh
kizuna models --provider ollama --endpoint http://127.0.0.1:11434
agentctl status --config-file examples/pi/ollama/runtime.json
# If the tag is missing, run ollama pull qwen3.5:9b first.
kizuna pi --config-file "$PWD/examples/pi/ollama/runtime.json"
```

The runtime file selects the native Ollama API at `http://127.0.0.1:11434`. Kizuna loads the model at the configured context on the first request. [Ollama residency controls](https://docs.ollama.com/faq#how-do-i-keep-a-model-loaded-in-memory-or-make-it-unload-immediately)
