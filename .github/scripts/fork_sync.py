"""Fast-forward upstream's main unchanged, then test PRs into the custom branch."""
import json
import os
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

REPOSITORY = 'nikeyda/NX2Apple'
UPSTREAM = 'LNPANDY/NX2Apple'
CUSTOM = 'nikey/custom'
WORKFLOW = 'tests.yml'
MARKER = '<!-- nx2apple-fork-sync -->'
GOOD = {'success', 'skipped', 'neutral'}
# Kept in step with tests.yml by a contract test. Missing or renamed jobs fail closed.
REQUIRED_JOBS = (
    'Build check (Mac host, gfx tests, iOS sources)',
    'Changed areas',
    'Host tests, iOS shell package and unsigned iOS app',
    'Mac launcher (frontend, swift test)',
    'Patch queue (series applies to the pin, tool tests, dry bump against seedds main, issues',
    'Qt front end (frontend-qt tests)',
    'Release notes lint (release-notes/*.md)',
    'Stack (is this the tip?)',
    'Tool tests',
    'Triage script tests (.github/scripts)',
)


class APIError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(f'GitHub HTTP {status}: {message}')
        self.status = status


class GitHub:
    def __init__(self, token):
        self.token = token

    def request(self, method, path, data=None):
        request = Request(
            'https://api.github.com/' + path,
            data=None if data is None else json.dumps(data).encode(),
            method=method,
            headers={'Authorization': 'Bearer ' + self.token,
                     'Accept': 'application/vnd.github+json',
                     'X-GitHub-Api-Version': '2022-11-28',
                     'User-Agent': 'NX2Apple-fork-sync'},
        )
        try:
            with urlopen(request, timeout=60) as response:
                body = response.read()
                return json.loads(body) if body else None
        except HTTPError as error:
            try:
                message = json.loads(error.read()).get('message', str(error.code))
            except (ValueError, UnicodeError):
                message = str(error.code)
            raise APIError(error.code, message) from None

    def pages(self, path, key=None):
        result = []
        separator = '&' if '?' in path else '?'
        for page in range(1, 101):
            data = self.request('GET', f'{path}{separator}per_page=100&page={page}')
            rows = data[key] if key else data
            result.extend(rows)
            if len(rows) < 100:
                return result
        raise RuntimeError('Pagination limit reached, refusing an incomplete check')


