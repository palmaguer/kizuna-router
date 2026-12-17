# Pi with Kizuna and Ollama

Run these commands from the Kizuna repository root. The example uses Pi 1.10.0, local Ollama on port 11434, and the Kizuna gateway on loopback port 11438. Pi loads the example provider from a separate agent directory. [Pi model configuration](https://docs.pi.dev/latest/models-configuration)

With Ollama running, check residency and load Qwen at the context expected by the gateway. Run the preload while other Ollama clients are idle.

```sh
ollama list
ollama ps
# If the tag is missing, run ollama pull qwen3.5:9b first.
curl --fail --silent --show-error http://127.0.0.1:11434/api/generate \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen3.5:9b","options":{"num_ctx":8192},"keep_alive":"10m"}'
ollama ps
python3 -m kizuna_router.gateway.server --config-file examples/pi/runtime.json --port 11438
```

In a second terminal, from the repository root, try a read-only task.

```sh
pi_agent_dir="$(mktemp -d)"
cp examples/pi/models.json "$pi_agent_dir/models.json"
pi --agent-dir "$pi_agent_dir" --offline --no-approve --no-extensions \
  --no-mcp --no-skills --no-context-files --no-session \
  --model kizuna/qwen3.5:9b --thinking off --tools read \
  -p 'Use read to read the first line of README.md. Return that line verbatim.'
```

Omit `-p` and its prompt to open Pi interactively with the same settings. For editing tasks, use `--tools read,edit,write`. If the gateway reports a residency error after the model expires, repeat the preload and check for context `8192` in `ollama ps`.

This setup runs one Pi session and maps all five Kizuna runtime roles to one model. To try another local model, use its exact Ollama tag in both JSON files and in the commands. Keep Pi's `contextWindow`, Kizuna's `context`, and Ollama's `num_ctx` aligned. Choose a model with tool calling support for the read test.
