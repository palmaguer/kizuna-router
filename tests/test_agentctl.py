import tempfile
import threading
import unittest
from pathlib import Path

from agentctl import Controller, Failure, Model, run_check

LIGHT = 'qwen3.5:9b-64k'
ARCH = 'qwen4:35b-a3b-262k'
DEV = 'qwen3.6:35b-a3b'


class LocalRuntime:
    def __init__(self):
        self.loaded = {}
        self.calls = []
        self.chat_as = None
        self.stuck = False
        self.drop_light = False
        self.fail_chat = False
        self.on_chat = lambda: None
        self.on_change = lambda: None
        self.installed = {tag: tag for tag in (LIGHT, ARCH, DEV)}

    def tags(self):
        return self.installed.copy()

    def resident(self):
        return self.loaded.copy()

    def change(self, model, keep_alive):
        self.on_change()
        self.calls.append(('load' if keep_alive else 'stop', model.tag))
        if keep_alive:
            self.loaded[model.tag] = (self.installed[model.tag], model.context)
            if self.drop_light and model.tag != LIGHT:
                self.loaded.pop(LIGHT, None)
        elif not self.stuck:
            self.loaded.pop(model.tag, None)
        return {'model': model.tag, 'done': True}

    def chat(self, model, messages, think):
        self.calls.append(('chat', model.tag))
        self.on_chat()
        if self.fail_chat:
            raise Failure('connection lost')
        return {'model': self.chat_as or model.tag, 'done': True,
                'message': {'content': 'report'}}


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.rt = LocalRuntime()
        self.models = {
            'light': Model(LIGHT, 65536, 'light'),
            'architecture': Model(ARCH, 262144, 'heavy'),
            'development': Model(DEV, 32768, 'heavy'),
        }
        self.roles = {'coordinator': 'light', 'qa': 'light',
                      'architect': 'architecture', 'developer': 'development'}
        self.app = Controller(self.rt, self.state, self.models, self.roles, wait=0)

    def resident(self, *names):
        for name in names:
            m = self.models[name]
            self.rt.loaded[m.tag] = (m.tag, m.context)

    def test_existing_heavy_wrong_context_is_reloaded_heavy_first(self):
        self.resident('light', 'architecture')
        self.rt.loaded[ARCH] = (ARCH, 32768)
        def during_change():
            for lane in ('heavy', 'light'):
                with self.assertRaisesRegex(Failure, 'busy'):
                    with self.app.lease((lane,)):
                        pass
        self.rt.on_change = during_change
        result = self.app.switch('architecture', allow_unload=True)
        self.assertEqual(self.rt.calls, [('stop', LIGHT), ('stop', ARCH),
                                         ('load', ARCH), ('load', LIGHT)])
        self.assertEqual(self.rt.loaded[ARCH][1], 262144)
        self.assertEqual(len(result['actions']), 4)

    def test_light_context_mismatch_reload_precedes_no_heavy_eviction(self):
        self.resident('light', 'architecture')
        self.rt.loaded[LIGHT] = (LIGHT, 32768)
        result = self.app.switch('light', allow_unload=True)
        self.assertEqual(self.rt.calls, [('stop', LIGHT), ('load', LIGHT)])
        self.assertEqual(self.rt.loaded[LIGHT][1], 65536)
        self.assertEqual(set(result['resident']), {LIGHT, ARCH})

    def test_mismatched_light_with_cold_heavy_loads_heavy_first(self):
        self.resident('light')
        self.rt.loaded[LIGHT] = (LIGHT, 32768)
        self.app.switch('architecture', allow_unload=True)
        self.assertEqual(self.rt.calls, [('stop', LIGHT), ('load', ARCH), ('load', LIGHT)])

    def test_context_mismatch_denied_without_changes(self):
        for name in ('light', 'architecture'):
            with self.subTest(name=name):
                self.rt.loaded.clear()
                self.resident('light', 'architecture')
                tag = self.models[name].tag
                self.rt.loaded[tag] = (tag, 1234)
                with self.assertRaisesRegex(Failure, 'allow-unload'):
                    self.app.switch('architecture')
                self.assertEqual(self.rt.calls, [])

    def test_mismatch_stop_failure_leaves_marker_and_no_further_changes(self):
        self.resident('light', 'architecture')
        self.rt.loaded[ARCH] = (ARCH, 32768)
        self.rt.stuck = True
        with self.assertRaisesRegex(Failure, 'did not unload'):
            self.app.switch('architecture', allow_unload=True)
        self.assertEqual(self.rt.calls, [('stop', LIGHT)])
        self.assertEqual(self.app.status()['uncertain'], ['light'])

    def test_mismatch_failure_at_each_transition_retains_correct_marker(self):
        sequence = [('stop', LIGHT), ('stop', ARCH), ('load', ARCH), ('load', LIGHT)]
        for index, (action, tag) in enumerate(sequence):
            with self.subTest(action=action, tag=tag):
                with tempfile.TemporaryDirectory() as directory:
                    runtime = LocalRuntime()
                    runtime.loaded = {LIGHT: (LIGHT, 65536), ARCH: (ARCH, 32768)}
                    controller = Controller(runtime, Path(directory), self.models, self.roles, wait=0)
                    original = runtime.change
                    def change(model, keep_alive):
                        if len(runtime.calls) == index:
                            runtime.calls.append(('load' if keep_alive else 'stop', model.tag))
                            raise Failure('simulated lost response')
                        return original(model, keep_alive)
                    runtime.change = change
                    with self.assertRaisesRegex(Failure, 'lost response'):
                        controller.switch('architecture', allow_unload=True)
                    self.assertEqual(runtime.calls, sequence[:index + 1])
                    self.assertEqual(controller.status()['uncertain'],
                                     ['light' if tag == LIGHT else 'heavy'])
                    with self.assertRaisesRegex(Failure, 'recover'):
                        controller.switch('architecture', allow_unload=True)

    def test_heavy_first_requires_permission_before_any_unload(self):
        for names in [('light',), ('architecture',), ('light', 'architecture')]:
            with self.subTest(names=names):
                self.rt.loaded.clear()
                self.resident(*names)
                with self.app.lease(('heavy', 'light')):
                    with self.assertRaisesRegex(Failure, 'allow-unload'):
                        self.app.switch_locked('development', False, heavy_first=True)
                self.assertEqual(self.rt.calls, [])

    def test_heavy_first_existing_target_is_noop_without_permission(self):
        self.resident('light', 'development')
        with self.app.lease(('heavy', 'light')):
            result = self.app.switch_locked('development', False, heavy_first=True)
        self.assertEqual(result['actions'], [])
        self.assertEqual(self.rt.calls, [])

    def test_heavy_first_light_stop_timeout_blocks_all_loads_and_marks_light(self):
        self.resident('light', 'architecture')
        self.rt.stuck = True
        with self.app.lease(('heavy', 'light')):
            with self.assertRaisesRegex(Failure, 'did not unload'):
                self.app.switch_locked('development', True, heavy_first=True)
        self.assertEqual(self.rt.calls, [('stop', LIGHT)])
        self.assertEqual(self.app.status()['uncertain'], ['light'])
        with self.assertRaisesRegex(Failure, 'recover'):
            self.app.switch('development', True)
        self.assertEqual(self.rt.calls, [('stop', LIGHT)])

    def test_heavy_first_light_only_reorders_and_verifies_both_locks(self):
        self.resident('light')
        def during_change():
            for lane in ('heavy', 'light'):
                with self.assertRaisesRegex(Failure, 'busy'):
                    with self.app.lease((lane,)):
                        pass
        self.rt.on_change = during_change
        with self.app.lease(('heavy', 'light')):
            result = self.app.switch_locked('development', True, heavy_first=True)
        self.assertEqual(self.rt.calls, [('stop', LIGHT), ('load', DEV), ('load', LIGHT)])
        self.assertEqual(set(result['resident']), {LIGHT, DEV})

    def test_swap_stops_before_loading_and_keeps_light(self):
        self.resident('light', 'architecture')
        result = self.app.switch('development', allow_unload=True)
        self.assertEqual(self.rt.calls, [('stop', ARCH), ('load', DEV)])
        self.assertEqual(result['previous_heavy'], ARCH)
        self.assertEqual(set(self.rt.loaded), {LIGHT, DEV})

    def test_replacement_requires_explicit_permission(self):
        self.resident('architecture')
        with self.assertRaisesRegex(Failure, 'allow-unload'):
            self.app.switch('development')
        self.assertEqual(self.rt.calls, [])

    def test_uninstalled_target_does_not_stop_current_model(self):
        self.resident('light', 'architecture')
        self.rt.installed.pop(DEV)
        with self.assertRaisesRegex(Failure, 'not installed'):
            self.app.switch('development', allow_unload=True)
        self.assertEqual(self.rt.calls, [])

    def test_timeout_on_stop_never_loads_next_heavy(self):
        self.resident('light', 'architecture')
        self.rt.stuck = True
        with self.assertRaisesRegex(Failure, 'did not unload'):
            self.app.switch('development', allow_unload=True)
        self.assertEqual(self.rt.calls, [('stop', ARCH)])
        self.assertEqual(self.app.status()['uncertain'], ['heavy'])

    def test_unknown_resident_prevents_any_mutation(self):
        self.rt.loaded['other:tag'] = ('other', 32768)
        with self.assertRaisesRegex(Failure, 'unmanaged'):
            self.app.switch('architecture', allow_unload=True)
        self.assertEqual(self.rt.calls, [])

    def test_ensures_pair_then_same_profile_is_noop(self):
        self.app.switch('architecture')
        self.assertEqual(self.rt.calls, [('load', LIGHT), ('load', ARCH)])
        self.rt.calls.clear()
        self.app.switch('architecture')
        self.assertEqual(self.rt.calls, [])

    def test_coordinator_switch_leaves_heavy_alone(self):
        self.resident('architecture')
        self.app.switch('light')
        self.assertEqual(self.rt.calls, [('load', LIGHT)])
        self.assertIn(ARCH, self.rt.loaded)

    def test_pair_load_fails_if_ollama_evicts_the_light_model(self):
        self.rt.drop_light = True
        with self.assertRaisesRegex(Failure, 'not resident'):
            self.app.switch('architecture')
        self.assertEqual(self.app.status()['uncertain'], ['heavy'])

    def test_pinned_loaded_context_must_match(self):
        self.rt.loaded[LIGHT] = (LIGHT, 32768)
        with self.assertRaisesRegex(Failure, 'context'):
            self.app.run('coordinator', 'System', 'task')
        self.assertEqual(self.rt.calls, [])

    def test_run_routes_exact_tag_and_reports_runtime_identity(self):
        self.resident('light', 'architecture')
        result = self.app.run('architect', 'System', 'Task')
        self.assertEqual(self.rt.calls, [('chat', ARCH)])
        self.assertEqual(result['requested_model'], ARCH)
        self.assertEqual(result['response_model'], ARCH)
        self.assertEqual(result['digest'], ARCH)

    def test_prepared_run_keeps_swap_and_chat_under_same_lease(self):
        self.resident('light', 'architecture')

        def on_chat():
            with self.assertRaisesRegex(Failure, 'busy'):
                self.app.switch('architecture', allow_unload=True)

        self.rt.on_chat = on_chat
        result = self.app.run('developer', 'System', 'Task', prepare=True, allow_unload=True)
        self.assertEqual(self.rt.calls, [('stop', ARCH), ('load', DEV), ('chat', DEV)])
        self.assertEqual(result['transition']['model'], DEV)
        self.assertEqual(result['requested_model'], DEV)

    def test_run_does_not_autoload_cold_profile(self):
        self.resident('light')
        with self.assertRaisesRegex(Failure, 'not resident'):
            self.app.run('architect', 'System', 'Task')
        self.assertEqual(self.rt.calls, [])

    def test_returned_model_mismatch_is_not_a_success(self):
        self.resident('light', 'architecture')
        self.rt.chat_as = DEV
        with self.assertRaisesRegex(Failure, 'response model'):
            self.app.run('architect', 'System', 'Task')
        self.assertEqual(self.app.status()['uncertain'], ['heavy'])

    def test_incomplete_rpc_blocks_switch_until_explicit_recovery(self):
        self.resident('light', 'architecture')
        self.rt.fail_chat = True
        with self.assertRaisesRegex(Failure, 'connection lost'):
            self.app.run('architect', 'System', 'Task')
        with self.assertRaisesRegex(Failure, 'recover'):
            self.app.switch('development', allow_unload=True)
        self.assertEqual(self.rt.calls, [('chat', ARCH)])
        self.app.recover()
        self.assertEqual(self.app.status()['uncertain'], [])

    def test_new_heavy_cannot_steal_active_managed_lease(self):
        self.resident('light', 'architecture')
        attempted = []

        def while_chatting():
            with self.assertRaisesRegex(Failure, 'busy'):
                self.app.switch('development', allow_unload=True)
            attempted.append(True)

        self.rt.on_chat = while_chatting
        self.app.run('architect', 'System', 'Task')
        self.assertEqual(attempted, [True])
        self.assertEqual(self.rt.calls, [('chat', ARCH)])

    def test_light_and_heavy_chats_can_overlap(self):
        self.resident('light', 'architecture')
        started, release = threading.Event(), threading.Event()
        errors = []

        def on_chat():
            if threading.current_thread().name == 'architect':
                started.set()
                if not release.wait(2):
                    raise Failure('light request did not overlap')

        def architect():
            try:
                self.app.run('architect', 'S', 'T')
            except Exception as exc:
                errors.append(exc)

        self.rt.on_chat = on_chat
        thread = threading.Thread(target=architect, name='architect')
        thread.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(self.app.run('coordinator', 'S', 'T')['response_model'], LIGHT)
        finally:
            release.set()
            thread.join(3)
        self.assertEqual(errors, [])

    def test_switch_holds_both_lanes_during_loading(self):
        self.resident('light', 'architecture')

        def while_changing():
            with self.assertRaisesRegex(Failure, 'busy'):
                self.app.run('coordinator', 'System', 'Task')

        self.rt.on_change = while_changing
        self.app.switch('development', allow_unload=True)
        self.assertEqual(self.rt.calls, [('stop', ARCH), ('load', DEV)])