class Sync:
    def __init__(self, api, log=print):
        self.api = api
        self.log = log
        self.root = 'repos/' + REPOSITORY

    def sha(self, repo, branch):
        return self.api.request('GET', f'repos/{repo}/git/ref/heads/{quote(branch, safe="")}')['object']['sha']

    def comparison(self, base, head):
        return self.api.request('GET', f'{self.root}/compare/{base}...{head}')

    def mirror_main(self):
        source = self.sha(UPSTREAM, 'main')
        current = self.sha(REPOSITORY, 'main')
        if current == source:
            self.log('main: already matches ' + UPSTREAM + ':main')
            return
        comparison = self.comparison(current, source)
        if comparison['behind_by'] != 0 or comparison['ahead_by'] <= 0:
            raise RuntimeError('main differs from upstream history, refusing to overwrite it')
        # GitHub also checks ancestry atomically. A concurrent divergent update is refused.
        result = self.api.request('PATCH', f'{self.root}/git/refs/heads/main', {
            'sha': source, 'force': False,
        })
        if result['object']['sha'] != source:
            raise RuntimeError('GitHub did not confirm the expected upstream commit')
        self.log(f'main: fast-forwarded to {UPSTREAM}:main at {source[:12]}')

    def open_pr(self, base, branch):
        query = urlencode({'state': 'open', 'base': base, 'head': 'nikeyda:' + branch})
        prs = self.api.pages(f'{self.root}/pulls?{query}')
        if len(prs) > 1:
            raise RuntimeError('More than one sync PR, manual review needed')
        if prs and MARKER not in (prs[0].get('body') or ''):
            raise RuntimeError('Sync branch belongs to an unrecognized PR, leaving it alone')
        return prs[0] if prs else None

    def merge_into_candidate(self, branch, sha):
        try:
            self.api.request('POST', f'{self.root}/merges', {
                'base': branch, 'head': sha,
                'commit_message': f'Sync candidate: merge {sha[:12]} into {branch}',
            })
            return True
        except APIError as error:
            if error.status == 409:
                return False
            raise

    def report_tests(self, sha, state, url, description):
        # workflow_dispatch job checks do not satisfy PR rulesets. Commit statuses do,
        # and remain tied to the exact tested SHA, with a link to the actual full run.
        latest = {}
        for status in self.api.pages(f'{self.root}/commits/{sha}/statuses'):
            latest.setdefault(status['context'], status)
        for name in REQUIRED_JOBS:
            report = {'context': name, 'state': state, 'target_url': url,
                      'description': description}
            if all(latest.get(name, {}).get(k) == v for k, v in report.items()):
                continue
            self.api.request('POST', f'{self.root}/statuses/{sha}', report)

    def checks_pass(self, branch, sha):
        query = urlencode({'branch': branch, 'event': 'workflow_dispatch'})
        runs = self.api.pages(f'{self.root}/actions/workflows/{WORKFLOW}/runs?{query}', 'workflow_runs')
        runs = [r for r in runs if r['head_sha'] == sha
                and r.get('head_repository', {}).get('full_name') == REPOSITORY]
        if not runs:
            self.report_tests(sha, 'pending', f'https://github.com/{REPOSITORY}/actions/workflows/{WORKFLOW}',
                              'Waiting for the full tests workflow for this commit')
            self.api.request('POST', f'{self.root}/actions/workflows/{WORKFLOW}/dispatches', {'ref': branch})
            self.log(f'{branch}: dispatched the full tests workflow for {sha[:12]}')
            return False
        run = max(runs, key=lambda r: (r['run_number'], r.get('run_attempt', 1)))
        url = f'https://github.com/{REPOSITORY}/actions/runs/{run["id"]}'
        description = f'Full tests run {run["id"]}, attempt {run.get("run_attempt", 1)}'
        if run['status'] != 'completed' or run['conclusion'] != 'success':
            state = 'failure' if run['status'] == 'completed' else 'pending'
            self.report_tests(sha, state, url, description + ': ' + (run.get('conclusion') or run['status']))
            self.log(f'{branch}: tests are {run["status"]}/{run.get("conclusion")}, leaving the PR open')
            return False
        jobs = self.api.pages(f'{self.root}/actions/runs/{run["id"]}/jobs', 'jobs')
        names = [j.get('name') for j in jobs]
        if (any(names.count(name) != 1 for name in REQUIRED_JOBS)
                or any(j['status'] != 'completed' or j['conclusion'] not in GOOD for j in jobs)):
            self.report_tests(sha, 'failure', url, description + ': required jobs missing or unsuccessful')
            return False
        self.report_tests(sha, 'success', url, description + ': all required jobs passed')
        # The API-created PR does not trigger ordinary pull_request workflows. Its explicitly
        # dispatched tests run is mandatory. Other checks must also finish without a failure.
        checks = self.api.pages(f'{self.root}/commits/{sha}/check-runs', 'check_runs')
        if any(c['status'] != 'completed' or c['conclusion'] not in GOOD for c in checks):
            return False
        statuses = self.api.pages(f'{self.root}/commits/{sha}/statuses')
        latest = {}
        for status in statuses:  # GitHub returns newest first.
            latest.setdefault(status['context'], status['state'])
        # These ten contexts were just refreshed from the verified full run. Other
        # statuses retain their own latest verdict and still block a merge on failure.
        return all(state == 'success' for name, state in latest.items() if name not in REQUIRED_JOBS)

    def reviewed(self, number):
        reviews = self.api.pages(f'{self.root}/pulls/{number}/reviews')
        latest = {}
        for review in reviews:
            if review['state'] in {'APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'}:
                latest[review['user']['login']] = review['state']
        return 'CHANGES_REQUESTED' not in latest.values()

    def sync(self, source_repo, source_branch, target, branch):
        source = self.sha(source_repo, source_branch)
        base = self.sha(REPOSITORY, target)
        if self.comparison(base, source)['ahead_by'] == 0:
            self.log(f'{target}: already includes {source_repo}:{source_branch}')
            return
        pr = self.open_pr(target, branch)
        try:
            self.sha(REPOSITORY, branch)
        except APIError as error:
            if error.status != 404:
                raise
            # Start from the source, so a conflicting update can still have a reviewable PR.
            self.api.request('POST', f'{self.root}/git/refs', {'ref': 'refs/heads/' + branch, 'sha': source})
        conflicts = not self.merge_into_candidate(branch, source)
        conflicts = not self.merge_into_candidate(branch, base) or conflicts
        if pr is None:
            pr = self.api.request('POST', f'{self.root}/pulls', {
                'base': target, 'head': branch,
                'title': f'Sync {source_repo}:{source_branch} into {target}',
                'body': f'{MARKER}\n\nBring {source_repo}:{source_branch} into `{target}`. '
                        'The full tests workflow must pass for the current candidate before merge. '
                        'Conflicts, failed checks and changes-requested reviews leave this PR open.',
            })
        self.log(f'{target}: {pr["html_url"]}')
        if conflicts:
            self.log(f'{target}: merge conflict, resolve it in this PR before proceeding')
            return
        candidate = self.sha(REPOSITORY, branch)
        if not self.checks_pass(branch, candidate):
            return
        pr = self.api.request('GET', f'{self.root}/pulls/{pr["number"]}')
        # Re-read heads after the checks. No stale or unchecked head is ever merged.
        current_base = self.sha(REPOSITORY, target)
        if (pr['draft'] or pr['state'] != 'open' or pr['mergeable'] is not True
                or pr['head']['sha'] != candidate or current_base != base
                or self.comparison(current_base, candidate)['behind_by'] != 0
                or not self.reviewed(pr['number'])):
            self.log(f'{target}: branch or review state changed, leaving the PR open')
            return
        result = self.api.request('PUT', f'{self.root}/pulls/{pr["number"]}/merge', {
            'sha': candidate, 'merge_method': 'merge',
        })
        if not result.get('merged'):
            raise RuntimeError('GitHub refused the merge, no override attempted')
        self.log(f'{target}: merged tested candidate {candidate[:12]}')

    def run(self):
        # Follow LNPANDY's engine selection rather than independently bumping nxnative.
        try:
            path = f'{self.root}/actions/workflows/sync-upstream.yml'
            workflow = self.api.request('GET', path)
            if workflow['state'] == 'active':
                self.api.request('PUT', path + '/disable')
            else:
                self.log('Inherited engine sync is already inactive')
        except APIError as error:
            if error.status != 404:
                raise
            self.log('Inherited engine sync is not registered in this fork')
        self.mirror_main()
        self.sync(REPOSITORY, 'main', CUSTOM, 'sync/fork-custom')


def main():
    if os.environ.get('GITHUB_REPOSITORY') != REPOSITORY:
        raise SystemExit('This automation is restricted to ' + REPOSITORY)
    token = os.environ.get('GH_TOKEN')
    if not token:
        raise SystemExit('GH_TOKEN is required (use the job GITHUB_TOKEN)')
    Sync(GitHub(token)).run()


if __name__ == '__main__':
    main()
