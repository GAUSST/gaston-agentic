"""Regression tests for language-aware verification path inference."""
import json
from pathlib import Path
import tempfile
import unittest

import verification_brief
from verification_planner import infer_path_areas, select_checks


class VerificationPlannerPathInferenceTests(unittest.TestCase):
    def test_flutter_toast_controller_does_not_require_api_integration(self):
        areas, ripple = infer_path_areas(["lib/kp_toast_controller.dart"])

        self.assertEqual(areas, {"mobile"})
        self.assertEqual(ripple, set())

        steps = [
            {"name": "api_integration"},
            {"name": "flutter_analyze"},
            {"name": "flutter_tests"},
            {"name": "mobile_e2e"},
            {"name": "backend_verify"},
        ]
        result = select_checks({}, steps, ["lib/kp_toast_controller.dart"])

        self.assertEqual(result["areas"], ["mobile"])
        self.assertNotIn("api_integration", result["selected"])
        self.assertIn("flutter_analyze", result["selected"])
        self.assertIn("flutter_tests", result["selected"])
        self.assertNotIn("api_integration", result["missing"])
        self.assertEqual(result["missing"], [])

    def test_flutter_controller_directory_remains_mobile_only(self):
        areas, ripple = infer_path_areas(
            ["lib/controllers/kp_toast_controller.dart"]
        )

        self.assertEqual(areas, {"mobile"})
        self.assertEqual(ripple, set())

    def test_java_controller_still_requires_api_integration(self):
        path = "backend/src/main/java/com/example/PaymentController.java"
        areas, ripple = infer_path_areas([path])

        self.assertEqual(areas, {"backend", "api"})
        self.assertEqual(ripple, {"flutter_tests", "web_e2e"})

        steps = [
            {"name": "api_integration"},
            {"name": "backend_verify"},
            {"name": "flutter_tests"},
            {"name": "web_e2e"},
        ]
        result = select_checks({}, steps, [path])

        self.assertIn("api_integration", result["selected"])
        self.assertNotIn("api_integration", result["missing"])

    def test_backend_typescript_controller_still_requires_api_integration(self):
        areas, ripple = infer_path_areas(
            ["backend/src/controllers/payment_controller.ts"]
        )

        self.assertEqual(areas, {"backend", "api"})
        self.assertEqual(ripple, {"flutter_tests", "web_e2e"})

    def test_backend_python_controller_still_requires_api_integration(self):
        areas, ripple = infer_path_areas(
            ["backend/controllers/payment_controller.py"]
        )

        self.assertEqual(areas, {"backend", "api"})
        self.assertEqual(ripple, {"flutter_tests", "web_e2e"})


    def test_backend_readme_and_docs_do_not_trigger_backend_or_web_gates(self):
        paths=[
            "backend/README.md",
            "backend/docs/architecture.md",
            "backend/docs/guide.html",
        ]
        areas,ripple=infer_path_areas(paths)
        self.assertEqual(areas,set())
        self.assertEqual(ripple,set())

        result=select_checks({},[
            {"name":"backend_verify"},
            {"name":"web_e2e"},
            {"name":"flutter_tests"},
        ],paths,project_roots={"java":["backend"],"web":["frontend"]})
        self.assertEqual(result["areas"],[])
        self.assertNotIn("backend_verify",result["selected"])
        self.assertNotIn("web_e2e",result["selected"])

    def test_openapi_contract_in_backend_docs_selects_api_not_backend_build(self):
        path="backend/docs/openapi.yaml"
        areas,ripple=infer_path_areas([path])
        self.assertEqual(areas,{"api"})
        self.assertEqual(ripple,{"flutter_tests","web_e2e"})
        result=select_checks({},[
            {"name":"backend_verify"},
            {"name":"api_integration"},
            {"name":"flutter_tests"},
            {"name":"web_e2e"},
        ],[path],project_roots={"java":["backend"]})
        self.assertIn("api_integration",result["selected"])
        self.assertNotIn("backend_verify",result["selected"])


class ClientProjectTests(unittest.TestCase):
    """Frontend folder names must not demand a backend that is not there."""

    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()

    def put(self,path,data=''):
        file=self.root/path;file.parent.mkdir(parents=True,exist_ok=True)
        file.write_text(json.dumps(data) if isinstance(data,dict) else data)

    def plan(self,*paths,**task):
        for path in paths:
            if not (self.root/path).exists():self.put(path)
        return verification_brief.produce(self.root,{'goal':'Change the page',**task},{'changed_files':list(paths)},{'checks':[]})

    def server_gates(self,plan):
        return [g for g in plan['missing_gates'] if g.startswith(('api_integration','backend_verify','native_'))]

    def test_web_routes_need_only_web_checks(self):
        for prefix in ('','apps/shop/'):
            for dependency,path in (('@sveltejs/kit','src/routes/+page.svelte'),('@remix-run/react','app/routes/index.tsx'),
                                    ('next','app/api/users/route.ts'),('react','src/graphql/query.ts'),
                                    ('react','src/graphql/query.graphql'),('next','src/db/client.ts')):
                with self.subTest(path=prefix+path):
                    self.setUp()
                    self.put(prefix+'package.json',{'dependencies':{dependency:'*'}})
                    plan=self.plan(prefix+path)
                    self.assertEqual(self.server_gates(plan),[],plan)
                    self.assertTrue(any('web_e2e' in g for g in plan['missing_gates']),plan)

    def test_flutter_routes_need_only_flutter_checks(self):
        self.put('app/pubspec.yaml','name: app\ndependencies:\n  flutter:\n    sdk: flutter\n')
        plan=self.plan('app/lib/routes/app_routes.dart')
        self.assertEqual(self.server_gates(plan),[],plan)
        self.assertEqual(plan['areas'],['mobile'])

    def test_frontend_routes_beside_java_backend(self):
        self.put('backend/pom.xml','<project/>')
        self.put('web/package.json',{'dependencies':{'@sveltejs/kit':'*'}})
        self.assertEqual(self.server_gates(self.plan('web/src/routes/+page.svelte')),[])
        both=self.plan('web/src/routes/+page.svelte','backend/src/main/java/a/UserController.java')
        self.assertIn('api_integration',both['managed_api_gates'])
        shared=self.plan('contracts/openapi.yaml')
        self.assertIn('api_integration',shared['missing_gates'])

    def test_node_backend_routes_keep_their_integration_gate(self):
        self.put('package.json',{'dependencies':{'express':'*'}})
        plan=self.plan('src/routes/users.ts')
        self.assertTrue(any(g.startswith('native_integration') for g in plan['missing_gates']),plan)

    def test_unmanaged_backend_is_reported_not_impossible(self):
        self.put('go.mod','module example')
        plan=self.plan('routes/users.go')
        self.assertEqual(plan['missing_gates'],[],plan)
        self.assertIn('api_integration',plan['advisory_gaps'])
        self.assertIn('api_integration',self.plan('routes/users.go',verification_areas=['api'])['missing_gates'])


if __name__ == "__main__":
    unittest.main()
