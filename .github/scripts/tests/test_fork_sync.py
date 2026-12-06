"""Only fast-forward main, and require checked PRs for the custom branch."""
import importlib.util
import os
from pathlib import Path
import re
import unittest
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location('fork_sync', Path(__file__).parents[1] / 'fork_sync.py')
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)


class MirrorTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.worker = sync.Sync(self.api, log=lambda _: None)
        self.worker.sha = Mock(side_effect=['source', 'current'])
        self.worker.comparison = Mock(return_value={'ahead_by': 3, 'behind_by': 0})
        self.api.request.return_value = {'object': {'sha': 'source'}}

    def test_main_moves_directly_to_exact_upstream_commit_without_force_or_pr(self):
        self.worker.mirror_main()
        self.api.request.assert_called_once_with(
            'PATCH', 'repos/nikeyda/NX2Apple/git/refs/heads/main',
            {'sha': 'source', 'force': False})
        self.assertEqual(self.worker.sha.call_args_list[0].args, (sync.UPSTREAM, 'main'))
        self.assertEqual(self.worker.sha.call_args_list[1].args, (sync.REPOSITORY, 'main'))

    def test_equal_main_does_not_write(self):
        self.worker.sha.side_effect = ['source', 'source']
        self.worker.mirror_main()
        self.api.request.assert_not_called()
        self.worker.comparison.assert_not_called()

    def test_personal_commits_or_rewritten_upstream_never_get_overwritten(self):
        for ahead, behind in [(0, 2), (3, 2), (0, 0)]:
            with self.subTest(ahead=ahead, behind=behind):
                self.setUp()
                self.worker.comparison.return_value = {'ahead_by': ahead, 'behind_by': behind}
                with self.assertRaises(RuntimeError):
                    self.worker.mirror_main()
                self.api.request.assert_not_called()

    def test_atomic_fast_forward_refusal_is_not_retried_with_force(self):
        self.api.request.side_effect = sync.APIError(422, 'Not a fast forward')
        with self.assertRaises(sync.APIError):
            self.worker.mirror_main()
        self.assertEqual(self.api.request.call_count, 1)
        self.assertIs(self.api.request.call_args.args[2]['force'], False)

    def test_unexpected_update_result_stops_custom_sync(self):
        self.api.request.return_value = {'object': {'sha': 'unexpected'}}
        with self.assertRaises(RuntimeError):
            self.worker.mirror_main()


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.worker = sync.Sync(self.api, log=lambda _: None)
        self.run = {'id': 7, 'run_number': 3, 'run_attempt': 1, 'head_sha': 'candidate',
                    'head_repository': {'full_name': sync.REPOSITORY},
                    'status': 'completed', 'conclusion': 'success'}
        self.jobs = [{'name': name, 'status': 'completed', 'conclusion': 'success'}
                     for name in sync.REQUIRED_JOBS]
        self.checks = [{'status': 'completed', 'conclusion': 'success'}]
        self.statuses = []
        self.runs = [self.run]
        self.api.pages.side_effect = self.pages

    def pages(self, path, key=None):
        if key == 'workflow_runs':
            return self.runs
        if key == 'jobs':
            return self.jobs
        if key == 'check_runs':
            return self.checks
        if path.endswith('/statuses'):
            return self.statuses
        raise AssertionError(path)

    def passed(self):
        return self.worker.checks_pass('sync/fork-custom', 'candidate')

    def test_full_suite_and_checks_pass(self):
        self.assertTrue(self.passed())
        reports = self.reports()
        self.assertEqual({r['context'] for r in reports}, set(sync.REQUIRED_JOBS))
        self.assertTrue(all(r['state'] == 'success' for r in reports))
        self.assertTrue(all(r['target_url'].endswith('/actions/runs/7') for r in reports))

    def reports(self):
        calls = self.api.request.call_args_list
        reports = [c.args[2] for c in calls if c.args[:2] == (
            'POST', 'repos/nikeyda/NX2Apple/statuses/candidate')]
        return reports

    def test_required_job_names_match_the_actual_full_test_workflow(self):
        workflow = Path(__file__).parents[2] / 'workflows/tests.yml'
        names = re.findall(r'^    name: (.*?)(?:\s+#.*)?$', workflow.read_text(), re.M)
        self.assertEqual(set(sync.REQUIRED_JOBS), set(names))

    def test_missing_required_job_cannot_report_success(self):
        self.jobs.pop()
        self.assertFalse(self.passed())
        self.assertTrue(self.reports())
        self.assertTrue(all(r['state'] == 'failure' for r in self.reports()))

    def test_duplicate_job_does_not_stand_in_for_a_missing_job(self):
        self.jobs[-1] = self.jobs[0]
        self.assertFalse(self.passed())

    def test_a_skipped_required_job_matches_github_success_semantics(self):
        self.jobs[0]['conclusion'] = 'skipped'
        self.assertTrue(self.passed())

    def test_pending_or_failed_reruns_replace_old_success_reports(self):
        for status, conclusion, state in [('queued', None, 'pending'),
                                          ('completed', 'failure', 'failure')]:
            with self.subTest(status=status):
                self.setUp()
                self.statuses = [{'context': name, 'state': 'success'}
                                 for name in sync.REQUIRED_JOBS]
                self.run.update(status=status, conclusion=conclusion)
                self.assertFalse(self.passed())
                self.assertEqual(len(self.reports()), len(sync.REQUIRED_JOBS))
                self.assertTrue(all(r['state'] == state for r in self.reports()))

    def test_success_replaces_pending_bridge_reports_without_blocking_itself(self):
        self.statuses = [{'context': name, 'state': 'pending'} for name in sync.REQUIRED_JOBS]
        self.assertTrue(self.passed())
        self.assertTrue(all(r['state'] == 'success' for r in self.reports()))

    def test_unchanged_reports_are_not_written_every_hour(self):
        self.assertTrue(self.passed())
        self.statuses = list(self.reports())
        self.api.request.reset_mock()
        self.assertTrue(self.passed())
        self.api.request.assert_not_called()

    def test_a_report_write_failure_stops_the_merge(self):
        self.api.request.side_effect = sync.APIError(403, 'statuses write denied')
        with self.assertRaises(sync.APIError):
            self.passed()

    def test_missing_or_old_head_run_dispatches_checks_and_does_not_merge(self):
        self.run['head_sha'] = 'old-head'
        self.assertFalse(self.passed())
        method, path, data = self.api.request.call_args.args
        self.assertEqual(method, 'POST')
        self.assertTrue(path.endswith('/tests.yml/dispatches'))
        self.assertEqual(data, {'ref': 'sync/fork-custom'})
        self.assertEqual(len(self.reports()), len(sync.REQUIRED_JOBS))
        self.assertTrue(all(r['state'] == 'pending' for r in self.reports()))

    def test_run_from_other_repository_does_not_count(self):
        self.run['head_repository']['full_name'] = 'someone/other'
        self.assertFalse(self.passed())

    def test_pending_failed_cancelled_or_missing_suite_never_passes(self):
        for status, conclusion in [('in_progress', None), ('queued', None),
                                   ('completed', 'failure'), ('completed', 'cancelled')]:
            with self.subTest(status=status, conclusion=conclusion):
                self.run.update(status=status, conclusion=conclusion)
                self.assertFalse(self.passed())

    def test_latest_rerun_failure_overrides_an_old_success(self):
        self.runs.append(dict(self.run, run_attempt=2, conclusion='failure'))
        self.assertFalse(self.passed())

    def test_no_jobs_or_failed_job_cannot_pass(self):
        for jobs in [[], [{'status': 'completed', 'conclusion': 'failure'}]]:
            with self.subTest(jobs=jobs):
                self.jobs = jobs
                self.assertFalse(self.passed())

    def test_other_pending_or_failed_checks_block_merge(self):
        for check in [{'status': 'queued', 'conclusion': None},
                      {'status': 'completed', 'conclusion': 'failure'}]:
            with self.subTest(check=check):
                self.checks = [check]
                self.assertFalse(self.passed())

    def test_legacy_status_uses_latest_per_context(self):
        self.statuses = [{'context': 'external', 'state': 'failure'},
                         {'context': 'external', 'state': 'success'}]
        self.assertFalse(self.passed())
        self.statuses.reverse()
        self.assertTrue(self.passed())


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.worker = sync.Sync(self.api, log=lambda _: None)
        self.pr = {'number': 12, 'html_url': 'https://github.com/nikeyda/NX2Apple/pull/12',
                   'draft': False, 'state': 'open', 'mergeable': True, 'head': {'sha': 'candidate'}}
        self.worker.sha = Mock(side_effect=['source', 'base', 'candidate', 'candidate', 'base'])
        self.worker.comparison = Mock(side_effect=[{'ahead_by': 1}, {'behind_by': 0}])
        self.worker.open_pr = Mock(return_value=self.pr)
        self.worker.merge_into_candidate = Mock(return_value=True)
        self.worker.checks_pass = Mock(return_value=True)
        self.worker.reviewed = Mock(return_value=True)
        self.api.request.side_effect = self.request
        self.merges = []

    def request(self, method, path, data=None):
        if method == 'GET':
            return self.pr
        if method == 'PUT' and path.endswith('/pulls/12/merge'):
            self.merges.append(data)
            return {'merged': True}
        raise AssertionError((method, path, data))

    def run_sync(self):
        self.worker.sync(sync.REPOSITORY, 'main', sync.CUSTOM, 'sync/fork-custom')

    def test_merge_uses_expected_head_and_preserves_history(self):
        self.run_sync()
        self.assertEqual(self.merges, [{'sha': 'candidate', 'merge_method': 'merge'}])

    def test_failed_suite_conflict_or_review_prevents_merge(self):
        for guard in ['checks_pass', 'merge_into_candidate', 'reviewed']:
            with self.subTest(guard=guard):
                self.setUp()
                getattr(self.worker, guard).return_value = False
                self.run_sync()
                self.assertEqual(self.merges, [])

    def test_changed_base_prevents_merge(self):
        self.worker.sha.side_effect = ['source', 'base', 'candidate', 'candidate', 'new-base']
        self.run_sync()
        self.assertEqual(self.merges, [])

    def test_unchecked_head_draft_closed_or_nonmergeable_pr_is_left_open(self):
        for field, value in [('head', {'sha': 'unchecked'}), ('draft', True),
                             ('state', 'closed'), ('mergeable', False), ('mergeable', None)]:
            with self.subTest(field=field, value=value):
                self.setUp()
                self.pr[field] = value
                self.run_sync()
                self.assertEqual(self.merges, [])

    def test_stale_candidate_without_base_is_not_merged(self):
        self.worker.comparison.side_effect = [{'ahead_by': 1}, {'behind_by': 1}]
        self.run_sync()
        self.assertEqual(self.merges, [])

    def test_no_new_source_commits_does_not_write(self):
        self.worker.comparison.side_effect = [{'ahead_by': 0}]
        self.run_sync()
        self.api.request.assert_not_called()
        self.worker.merge_into_candidate.assert_not_called()

    def test_main_then_custom_order(self):
        self.api.request.side_effect = None
        self.api.request.return_value = {'state': 'active'}
        worker = sync.Sync(self.api)
        worker.mirror_main = Mock()
        worker.sync = Mock()
        order = Mock()
        order.attach_mock(worker.mirror_main, 'mirror')
        order.attach_mock(worker.sync, 'custom')
        worker.run()
        self.assertEqual([c.args for c in self.api.request.call_args_list], [
            ('GET', 'repos/nikeyda/NX2Apple/actions/workflows/sync-upstream.yml'),
            ('PUT', 'repos/nikeyda/NX2Apple/actions/workflows/sync-upstream.yml/disable'),
        ])
        self.assertEqual([c[0] for c in order.mock_calls], ['mirror', 'custom'])
        worker.sync.assert_called_once_with(
            sync.REPOSITORY, 'main', 'nikey/custom', 'sync/fork-custom')


