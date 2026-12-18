# Pi through the Kizuna gateway

[Install Kizuna](../../README.md#install) and make sure `pi` is on your PATH. With your configured backend running, launch Pi from the project directory:

```sh
kizuna pi
```

Kizuna opens a gateway on a free loopback port, generates Pi's configuration from your model IDs and contexts, and selects the coordinator. Use `/model` in Pi to select another configured model. Start the command once other clients of the backend are idle, since Kizuna can unload a configured heavy model to make room for its replacement. Exiting Pi closes the gateway and removes the temporary Pi directory. The session is ephemeral. [Pi model selection](https://docs.pi.dev/latest/cli#models)

To keep the generated settings for use with a separately managed gateway, use `kizuna install pi`. [Persistent Pi setup](../../docs/KIZUNA_CLI.md#pi)

To try an example instead of your saved runtime configuration, use one of the sample files from the Kizuna checkout. Both use an 8,192-token context.

```sh
kizuna pi --config-file "$PWD/examples/pi/lmstudio/runtime.json"
kizuna pi --config-file "$PWD/examples/pi/ollama/runtime.json"
```

See the [LM Studio](lmstudio/README.md) or [Ollama](ollama/README.md) example for the installed model and server requirements. Each sample assigns one model to all five roles. Use `kizuna connect --interactive` to assign a light coordinator and select additional models. Use `kizuna gateway` when you want to run the gateway separately from Pi.

To test a tool call, open Pi from the checkout and ask it to read the first line of `README.md` and return the line verbatim.

## Number the lines returned by `read`

This checkout includes [`read-line-numbers.ts`](../../.pi/extensions/read-line-numbers.ts) in `.pi/extensions/`. Start Pi from the checkout with `./kizuna pi`, or copy that extension into another project's `.pi/extensions/` directory.

If Pi asks, trust the project to load its extensions. Pi loads project extensions even when Kizuna creates a temporary agent directory. The extension numbers the text returned by `read` using the requested `offset` and preserves pagination notices. It handles the existing tool result, so the files on disk and the model's prompt template stay intact. [Pi extension discovery](https://docs.pi.dev/latest/extensions)
