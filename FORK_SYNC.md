# Personal fork workflow

`main` follows `LNPANDY/NX2Apple:main`. Personal product changes belong on
`nikey/custom` or feature branches targeting `nikey/custom`. The only fork-owned
files on `main` are this synchronization infrastructure and its tests.

The **Fork upstream sync** workflow starts when this setup reaches `main`, checks
hourly, and resumes after its test runs finish:

1. Merge the upstream source and current fork main into `sync/fork-main`.
2. Open or update a PR targeting `main` and dispatch the full `tests.yml` suite.
3. Merge that PR only after the current candidate passes the suite and all other
   checks, has no blocking review, has no conflict, and still includes the current base.
4. Apply the same PR and check process from fork `main` into `nikey/custom` using
   `sync/fork-custom`.

The workflow never pushes directly to `main` or the custom branch, force-pushes,
resolves conflicts automatically, bypasses checks, or publishes an app. A conflict
or failure leaves a visible PR open. Merge commits preserve upstream ancestry and
personal changes. GitHub can delay hourly scheduled runs.

## Repository setup

- Keep `main` as the default branch so the scheduler finds this workflow.
- Create `nikey/custom` before the first run.
- Enable GitHub Actions and permit Actions to create pull requests in repository
  Settings, Actions, General. The job uses its built-in `GITHUB_TOKEN`, with no PAT
  or repository secret. The explicit tests dispatch is needed because a PR created
  by `GITHUB_TOKEN` does not start ordinary PR workflows.
- Enable the inherited **tests** workflow and **Fork upstream sync** workflow.
- Disable the inherited **Sync upstream** workflow in this personal fork. It bumps
  the separate `seedds/nxnative` engine pin, whereas this fork follows the engine
  version selected by `LNPANDY/NX2Apple`. Do not change that workflow upstream.
- The synchronizer also disables that inherited workflow on every run, once GitHub
  registers it, so an upstream update cannot silently resume engine-pin automation.
- Require pull requests and passing status checks with an up-to-date branch on both
  `main` and `nikey/custom`, with no bypass. This closes a concurrent base-update race
  between the script's last check and GitHub accepting the merge.
- Existing branch protection remains in force. The automation uses the normal PR
  merge API and stops if GitHub refuses a merge.

To start a run, use Actions, Fork upstream sync, Run workflow, on `main`.

## Local work

Commit personal changes on a feature branch and open its PR against `nikey/custom`.
After a synchronization PR merges, fetch `origin` and integrate `origin/nikey/custom`
into the local custom branch. GitHub synchronization does not modify uncommitted
files on this Mac. Do not reset or clean a working tree to receive updates.

Validation of the automation itself:

```sh
python3 -m unittest discover -s .github/scripts/tests -p test_fork_sync.py -v
```
