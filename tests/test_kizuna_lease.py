import tempfile
import unittest
from pathlib import Path

from kizuna_router.runtime.controller import Controller, Failure, Model
from test_agentctl import LocalRuntime, LIGHT, DEV


class InferenceLeaseTests(unittest.TestCase):
    def test_heavy_lease_blocks_switch_until_inference_completes(self):
        from kizuna_router.runtime import lease as kizuna_lease
        with tempfile.TemporaryDirectory() as directory:
            runtime = LocalRuntime()
            models = {'light': Model(LIGHT, 65536, 'light'),
                      'heavy': Model(DEV, 32768, 'heavy')}
            for model in models.values():
                runtime.loaded[model.tag] = (model.tag, model.context)
            app = Controller(runtime, Path(directory), models, {}, wait=0)
            with kizuna_lease.inference_lease(app, models['heavy']):
                with self.assertRaisesRegex(Failure, 'busy'):
                    app.switch('light')
            self.assertEqual(app.switch('light')['profile'], 'light')

    def test_other_lane_pending_marker_blocks_inference(self):
        from kizuna_router.runtime import lease as kizuna_lease
        with tempfile.TemporaryDirectory() as directory:
            runtime = LocalRuntime()
            models = {'light': Model(LIGHT, 65536, 'light'), 'heavy': Model(DEV, 32768, 'heavy')}
            for model in models.values():
                runtime.loaded[model.tag] = (model.tag, model.context)
            app = Controller(runtime, Path(directory), models, {}, wait=0)
            app.ensure_state()
            app.marker('light').write_text('{}')
            with self.assertRaises(Failure):
                with kizuna_lease.inference_lease(app, models['heavy']):
                    self.fail('ambiguous other lane must block inference')

    def test_changed_installed_digest_leaves_uncertain_marker(self):
        from kizuna_router.runtime import lease as kizuna_lease
        with tempfile.TemporaryDirectory() as directory:
            runtime = LocalRuntime()
            models = {'light': Model(LIGHT, 65536, 'light'),
                      'heavy': Model(DEV, 32768, 'heavy')}
            for model in models.values():
                runtime.loaded[model.tag] = (model.tag, model.context)
            app = Controller(runtime, Path(directory), models, {}, wait=0)
            with self.assertRaisesRegex(Failure, 'installed.*changed'):
                with kizuna_lease.inference_lease(app, models['heavy']):
                    runtime.installed[DEV] = 'new-digest'
            self.assertTrue(app.marker('heavy').exists())
