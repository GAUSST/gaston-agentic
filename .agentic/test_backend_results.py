"""Backend results must come from the tests that ran, for Maven and Gradle."""
from __future__ import annotations
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import backend_runner
import verification_mcp as vm

PASSED = '<testsuite name="{n}" tests="2" failures="0"><testcase name="a"/><testcase name="b"/></testsuite>'
SKIPPED = '<testsuite name="{n}" tests="1" skipped="1"><testcase name="a"><skipped/></testcase></testsuite>'
FAILED = '<testsuite name="{n}" tests="1" failures="1"><testcase name="a"><failure>Access is denied</failure></testcase></testsuite>'


class Backend(unittest.TestCase):
    build_file = 'build.gradle'
    reports = 'build/test-results/test'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root/'service'; self.project.mkdir()
        (self.project/self.build_file).write_text('')
        self.argv = None

    def report(self, xml, name='Example', module='.'):
        path = self.project/module/self.reports/f'TEST-{name}.xml'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        path.write_text(xml.format(n=name))

    def verify(self, write=lambda: None, *, code=0, stdout='', stderr='', goal='test'):
        def execute(argv, **_):
            self.argv = argv
            write()
            return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr=stderr)
        with patch.object(backend_runner, 'installed_jdks', return_value=[]), \
             patch.object(backend_runner.shutil, 'which', return_value='/usr/bin/tool'), \
             patch.object(backend_runner.subprocess, 'run', side_effect=execute):
            result = backend_runner._run(self.root, 'service', goal=goal)
        return result, vm._executed_backend(result)


class GradleEvidenceTests(Backend):
    def test_passing_gradle_tests_are_acceptance_evidence(self):
        result, checked = self.verify(lambda: self.report(PASSED), stdout='BUILD SUCCESSFUL')
        self.assertEqual(checked['status'], 'pass')
        self.assertEqual(result['tests'], {'reports': 1, 'total': 2, 'failed': 0, 'skipped': 0})

    def test_reports_of_gradle_submodules_count(self):
        def write():
            self.report(PASSED, 'One', 'api'); self.report(PASSED, 'Two', 'core')
        result, checked = self.verify(write)
        self.assertEqual(checked['status'], 'pass')
        self.assertEqual(result['tests']['total'], 4)

    def test_older_reports_are_not_evidence(self):
        self.report(PASSED)
        _, checked = self.verify(stdout='> Task :test UP-TO-DATE\nBUILD SUCCESSFUL')
        self.assertEqual(checked['status'], 'blocked')

    def test_only_skipped_tests_are_not_evidence(self):
        _, checked = self.verify(lambda: self.report(SKIPPED))
        self.assertEqual(checked['status'], 'blocked')

    def test_ignored_test_failures_are_not_a_pass(self):
        _, checked = self.verify(lambda: self.report(FAILED))
        self.assertEqual(checked['status'], 'fail')

    def test_unreadable_report_is_not_evidence(self):
        _, checked = self.verify(lambda: self.report('<testsuite'))
        self.assertEqual(checked['status'], 'blocked')

    def test_gradle_is_told_to_run_unchanged_tests(self):
        self.verify()
        script = Path(self.argv[self.argv.index('--init-script')+1])
        self.assertIn('upToDateWhen { false }', script.read_text())
        self.verify(goal='test-compile')
        self.assertNotIn('--init-script', self.argv)


class MavenEvidenceTests(Backend):
    build_file = 'pom.xml'
    reports = 'target/surefire-reports'

    def test_maven_text_still_counts_without_reports(self):
        _, checked = self.verify(stdout='Tests run: 2, Failures: 0, Errors: 0, Skipped: 0')
        self.assertEqual(checked['status'], 'pass')

    def test_long_output_does_not_hide_maven_tests(self):
        _, checked = self.verify(lambda: self.report(PASSED), stdout='Tests run: 2\n'+'x'*20000)
        self.assertEqual(checked['status'], 'pass')


class FailureReasonTests(Backend):
    build_file = 'pom.xml'
    reports = 'target/surefire-reports'

    def test_failing_test_is_not_an_environment_problem(self):
        for message in ('Access is denied', 'Permission denied', 'Connection timed out', 'offline mode',
                        'user was not found in the directory'):
            with self.subTest(message):
                result, _ = self.verify(lambda: self.report(FAILED), code=1,
                                        stdout=f'[ERROR] ExampleTest.a:9 {message}\n[ERROR] Tests run: 1, Failures: 1, Errors: 0, Skipped: 0')
                self.assertEqual((result['status'], result['reason_code']), ('fail', None))
                result, _ = self.verify(code=1, stdout=f'{message}\nTests run: 3, Failures: 0, Errors: 1, Skipped: 0')
                self.assertEqual((result['status'], result['reason_code']), ('fail', None))

    def test_real_environment_problems_stay_blocked(self):
        for text, reason in (
                ('[ERROR] Could not create local repository at /x', 'CACHE_UNAVAILABLE'),
                ('java.nio.file.AccessDeniedException: Permission denied', 'CACHE_UNAVAILABLE'),
                ('[ERROR] Could not resolve dependencies for project a:b', 'DEPENDENCY_RESOLUTION_UNAVAILABLE'),
                ('* What went wrong:\nNo cached version available for offline mode', 'DEPENDENCY_RESOLUTION_UNAVAILABLE')):
            with self.subTest(text):
                result, _ = self.verify(code=1, stdout=text)
                self.assertEqual((result['status'], result['reason_code']), ('blocked', reason))

    def test_dependency_problem_after_passing_modules(self):
        passed = 'log: access is denied for bob\nTests run: 2, Failures: 0, Errors: 0, Skipped: 0\n'
        result, _ = self.verify(code=1, stdout=passed+'[ERROR] Could not resolve dependencies for project a:b')
        self.assertEqual(result['reason_code'], 'DEPENDENCY_RESOLUTION_UNAVAILABLE')
        result, _ = self.verify(lambda: self.report(PASSED), code=1, stdout='log: access is denied for bob\n',
                                stderr='* What went wrong:\nCould not resolve all files for configuration\n* Try:\n> x')
        self.assertEqual(result['reason_code'], 'DEPENDENCY_RESOLUTION_UNAVAILABLE')
        result, _ = self.verify(code=1, stdout=passed+'[ERROR] COMPILATION ERROR')
        self.assertEqual(result['status'], 'fail')


if __name__ == '__main__':
    unittest.main()
