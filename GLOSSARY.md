# Kizuna routing

Kizuna routes a role's inference requests to models available through registered connections.

## Language

**Connection**:
A named route to an inference provider. A connection can be local or cloud.

**Local connection**:
A **Connection** to a runtime on the user's machine whose model residency Kizuna manages. Its models draw from the machine's memory budget.

**Cloud connection**:
A **Connection** to a remote inference endpoint using a supported request protocol. The provider manages model residency.

## Work coordination

**Coordinator**:
The primary agent that owns the conversation with the user, delegates work to specialists, and consolidates their results.

**Work package**:
A unit of work delegated by the **Coordinator** to one specialist, with a defined scope and expected outcome.

**Implementation plan**:
The durable record of an implementation request's tasks, their progress, and the information needed to resume unfinished work.
