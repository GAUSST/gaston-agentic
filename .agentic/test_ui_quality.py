"""Managed skill lifecycle and provider-neutral UI quality regression checks."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

import ui_quality


class UIQualityTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/'.gaston').mkdir()
        (self.root/'.gaston/project.json').write_text(json.dumps({'schema':1,'kind':'gaston-project','engine':'gaston-agentic-cli','created_with':'2.4.2'}))
        self.config={'preferences':{'provider_mode':'both','builder':'codex','reviewer':'claude'},
                     'models':{'codex_builder':'custom'},'reasoning':{'codex_builder':'medium'}}
        (self.root/'.gaston/config.json').write_text(json.dumps(self.config))
        self.output=lambda *args: None

    def sync(self, **kwargs):
        return ui_quality.sync(self.root,web=['.'],output=self.output,**kwargs)

    def test_two_native_skills_idempotence_no_model_mutation(self):
        first=self.sync()
        self.assertEqual(first['skills'],{'claude':'ready','codex':'ready'})
        paths=[self.root/p for p in ui_quality.TARGETS.values()]
        times=[p.stat().st_mtime_ns for p in paths]
        with patch('ui_quality.subprocess.run') as command:
            self.assertEqual(self.sync(),first)
            command.assert_not_called()
        self.assertEqual(times,[p.stat().st_mtime_ns for p in paths])
        self.assertEqual(json.loads((self.root/'.gaston/config.json').read_text()),self.config)

    def test_adopts_no_custom_content_and_updates_owned_only(self):
        path=self.root/ui_quality.TARGETS['claude']
        path.parent.mkdir(parents=True)
        path.write_text('developer custom skill')
        report=self.sync()
        self.assertEqual(report['skills']['claude'],'custom_preserved')
        codex=self.root/ui_quality.TARGETS['codex']
        with patch.object(ui_quality,'SKILL',ui_quality.SKILL+'\nnew release'):
            self.sync()
            self.assertTrue(codex.read_text().endswith('new release'))
        self.assertEqual(path.read_text(),'developer custom skill')
        codex.write_text('user edited installed skill')
        self.assertEqual(self.sync()['skills']['codex'],'custom_preserved')
        self.assertEqual(codex.read_text(),'user edited installed skill')

    def test_every_project_gets_the_workflow_and_only_web_the_browser_check(self):
        for name,files in {'empty':{},'react native':{'mobile/package.json':'{"dependencies":{"react-native":"1"}}'},'backend':{'pom.xml':'<project/>'}}.items():
            with self.subTest(name):
                for path,text in files.items():
                    (self.root/path).parent.mkdir(parents=True,exist_ok=True)
                    (self.root/path).write_text(text)
                report=ui_quality.sync(self.root,output=self.output)
                self.assertEqual(report['skills'],{'claude':'ready','codex':'ready'})
                self.assertEqual(report['accessibility'],'not_applicable')
                for path in ui_quality.TARGETS.values():
                    self.assertTrue((self.root/path).is_file())
                ui_quality.remove_owned_skills(self.root,output=self.output)
                self.assertFalse((self.root/ui_quality.TARGETS['claude']).exists())
                (self.root/'.gaston/local/ui-tools.json').unlink()

    def test_single_provider(self):
        cfg={'preferences':{'provider_mode':'claude'}}
        result=self.sync(config=cfg)
        self.assertEqual(result['skills'],{'claude':'ready'})
        self.assertFalse((self.root/ui_quality.TARGETS['codex']).exists())

    def test_optional_deps_offline_by_default_and_pinned_on_approval(self):
        with patch('ui_quality.shutil.which',return_value='npm'),patch('ui_quality.subprocess.run') as command:
            self.sync()
            command.assert_not_called()
            command.return_value.returncode=1
            result=self.sync(install_dependencies=True)
            self.assertEqual(result['accessibility'],'install_failed')
            argv=command.call_args.args[0]
            self.assertIn('axe-core@'+ui_quality.AXE_VERSION,argv)
            self.assertIn('--ignore-scripts',argv)
            self.assertEqual(command.call_args.kwargs['cwd'],self.root/'.gaston/local/ui-dependencies')
            self.assertTrue(result['dependency_opt_in'])

    def test_reuses_existing_dependency_without_npm(self):
        axe=self.root/'node_modules/axe-core/axe.min.js'
        axe.parent.mkdir(parents=True)
        axe.write_text('fixture')
        with patch('ui_quality.subprocess.run') as command:
            self.assertEqual(self.sync(install_dependencies=True)['accessibility'],'available')
            command.assert_not_called()

    def test_refuses_linked_provider_path(self):
        with tempfile.TemporaryDirectory() as outside:
            try:
                (self.root/'.claude').symlink_to(outside,target_is_directory=True)
            except OSError:
                self.skipTest('symlinks unavailable')
            self.assertEqual(self.sync()['skills']['claude'],'unavailable')
            self.assertFalse((Path(outside)/'skills').exists())

    def test_update_reconciles_only_new_signed_runtime_capability(self):
        import central_update
        fixture=self.root/'engine/native_hooks.py'
        fixture.parent.mkdir()
        fixture.write_text('')
        with patch('central_update.subprocess.run') as run:
            central_update._refresh_ui_tools(self.root,fixture,output=self.output)
            run.assert_not_called()
            (fixture.parent/'ui_quality.py').write_text('')
            run.return_value.stdout=''
            run.return_value.returncode=0
            central_update._refresh_ui_tools(self.root,fixture,output=self.output)
            self.assertIn('retry_dependencies=True',run.call_args.args[0][3])
            self.assertEqual(run.call_args.kwargs['cwd'],fixture.parent)

    def test_visual_review_binds_evidence_and_exposes_material_findings(self):
        evidence=self.root/'capture.png'
        evidence.write_bytes(b'fixture screenshot')
        folder=self.root/'.gaston/run';folder.mkdir()
        review={'surfaces':[{'surface':'Dashboard','state':'loaded','viewport':'390x900',
                             'observations':'Primary action clipped','evidence':['capture.png']}],
                'findings':[{'surface':'Dashboard','severity':'material',
                             'observed':'Action clipped','expected':'Reachable'}]}
        record=ui_quality.review_record(self.root,folder,review,'revision-1')
        self.assertEqual(record['status'],'changes_required')
        self.assertEqual(record['surfaces'][0]['evidence_hashes']['capture.png'],ui_quality._digest(evidence.read_bytes()))
        with self.assertRaises(ValueError):
            ui_quality.review_record(self.root,folder,{'surfaces':[], 'findings':[]},'revision-1')
        review['surfaces'][0]['evidence']=[]
        with self.assertRaises(ValueError):
            ui_quality.review_record(self.root,folder,review,'revision-1')
        review['surfaces'][0]['evidence_gap']='Browser unavailable'
        review['findings']=[]
        self.assertEqual(ui_quality.review_record(self.root,folder,review,'revision-2')['status'],'evidence_gaps')

    def test_design_context_persists_and_scopes_decisions(self):
        (self.root/'admin').mkdir()
        (self.root/'other').mkdir()
        with patch.dict('os.environ',{'GASTON_ENGINE_MODE':'central'}):
            ui_quality.design_context(self.root,'admin',{'icons':{'rule':'Use aligned action icons','source':'Approved shared Button'}})
            ui_quality.design_context(self.root,'admin',{'density':{'rule':'Compact tables','source':'Current design'}})
            self.assertEqual(len(ui_quality.design_context(self.root,'admin')['decisions']),2)
            self.assertIn('Compact tables',ui_quality.design_brief(self.root,['admin/src']))
            self.assertEqual(ui_quality.design_brief(self.root,['other/src']),'')
            ui_quality.design_context(self.root,'not-built-yet',{'icons':{'rule':'One outline set','source':'Direction'}})
            self.assertIn('One outline set',ui_quality.design_brief(self.root,['not-built-yet']))
            (self.root/'file').write_text('')
            for wrong in ('../escape','file'):
                with self.assertRaises(ValueError):
                    ui_quality.design_context(self.root,wrong)

    def test_prompt_contract(self):
        self.assertIn('actual rendering independently',ui_quality.LEAD_GUIDANCE)
        self.assertIn('fix defects before handoff',ui_quality.BUILDER_GUIDANCE.replace('  ',' '))
        self.assertIn('Missing optional skills',ui_quality.LEAD_GUIDANCE)


if __name__=='__main__':
    unittest.main()
