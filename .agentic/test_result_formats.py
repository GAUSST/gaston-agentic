"""Test tools of every language are read one test at a time."""
import json
import unittest

import result_formats


def printed(kind, text):
    return result_formats.read_printed(kind, text)


class ReportTests(unittest.TestCase):
    def outcomes(self, results):
        return {name: next(iter(row)) for name, row in results.outcomes.items()}

    def test_junit(self):
        results = result_formats.read_report(
            b'<testsuites><testsuite name="s"><testcase classname="A" name="ok"/>'
            b'<testcase classname="A" name="bad"><failure/></testcase>'
            b'<testcase classname="A" name="later"><skipped/></testcase></testsuite></testsuites>')
        self.assertEqual(self.outcomes(results), {'A > ok': 'pass', 'A > bad': 'fail', 'A > later': 'skip'})
        self.assertEqual((results.total, results.failures, results.skipped), (3, 1, 1))

    def test_junit_failure_outside_a_test_is_not_lost(self):
        results = result_formats.read_report(b'<testsuite errors="1"><testcase name="ok"/></testsuite>')
        self.assertEqual((results.failed, results.broken, results.failures), (0, 1, 1))

    def test_setup_error_is_seen_beside_a_failing_test(self):
        failing = '<testsuite failures="1"><testcase name="ok"/><testcase name="old"><failure/></testcase></testsuite>'
        self.assertEqual(result_formats.read_report(f'<testsuites failures="1">{failing}</testsuites>'.encode()).broken, 0)
        both = f'<testsuites>{failing}<testsuite errors="1"/></testsuites>'
        self.assertEqual(result_formats.read_report(both.encode()).broken, 1)

    def test_dotnet(self):
        results = result_formats.read_report(
            b'<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results>'
            b'<UnitTestResult testName="A.Ok" outcome="Passed"/><UnitTestResult testName="A.Bad" outcome="Failed"/>'
            b'<UnitTestResult testName="A.Later" outcome="NotExecuted"/></Results></TestRun>')
        self.assertEqual(self.outcomes(results), {'A.Ok': 'pass', 'A.Bad': 'fail', 'A.Later': 'skip'})

    def test_jest_and_rspec(self):
        jest = result_formats.read_report(json.dumps({'testResults': [
            {'name': 'a.test.js', 'status': 'failed', 'assertionResults': [
                {'fullName': 'adds', 'status': 'passed'}, {'fullName': 'later', 'status': 'pending'}]}]}).encode())
        self.assertEqual(self.outcomes(jest), {'a.test.js > adds': 'pass', 'a.test.js > later': 'skip'})
        self.assertEqual(jest.broken, 1)  # The file failed without a failing test.
        rspec = result_formats.read_report(json.dumps({'examples': [
            {'file_path': 'a_spec.rb', 'full_description': 'adds', 'status': 'failed'}], 'summary': {}}).encode())
        self.assertEqual(self.outcomes(rspec), {'a_spec.rb > adds': 'fail'})

    def test_go(self):
        lines = [{'Action': 'pass', 'Package': 'x', 'Test': 'TestA'}, {'Action': 'skip', 'Package': 'x', 'Test': 'TestB'},
                 {'Action': 'pass', 'Package': 'x'}, {'Action': 'fail', 'Package': 'y'}]
        results = printed('go', '\n'.join(map(json.dumps, lines)))
        self.assertEqual(self.outcomes(results), {'x > TestA': 'pass', 'x > TestB': 'skip'})
        self.assertEqual(results.broken, 1)  # Package y did not build.

    def test_cargo_and_tap(self):
        cargo = printed('cargo', 'test a::ok ... ok\ntest a::bad ... FAILED\ntest a::later ... ignored\ntest result: FAILED.')
        self.assertEqual(self.outcomes(cargo), {'a::ok': 'pass', 'a::bad': 'fail', 'a::later': 'skip'})
        tap = printed('tap', 'TAP version 13\nok 1 - adds\nnot ok 2 - subtracts\nok 3 - later # SKIP no server\n1..3')
        self.assertEqual(self.outcomes(tap), {'adds': 'pass', 'subtracts': 'fail', 'later': 'skip'})

    def test_unknown_or_unsafe_content_is_refused(self):
        for data in (b'{"other": 1}', b'not a report', b'<!DOCTYPE x><testsuite/>', b'<html/>'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                result_formats.read_report(data)

    def test_comparison(self):
        before = {'a': {'pass': 1}, 'b': {'fail': 1}, 'c': {'pass': 1}, 'd': {'pass': 1}, 'e': {'fail': 1}}
        after = {'a': {'fail': 1}, 'b': {'fail': 1}, 'c': {'skip': 1}, 'e': {'pass': 1}, 'new': {'fail': 1}}
        changes = result_formats.compare(before, after)
        self.assertEqual(changes, {'new_failures': ['a', 'new'], 'already_failing': ['b'],
                                   'stopped_running': ['c', 'd'], 'fixed': ['e']})

    def test_repeated_names_are_counted(self):
        self.assertEqual(result_formats.compare({'a': {'pass': 3}}, {'a': {'pass': 1, 'skip': 2}})['stopped_running'], ['a'])
        for before, after, stopped in (({'pass': 2}, {'pass': 1}, ['a']), ({'pass': 2, 'fail': 1}, {'pass': 1, 'fail': 1}, ['a']),
                                       ({'pass': 2}, {'pass': 1, 'fail': 1}, []), ({'pass': 1, 'fail': 1}, {'pass': 1}, [])):
            with self.subTest(before=before, after=after):
                self.assertEqual(result_formats.compare({'a': before}, {'a': after})['stopped_running'], stopped)
        self.assertEqual(result_formats.compare({'a': {'fail': 1, 'pass': 1}}, {'a': {'fail': 2}})['new_failures'], ['a'])


if __name__ == '__main__':
    unittest.main()
