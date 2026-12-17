# Pi with LM Studio

Use this setup to test local models in Pi while working in the Kizuna checkout. Pi sends chat and tool requests directly to LM Studio. Kizuna's gateway, role routing, and model residency management currently require Ollama.

From the checkout, start the LM Studio server on port 1234 if it is stopped. With `google/gemma-4-12b` already downloaded in LM Studio, load it with an 8,192-token context and one parallel prediction. The example assumes the server is bound to loopback and has API authentication disabled. [LM Studio API](https://lmstudio.ai/docs/developer/openai-compat) · [Model loading](https://lmstudio.ai/docs/cli/local-models/load)

```sh
lms server status
# If stopped:
# lms server start --bind 127.0.0.1 --port 1234
lms load google/gemma-4-12b --context-length 8192 --parallel 1 --ttl 300
lms ps
curl --fail --silent --show-error http://127.0.0.1:1234/v1/models
```

Give Pi a separate agent directory and run a read-only test.

```sh
pi_agent_dir="$(mktemp -d)"
cp examples/pi/lmstudio/models.json "$pi_agent_dir/models.json"
pi --agent-dir "$pi_agent_dir" --offline --no-approve --no-extensions \
  --no-mcp --no-skills --no-context-files --no-session \
  --model lmstudio/google/gemma-4-12b --thinking off --tools read \
  -p 'Use the read tool to read the first line of README.md (offset 1, limit 1). Return only that line verbatim.'
```

Omit `-p` and its prompt for an interactive session. To try a different tool-capable model, use its exact ID from `/v1/models` in `models.json` and after `lmstudio/` in the Pi command. Set Pi's `contextWindow` to the context the server allocated. If your server requires a token, set the provider's `apiKey` to an environment-variable reference such as `$LM_STUDIO_API_KEY`. [Pi model configuration](https://docs.pi.dev/latest/models-configuration)
