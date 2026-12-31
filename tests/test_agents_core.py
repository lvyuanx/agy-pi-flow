import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'skills/pi-exec/scripts/pi_exec.py'
spec = importlib.util.spec_from_file_location('pi_exec', SCRIPT)
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)


class AgentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'config.json'
        env = patch.dict(os.environ, AGY_PI_FLOW_CONFIG=str(self.path), PI_CODING_AGENT_DIR=str(self.root),
                         PI_EXEC_DEFAULT_MODEL='', PI_EXEC_DEFAULT_EFFORT='')
        env.start()
        self.addCleanup(env.stop)
        self.catalog = [dict(provider='demo', model=k, full_id='demo/' + k, thinking=k != 'plain')
                        for k in ('first', 'second', 'plain')]
        self.agent = dict(id='tester', name='Tester', description='Testing and verification')
        self.pin = dict(model_mode='pinned', provider='demo', model='second')

    def config(self):
        return json.loads(self.path.read_text())

    def test_builtin_guides_and_isolation(self):
        rows = core.list_agents({})
        self.assertEqual([a['id'] for a in rows], ['planner', 'worker', 'reviewer'])
        for row, token in zip(rows, ('Staff-Level', 'Root-Cause', 'VERDICT: REQUEST_CHANGES')):
            self.assertIn(token, row['developer_instructions'])
        rows[0]['budget'].clear()
        self.assertEqual(core.list_agents({})[0]['budget']['max_turns'], 25)
        self.assertNotIn('developer_instructions', json.dumps(core.list_agents({}, compact=True)))

    def test_fields_and_boundaries(self):
        for field, values in {
            'id': ('', 'A', '-a', 'a.b', 'a'*33, 'all', 'default', 'auto', 'none', 'inherit', 'worker'),
            'name': (' ', 42, 'x'*41), 'description': ('x'*9, 'x'*601),
            'developer_instructions': (None, 'x'*16001), 'model_mode': ('no', 'pinned'),
            'effort': ('bad', False), 'color': ('red',), 'sandbox': ('root',),
            'enabled': (1,), 'auto_select': ('false',), 'order': (True, 1.5), 'no_mcp': (0,),
            'budget': ([], {'timeout': 0}, {'idle_timeout': -1}, {'max_cost': -1}, {'key': 1},
                       {'max_turns': 1.2}, {'max_cost': float('nan')}, {'max_turns': True}),
        }.items():
            for value in values:
                with self.subTest(field=field, value=str(value)[:40]):
                    self.assertFalse(core.create_agent({**self.agent, field: value}, self.catalog)['ok'])
        self.assertFalse(self.path.exists())
        valid = dict(self.agent, id='a'*32, name='x'*40, description='x'*600,
                     developer_instructions='x'*16000, effort='极高', budget=dict(idle_timeout=0, max_turns=0))
        self.assertEqual(core.create_agent(valid)['agent']['effort'], 'xhigh')
        self.assertFalse(core.create_agent(valid)['ok'])

    def test_sparse_and_nested_restoration(self):
        self.assertTrue(core.update_agent('planner', dict(effort='关闭', budget={'timeout': 30}))['ok'])
        patch = self.config()['agents']['builtin_overrides']['planner']
        self.assertEqual(set(patch), {'updated_at', 'effort', 'budget'})
        self.assertEqual(patch['budget'], {'timeout': 30})
        self.assertEqual(core.update_agent('planner', {'effort': '高'})['agent']['customized_fields'], ['budget'])
        core.update_agent('planner', {'budget': {'timeout': 600}})
        self.assertEqual(self.config()['agents']['builtin_overrides'], {})

    def test_tombstone_and_custom_lifetime(self):
        core.toggle_agent('worker', False)
        self.assertTrue(core.delete_agent('worker')['ok'])
        self.assertFalse(core.delete_agent('worker')['ok'])
        self.assertIn('restore', core.create_agent(dict(self.agent, id='worker'))['error'])
        self.assertEqual(self.config()['agents']['builtin_overrides'], {})
        clone = core.duplicate_agent('planner', 'clone', 'Planning')['agent']
        self.assertFalse(clone['builtin'])
        self.assertEqual(clone['sandbox'], 'read-only')
        core.toggle_agent('planner', False)
        core.reset_agent(reset_all=True)
        self.assertEqual(core.get_agent_fast_summary(self.config()), dict(total=3, enabled=3, auto_selectable=3, builtin_deleted_count=1))
        self.assertTrue(core.reset_agent(restore_builtins=True)['ok'])
        self.assertTrue(core.delete_agent('clone')['ok'])
        self.assertEqual(self.config()['agents']['custom'], {})
        self.assertEqual(len(core.list_agents(self.config())), 3)

    def test_pin_requires_unique_match_and_off(self):
        for catalog in ([], self.catalog * 2):
            self.assertFalse(core.create_agent(dict(self.agent, **self.pin), catalog)['ok'])
        plain = dict(self.agent, **dict(self.pin, model='plain'))
        for effort in ('high', 'inherit', 'invalid'):
            self.assertFalse(core.create_agent(dict(plain, effort=effort), self.catalog)['ok'])
        self.assertTrue(core.create_agent(dict(plain, effort='关闭'), self.catalog)['ok'])
        self.assertFalse(core.update_agent('tester', {'effort': 'high'}, self.catalog)['ok'])

    def test_stale_and_disabled(self):
        core.create_agent(dict(self.agent, **self.pin), self.catalog)
        for override in (None, 'first'):
            r = core.resolve_agent_execution('tester', self.config(), self.catalog[:1], override_model=override)
            self.assertTrue(r['stale_config'])
            self.assertFalse(r['ok'])
        core.toggle_agent('tester', False)
        self.assertTrue(core.resolve_agent_execution('tester', self.config(), self.catalog)['agent_disabled'])
        self.assertEqual(len(core.list_agents(self.config(), include_disabled=False)), 3)

    def test_inheritance_and_overrides(self):
        core.create_agent(dict(self.agent, effort='inherit'))
        cfg = dict(self.config(), default=dict(provider='demo', model='second', effort='max'),
                   repos={str(self.root.resolve()): dict(provider='demo', model='first', effort='minimal')})
        resolve = core.resolve_agent_execution
        self.assertEqual(resolve('tester', cfg, self.catalog)['effort'], 'max')
        self.assertEqual(resolve('tester', cfg, self.catalog, self.root)['effort'], 'minimal')
        with patch.dict(os.environ, PI_EXEC_DEFAULT_MODEL='demo/second:high'):
            self.assertEqual(resolve('tester', cfg, self.catalog, self.root)['effort'], 'high')
            result = resolve('reviewer', cfg, self.catalog, override_model='first:低')
            self.assertEqual((result['model'], result['effort']), ('first', 'low'))
            self.assertTrue(result['forbid_mutations'])
            self.assertIn('bash', result['tools'])
        result = resolve('planner', {}, self.catalog[-1:])
        self.assertTrue(result['effort_adjusted'])
        self.assertEqual(result['effort'], 'off')
        self.assertFalse(resolve('worker', {}, self.catalog[-1:], override_effort='high')['ok'])

    def test_corrupted_schema_refuses_crud_without_losing_guides(self):
        guide = '审查指南' * 100
        for malformed in (None, [], 'bad'):
            for field in ('repos', 'agents'):
                raw = dict(version=2, agents={'builtin_overrides': {'worker': {'developer_instructions': guide}}})
                raw[field] = malformed
                self.path.write_text(json.dumps(raw))
                before = self.path.read_bytes()
                self.assertTrue(core.load_plugin_config()['config_corrupted'])
                for operation in (lambda: core.create_agent(self.agent), lambda: core.delete_agent('worker'),
                                  lambda: core.update_agent('worker', {'name': 'New'}),
                                  lambda: core.toggle_agent('worker', False),
                                  lambda: core.duplicate_agent('worker', 'new'), lambda: core.reset_agent('worker')):
                    result = operation()
                    self.assertFalse(result['ok'])
                    self.assertTrue(result['config_corrupted'])
                    self.assertEqual(self.path.read_bytes(), before)
        self.path.write_text('{broken')
        self.assertTrue(core.update_agent('worker', {'name': 'New'})['config_corrupted'])
        self.assertEqual(self.path.read_text(), '{broken')
        self.assertTrue(core.reset_agent(reset_all=True)['ok'])
        self.assertFalse(core.load_plugin_config().get('config_corrupted'))

    def test_expected_revision_conflicts_even_after_builtin_reset(self):
        first = core.update_agent('worker', {'name': 'First'}, expected_updated_at=None)['agent']
        self.assertIsInstance(first['updated_at'], str)
        conflict = core.update_agent('worker', {'name': 'Stale'}, expected_updated_at=None)
        self.assertTrue(conflict['conflict'])
        self.assertEqual(conflict['agent']['name'], 'First')
        latest = core.update_agent('worker', {'color': 'slate'}, expected_updated_at=first['updated_at'])['agent']
        self.assertEqual(latest['name'], 'First')
        core.reset_agent('worker')
        for stale in (None, latest['updated_at']):
            self.assertTrue(core.update_agent('worker', {'name': 'Stale'}, expected_updated_at=stale)['conflict'])
        self.assertEqual(next(a for a in core.list_agents(self.config()) if a['id'] == 'worker')['customized_fields'], [])

    def test_native_guard_and_atomic_failure(self):
        for name in ('models.json', 'settings.json', 'auth.json'):
            with patch.dict(os.environ, AGY_PI_FLOW_CONFIG=str(self.root / name)):
                self.assertFalse(core.create_agent(self.agent)['ok'])
                self.assertFalse((self.root / name).exists())
        with patch.object(core, 'fcntl', None):
            self.assertTrue(core.create_agent(self.agent)['ok'])
        before = self.path.read_bytes()
        with patch.object(os, 'replace', side_effect=OSError('disk error')):
            self.assertFalse(core.delete_agent('worker')['ok'])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(list(self.root.glob('tmp*')))
