"""Cooperative inference lease; not an OpenCode integration or sandbox.

Callers must use the same Controller state directory as model-switch and must
hold the context for the complete request, including streaming and validation.
Direct runtime clients can bypass these locks.
"""
from contextlib import contextmanager, ExitStack

from agentctl import Failure


class LaneBusy(Failure):
    """A nonblocking lane lock could not be acquired."""


@contextmanager
def inference_lease(controller, model, allow_unload=False):
    if controller.by_tag.get(model.tag) != model:
        raise Failure('model is not managed by this controller')
    with ExitStack() as stack:
        try:
            stack.enter_context(controller.lease(('light', 'heavy')))
        except Failure as exc:
            if isinstance(exc.__cause__, BlockingIOError):
                raise LaneBusy('lane busy') from exc
            raise
        controller.require_clear(('light', 'heavy'))
        if allow_unload:
            profile = next(name for name, item in controller.models.items() if item == model)
            controller.switch_locked(profile, True, heavy_first=True)
        installed = controller.api.tags()
        if model.tag not in installed:
            raise Failure(f'{model.tag} is not installed')
        resident = controller.checked_resident(installed)
        controller.require_model(model, resident)
        controller.require_model(controller.light, resident)
        with controller.pending(model.lane, 'inference', model.tag):
            yield
            current = controller.api.tags()
            if any(current.get(tag) != installed.get(tag) for tag in (model.tag, controller.light.tag)):
                raise Failure('installed model identity changed during inference')
            resident = controller.checked_resident(current)
            controller.require_model(model, resident)
            controller.require_model(controller.light, resident)
