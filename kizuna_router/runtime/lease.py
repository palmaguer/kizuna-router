"""Cooperative inference lease; not an OpenCode integration or sandbox.

Callers must use the same Controller state directory as model-switch and must
hold the context for the complete request, including streaming and validation.
Direct runtime clients can bypass these locks.
"""
from contextlib import contextmanager, ExitStack

from kizuna_router.runtime.controller import Failure


class LaneBusy(Failure):
    """A nonblocking lane lock could not be acquired."""


class ModelsUnavailable(Failure):
    def __init__(self, requested, fallback):
        self.requested = requested
        self.fallback = fallback
        super().__init__('requested model and fallback are unavailable')


@contextmanager
def inference_lease(controller, model, allow_unload=False, *, fallback=None):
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
        if fallback is not None:
            inventory = controller.api.tags()
            if model.tag not in inventory:
                if fallback not in inventory:
                    raise ModelsUnavailable(model.tag, fallback)
                model = controller.by_tag[fallback]
        if allow_unload:
            profile = next(name for name, item in controller.models.items() if item == model)
            controller.switch_locked(profile, True, allow_missing_light=fallback is not None)
        installed = controller.api.tags()
        if model.tag not in installed:
            raise Failure(f'{model.tag} is not installed')
        resident = controller.checked_resident(installed)
        controller.require_model(model, resident)
        required = {model.tag: model}
        if fallback is None or controller.light.tag in installed:
            required[controller.light.tag] = controller.light
            controller.require_model(controller.light, resident)
        with controller.pending(model.lane, 'inference', model.tag):
            yield model
            current = controller.api.tags()
            if any(current.get(tag) != installed.get(tag) for tag in required):
                raise Failure('installed model identity changed during inference')
            resident = controller.checked_resident(current)
            for selected in required.values():
                controller.require_model(selected, resident)
