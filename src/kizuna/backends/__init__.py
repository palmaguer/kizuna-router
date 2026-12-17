"""Managed inference backends supported by Kizuna configuration.

The controller consumes installed identities via tags() and resident identities
and contexts via resident(). It owns the switching sequence and calls
set_resident() for a single model at a time. A backend's chat() serves kizuna run and dispatch.
For the gateway, complete() returns the reply, OpenAI tool calls, and finish
reason, while stream() emits OpenAI deltas and returns the final usage and
finish reason for the same residency checks.
"""

from kizuna.backends.lmstudio import LMStudio
from kizuna.backends.ollama import Ollama

BACKENDS = {'ollama': Ollama, 'lmstudio': LMStudio}


def runtime_for(config, endpoint):
    provider = next(iter(config['providers'].values()))['type']
    return BACKENDS[provider](endpoint)
