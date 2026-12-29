"""Uninstall choices for source-free projects, across native platforms."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parent.parent / 'gaston_cli.py'


class CentralUninstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.app = self.root / 'src' / 'Main.java'
        self.app.parent.mkdir()
        self.app.write_text('class Main {}\n', encoding='utf8')
        adapter = self.root / '.gaston'
        adapter.mkdir()
        (adapter / 'project.json').write_text(
            json.dumps({'schema':1,'kind':'gaston-project',
                        'engine':'gaston-agentic-cli','created_with':'1.5.5'}),
            encoding='utf8')
        self.memory = adapter / 'context' / 'DECISIONS.md'
        self.memory.parent.mkdir()
        self.memory.write_text('Product decision retained\n',encoding='utf8')
        self.legacy = self.root / '.agentic/local/PROJECT_CONTEXT.md'
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_text('Old project context\n',encoding='utf8')
        self.env = os.environ.copy()
        self.env.pop('GASTON_ENGINE_MODE', None)
        self.env.pop('GASTON_ROOT', None)
        self.env.pop('GASTON_ENGINE_PROJECT', None)

    def dev(self, choices, *args):
        return subprocess.run([sys.executable, str(CLI), *args],
                              input=choices, text=True, capture_output=True,
                              cwd=self.root, env=self.env, timeout=25)

    def test_keep_is_default_and_retains_every_context_file(self):
        result = self.dev('\nUNINSTALL\n','uninstall')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertFalse((self.root/'.gaston/project.json').exists())
        self.assertEqual(self.memory.read_text(),'Product decision retained\n')
        self.assertEqual(self.legacy.read_text(),'Old project context\n')
        self.assertEqual(self.app.read_text(),'class Main {}\n')
        self.assertEqual(self.dev('','init').returncode,0)
        self.assertEqual(self.memory.read_text(),'Product decision retained\n')

    def test_installed_uninstall_removes_only_owned_performance_skill(self):
        # The installed CLI must work without the flat source engine on PYTHONPATH.
        import gaston_engine
        from gaston_engine.performance_engineering import TARGETS, SKILL
        owned = self.root / TARGETS['claude']
        custom = self.root / TARGETS['codex']
        for path, content in ((owned, SKILL), (custom, 'developer custom skill')):
            path.parent.mkdir(parents=True)
            path.write_bytes(content.encode('utf-8'))
        receipt = self.root / '.gaston/local/performance-tools.json'
        receipt.parent.mkdir(parents=True)
        digest = hashlib.sha256(SKILL.encode('utf-8')).hexdigest()
        receipt.write_text(json.dumps({'owned': {rel: digest for rel in TARGETS.values()}}))
        original = self.env.get('PYTHONPATH')
        self.env['PYTHONPATH'] = str(Path(gaston_engine.__file__).resolve().parent.parent)
        try:
            result = self.dev('keep\nUNINSTALL\n', 'uninstall')
        finally:
            if original is None:
                self.env.pop('PYTHONPATH', None)
            else:
                self.env['PYTHONPATH'] = original
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(owned.exists())
        self.assertEqual(custom.read_text(), 'developer custom skill')

    def test_a_running_installation_of_test_tools_is_not_interrupted(self):
        sys.path.insert(0, str(CLI.parent/'.agentic'))
        self.addCleanup(sys.path.remove, str(CLI.parent/'.agentic'))
        from platform_compat import file_lock
        with file_lock(self.root/'.gaston/local/test-tools.lock'):
            result = self.dev('erase\nERASE GASTON DATA\nUNINSTALL\n', 'uninstall')
        self.assertEqual(result.returncode, 2, result.stdout+result.stderr)
        self.assertIn('still installing test tools', result.stderr)
        self.assertTrue(self.memory.is_file())

    def test_explicit_erase_requires_two_approvals(self):
        result = self.dev('erase\nERASE GASTON DATA\nUNINSTALL\n','uninstall')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertFalse((self.root/'.gaston').exists())
        self.assertTrue(self.legacy.is_file())
        self.assertTrue(self.app.is_file())

    def test_erase_then_explicit_fresh_init_preserves_legacy_and_app(self):
        launcher=self.root/'.agentic/launcher.py'
        launcher.write_text("raise RuntimeError('Legacy engine must never execute')\n")
        flow=self.root/'.maestro/smoke.yaml'
        flow.parent.mkdir()
        flow.write_text('appId: com.example.demo\n')
        result=self.dev('erase\nERASE GASTON DATA\nUNINSTALL\n','uninstall')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertFalse((self.root/'.gaston').exists())
        result=self.dev('','init','--fresh')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertTrue((self.root/'.gaston/project.json').is_file())
        self.assertFalse(self.memory.exists())
        self.assertFalse((self.root/'.gaston/runs').exists())
        self.assertEqual(self.legacy.read_text(),'Old project context\n')
        self.assertEqual(self.app.read_text(),'class Main {}\n')
        self.assertEqual(flow.read_text(),'appId: com.example.demo\n')
        self.assertTrue(launcher.is_file())
        result=self.dev('','init','--fresh')
        self.assertEqual(result.returncode,2,result.stdout+result.stderr)
        self.assertTrue((self.root/'.gaston/project.json').is_file())
        result=self.dev('','--help')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('Commands:',result.stdout)

    def test_fresh_init_refuses_retained_context(self):
        result=self.dev('keep\nUNINSTALL\n','uninstall')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        result=self.dev('','init','--fresh')
        self.assertEqual(result.returncode,2,result.stdout+result.stderr)
        self.assertEqual(self.memory.read_text(),'Product decision retained\n')
        self.assertFalse((self.root/'.gaston/project.json').exists())

    def test_cancel_keep_or_erase_is_nondestructive(self):
        for answer in ('cancel\n','erase\nWRONG\n','keep\nWRONG\n'):
            with self.subTest(answer=answer):
                result=self.dev(answer,'uninstall')
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                self.assertIn('Cancelled',result.stdout)
                self.assertTrue((self.root/'.gaston/project.json').is_file())
                self.assertTrue(self.memory.is_file())

    def test_active_worker_blocks_both_modes(self):
        active=self.root/'.gaston/local/locks'
        active.mkdir(parents=True)
        (active/'reviewer').write_text('active')
        for answer in ('\nUNINSTALL\n','erase\nERASE GASTON DATA\nUNINSTALL\n'):
            with self.subTest(answer=answer):
                result=self.dev(answer,'uninstall')
                self.assertEqual(result.returncode,2)
                self.assertIn('session or worker is active',result.stderr)
                self.assertTrue(self.memory.is_file())

    def engine(self,code,*args):
        """Run engine code the way a provider hook or worker does."""
        env={**self.env,'GASTON_ENGINE_PROJECT':str(self.root),'GASTON_ENGINE_MODE':'central',
             'PYTHONPATH':str(Path(__file__).resolve().parent)}
        return subprocess.Popen([sys.executable,'-c',code,*args],cwd=self.root,env=env,text=True,
                                stdin=subprocess.PIPE,stdout=subprocess.PIPE)

    def test_leftover_worker_lock_does_not_block_and_a_live_worker_does(self):
        worker=self.engine('import sys\nfrom pathlib import Path\nfrom runtime_recovery import feedback_worker_guard\n'
                           'with feedback_worker_guard(Path.cwd()) as ok:\n print(ok,flush=True);sys.stdin.read()')
        self.assertEqual(worker.stdout.readline().strip(),'True')
        refused=self.dev('\nUNINSTALL\n','uninstall')
        worker.communicate('');self.assertEqual(refused.returncode,2)
        self.assertIn('feedback worker is active',refused.stderr)
        self.assertTrue((self.root/'.gaston/project.json').is_file())
        self.assertTrue((self.root/'.gaston/local/native-hooks/feedback-worker.lock').is_file())
        result=self.dev('\nUNINSTALL\n','uninstall')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertFalse((self.root/'.gaston/project.json').exists())

    def test_uninstall_removes_only_gaston_hooks(self):
        (self.root/'.gaston/config.json').write_text(json.dumps({'preferences':{'builder':'codex','reviewer':'claude'}}))
        claude=self.root/'.claude/settings.local.json';codex=self.root/'.codex/hooks.json'
        user={'type':'command','command':'echo mine'}
        lookalike={'type':'command','command':'python3 /opt/tools/native_hooks.py claude'}
        claude.parent.mkdir()
        claude.write_text(json.dumps({'model':'opus','hooks':{'Stop':[{'hooks':[user,lookalike]}]}}))
        installer=self.engine('from pathlib import Path\nimport native_hooks\n'
                              'print(native_hooks.install_native_hooks(Path.cwd(),approve=True))')
        self.assertEqual(installer.communicate()[0].strip(),'True')
        # Installed packages use a gaston_engine folder; the source checkout does not.
        source=str(Path(__file__).resolve().parent);installed=str(self.root.parent/'removed'/'gaston_engine')
        for path in (claude,codex):
            data=json.loads(path.read_text())
            for groups in data['hooks'].values():
                for group in groups:
                    for hook in group['hooks']:
                        for old,new in ((source,installed),(source.replace('\\','/'),installed.replace('\\','/'))):
                            hook['command']=hook['command'].replace(old,new)
                        hook['command']=hook['command'].replace(self.msys(source),self.msys(installed))
            path.write_text(json.dumps(data))
        cancelled=self.dev('\nNO\n','uninstall')
        self.assertIn('EDIT .claude/settings.local.json',cancelled.stdout)
        self.assertIn('gaston_engine',claude.read_text())
        result=self.dev('\nUNINSTALL\n','uninstall')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(claude.read_text()),{'model':'opus','hooks':{'Stop':[{'hooks':[user,lookalike]}]}})
        self.assertFalse(codex.exists())

    @staticmethod
    def msys(path):
        return '/'+path[0].lower()+path[2:].replace('\\','/') if path[1:2]==':' else path

    def test_linked_internal_data_blocks_erase(self):
        outside=self.root/'outside'
        outside.mkdir()
        (outside/'secret').write_text('not Gaston')
        try:
            (self.root/'.gaston/context/external').symlink_to(
                outside, target_is_directory=True)
        except (OSError,NotImplementedError):
            self.skipTest('Symlinks unavailable')
        result=self.dev('erase\nERASE GASTON DATA\nUNINSTALL\n','uninstall')
        self.assertEqual(result.returncode,2)
        self.assertIn('symbolic links',result.stderr)
        self.assertTrue((outside/'secret').exists())
        self.assertTrue((self.root/'.gaston/project.json').exists())

    def _playwright_link(self, name, target):
        folder = self.root / '.gaston/local/playwright-tests/node_modules/.bin'
        folder.mkdir(parents=True, exist_ok=True)
        destination = folder / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text('npm fixture', encoding='utf8')
        link = folder / name
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('Symlinks unavailable')
        return link

    @unittest.skipUnless(shutil.rmtree.avoids_symlink_attacks,
                         'Symlink-safe recursive deletion unavailable')
    def test_erase_accepts_exact_playwright_npm_links_after_confirmation(self):
        core = self._playwright_link('playwright-core', '../playwright-core/cli.js')
        test = self._playwright_link('playwright', '../@playwright/test/cli.js')
        cancelled = self.dev('erase\nWRONG\n', 'uninstall')
        self.assertEqual(cancelled.returncode, 0, cancelled.stdout + cancelled.stderr)
        self.assertTrue(core.is_symlink())
        self.assertTrue(test.is_symlink())
        result = self.dev('erase\nERASE GASTON DATA\nUNINSTALL\n', 'uninstall')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.root / '.gaston').exists())
        self.assertTrue(self.app.is_file())
        self.assertTrue(self.legacy.is_file())

    def test_redirected_playwright_link_still_blocks_erase(self):
        link = self._playwright_link('playwright', '../@playwright/test/cli.js')
        link.unlink()
        link.symlink_to(self.app)
        result = self.dev('erase\nERASE GASTON DATA\nUNINSTALL\n', 'uninstall')
        self.assertEqual(result.returncode, 2)
        self.assertIn('node_modules/.bin/playwright', result.stderr)
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.app.read_text(), 'class Main {}\n')

    def test_unknown_npm_link_still_blocks_erase(self):
        link = self._playwright_link('unrecognized', '../playwright-core/cli.js')
        result = self.dev('erase\nERASE GASTON DATA\nUNINSTALL\n', 'uninstall')
        self.assertEqual(result.returncode, 2)
        self.assertIn('node_modules/.bin/unrecognized', result.stderr)
        self.assertTrue(link.is_symlink())
        self.assertTrue(self.memory.is_file())

    def test_invalid_marker_is_never_deleted(self):
        marker=self.root/'.gaston/project.json'
        marker.write_text('not json')
        result=self.dev('\nUNINSTALL\n','uninstall')
        self.assertEqual(result.returncode,2)
        self.assertTrue(marker.is_file())
        self.assertTrue(self.app.is_file())

    def test_explicit_central_mode_same_uninstall(self):
        self.env['GASTON_ENGINE_MODE']='central'
        result=self.dev('\nUNINSTALL\n','uninstall')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(self.memory.read_text(),'Product decision retained\n')


if __name__ == '__main__':
    unittest.main()