class AccessTests(unittest.TestCase):
    def test_already_disabled_engine_sync_does_not_call_disable_again(self):
        for state in ['disabled_manually', 'disabled_fork', 'disabled_inactivity']:
            with self.subTest(state=state):
                api = Mock()
                api.request.return_value = {'state': state}
                worker = sync.Sync(api, log=lambda _: None)
                worker.mirror_main = Mock()
                worker.sync = Mock()
                worker.run()
                api.request.assert_called_once_with(
                    'GET', 'repos/nikeyda/NX2Apple/actions/workflows/sync-upstream.yml')
                worker.mirror_main.assert_called_once_with()
                worker.sync.assert_called_once()

    def test_unregistered_engine_sync_is_safe_but_other_errors_stop(self):
        for status in [404, 403]:
            with self.subTest(status=status):
                api = Mock()
                api.request.side_effect = sync.APIError(status, 'test')
                worker = sync.Sync(api, log=lambda _: None)
                worker.mirror_main = Mock()
                worker.sync = Mock()
                if status == 404:
                    worker.run()
                    worker.mirror_main.assert_called_once_with()
                    self.assertEqual(worker.sync.call_count, 1)
                else:
                    with self.assertRaises(sync.APIError):
                        worker.run()
                    worker.sync.assert_not_called()
                    worker.mirror_main.assert_not_called()

    def test_main_mirror_failure_stops_custom_update(self):
        api = Mock()
        api.request.return_value = {'state': 'disabled_manually'}
        worker = sync.Sync(api, log=lambda _: None)
        worker.mirror_main = Mock(side_effect=RuntimeError('diverged main'))
        worker.sync = Mock()
        with self.assertRaises(RuntimeError):
            worker.run()
        worker.sync.assert_not_called()

    def test_other_forks_never_run(self):
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'LNPANDY/NX2Apple', 'GH_TOKEN': 'test'}):
            with self.assertRaises(SystemExit):
                sync.main()

    def test_changes_requested_needs_a_later_approval_or_dismissal(self):
        api = Mock()
        api.pages.return_value = [{'user': {'login': 'owner'}, 'state': 'CHANGES_REQUESTED'}]
        worker = sync.Sync(api)
        self.assertFalse(worker.reviewed(12))
        api.pages.return_value.append({'user': {'login': 'owner'}, 'state': 'APPROVED'})
        self.assertTrue(worker.reviewed(12))

    def test_foreign_sync_pr_is_not_modified(self):
        api = Mock()
        api.pages.return_value = [{'body': 'Someone else owns this branch'}]
        with self.assertRaises(RuntimeError):
            sync.Sync(api).open_pr('main', 'sync/fork-main')
        api.request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
