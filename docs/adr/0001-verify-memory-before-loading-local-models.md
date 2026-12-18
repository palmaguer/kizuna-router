# Verify memory before loading a local model

Before starting a local model load, Kizuna must verify that the model fits within the available RAM and VRAM budget, accounting for other runtimes that share the same memory. If it cannot establish that the load fits, it may unload idle models it manages, keeping the coordinator resident. It must then check the memory budget again before loading the requested model.

If Kizuna still cannot verify that the model fits, it blocks the load and tries the role's fallbacks in the user's configured order. Every local fallback is subject to the same memory check. If no configured fallback can be used, Kizuna asks how to proceed when an interactive client can present a choice, and offers the coordinator's model for the current request. Calls without an interactive client return an error explaining why the requested model and fallbacks could not be used.

This keeps model loads initiated by Kizuna from relying on an unverified memory estimate. The check governs loads initiated by Kizuna. Other processes can still change memory pressure independently.

The [confirmation flow](../CONNECTION_ROUTING_DESIGN.md#show-the-same-choice-in-each-agent) defines the Retry, Use coordinator once, and Cancel actions.