class RoutingTests(unittest.TestCase):
    def report(self, action):
        import json
        return {'role': 'coordinator', 'requested_model': LIGHT,
                'response_model': LIGHT, 'finish_reason': 'stop', 'content': json.dumps({
                    'phase': 'smoke', 'next_action': action, 'task': 'Review the design.',
                    'acceptance_criteria': ['Missing keys return None.'], 'reason': 'Requested.',
                })}

    def test_a_different_suggested_action_cannot_override_approval(self):
        from agentctl import approved_handoff
        with self.assertRaisesRegex(Failure, 'approval does not match'):
            approved_handoff(self.report('development-fast'), 'architecture', LIGHT)

    def test_approved_action_returns_fixed_role_and_structured_task(self):
        from agentctl import approved_handoff
        role, task = approved_handoff(self.report('architecture'), 'architecture', LIGHT)
        self.assertEqual(role, 'architect')
        self.assertIn('Missing keys return None.', task)

    def test_qa_routes_are_not_model_dispatchable(self):
        from agentctl import approved_handoff
        with self.assertRaisesRegex(Failure, 'not dispatchable'):
            approved_handoff(self.report('run-qa'), 'run-qa', LIGHT)

    def test_report_without_required_fields_is_rejected(self):
        from agentctl import approved_handoff
        report = self.report('architecture')
        report['content'] = '{"next_action": "architecture"}'
        with self.assertRaisesRegex(Failure, 'invalid coordinator handoff'):
            approved_handoff(report, 'architecture', LIGHT)


class QATests(unittest.TestCase):
    def test_exit_status_is_from_real_process(self):
        import sys
        report = run_check(Path.cwd(), 'smoke', {'smoke': {
            'argv': [sys.executable, '-c', 'print("evidence"); raise SystemExit(4)'],
            'timeout': 10,
        }})
        self.assertEqual(report['exit_code'], 4)
        self.assertFalse(report['ok'])
        self.assertIn('evidence', report['stdout'])

    def test_unknown_checks_do_not_use_arbitrary_commands(self):
        with self.assertRaisesRegex(Failure, 'not in the trusted manifest'):
            run_check(Path.cwd(), 'unknown', {})

    def test_timeout_is_not_a_passing_check(self):
        import sys
        report = run_check(Path.cwd(), 'smoke', {'smoke': {
            'argv': [sys.executable, '-c', 'import time; time.sleep(10)'],
            'timeout': 0.1,
        }})
        self.assertTrue(report['timed_out'])
        self.assertEqual(report['exit_code'], 124)
        self.assertFalse(report['ok'])
