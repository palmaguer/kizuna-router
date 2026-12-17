# LM Studio backend for Pi

Use LM Studio 0.4.0 or newer with the Developer server bound to loopback. Download `google/gemma-4-12b` in LM Studio before trying this example. Kizuna discovers installed LLMs and manages model residency through LM Studio's native REST API. It sends conversations through the same server's OpenAI-compatible endpoint. [LM Studio REST API](https://lmstudio.ai/docs/developer/rest)

From the repository root, inspect the inventory and launch Pi.

```sh
# Start the LM Studio server in the Developer tab if needed.
kizuna models --provider lmstudio --endpoint http://127.0.0.1:1234
agentctl status --config-file examples/pi/lmstudio/runtime.json
kizuna pi --config-file "$PWD/examples/pi/lmstudio/runtime.json"
```

If LM Studio requires an API token, set `LM_API_TOKEN` in the environment of Kizuna before running these commands. Kizuna supplies the local gateway URL to Pi automatically. [LM Studio token authentication](https://lmstudio.ai/docs/developer/core/authentication)

The launcher enables the gateway to load the configured model on demand. When switching between managed heavy models, it verifies the old instance left memory before loading the replacement and checks that the coordinator stays resident. In LM Studio, leave room for both the coordinator and the selected heavy model and disable automatic eviction settings that would displace the coordinator. A matching model preloaded at the configured context can also be used without automatic switching. [LM Studio server settings](https://lmstudio.ai/docs/developer/core/server/settings)

The example tests text and function tools. Kizuna sends a complete LM Studio chat request and exposes the validated reply to Pi as SSE. LM Studio reports loaded-instance IDs and context. Kizuna reports an inventory fingerprint because LM Studio's REST API does not publish a digest of the weights. The managed CLI accepts `--no-think` for Ollama; configure LM Studio thinking in the model or server settings. [LM Studio model inventory](https://lmstudio.ai/docs/developer/rest/list)
