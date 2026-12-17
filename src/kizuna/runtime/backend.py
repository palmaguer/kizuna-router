"""Protocol shared by the runtime policy and managed inference backends."""

from dataclasses import dataclass
from typing import Callable, Optional, Protocol


class Failure(Exception):
    """A runtime operation failed or could not be verified."""


@dataclass(frozen=True)
class Model:
    tag: str
    context: int
    lane: str


class Backend(Protocol):
    base: str
    identity_kind: str
    supports_think_option: bool

    def tags(self) -> dict[str, str]: ...
    def resident(self) -> dict[str, tuple[str, int]]: ...
    def set_resident(self, model: Model, *, load: bool) -> dict: ...
    def chat(self, model: Model, messages: list[dict], think: Optional[bool]) -> dict: ...
    def complete(self, model: Model, messages: list[dict], tools: list[dict],
                 limit: Optional[int] = None) -> tuple[dict, list[dict], str]: ...
    def stream(self, model: Model, messages: list[dict], tools: list[dict],
               emit: Callable[[dict], None], limit: Optional[int] = None) -> tuple[str, dict]: ...


def check_response(reply, model):
    if reply.get('model') != model.tag:
        raise Failure(f'{model.tag}: unexpected response model {reply.get("model")!r}')
    if reply.get('done') is not True:
        raise Failure(f'{model.tag}: runtime did not return a complete response')
