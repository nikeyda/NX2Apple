# Personal fork workflow

`main` mirrors the exact commit at `LNPANDY/NX2Apple:main`. It receives direct
fast-forward updates, without a PR or a fork CI gate. Do not add personal commits,
automation files or merge commits to it.

`nikey/custom` is the default branch. It holds personal product changes and this
synchronization infrastructure. Feature branches and upstream updates reach it
through PRs with passing checks.

The **Fork upstream sync** workflow runs on `nikey/custom` after a push, hourly,
and after the synchronization tests finish:

1. Read the original project's `main` commit and the fork's `main` commit.
2. If the fork is behind, move its `main` reference to the exact original commit
   with `force: false`. No local merge commit or PR is created for this step.
3. Merge fork `main` and current `nikey/custom` into `sync/fork-custom`.
4. Open or update a PR into `nikey/custom` and dispatch the full `tests.yml` suite.
5. Report the verified full-run result as commit statuses for all ten required jobs.
   [GitHub does not count `workflow_dispatch` job checks toward PR rulesets](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks#checks-from-some-workflow-jobs-are-not-evaluated).
6. Merge only the current candidate after the suite and all other checks succeed,
   with no conflict, blocking review or outdated base.

The trusted synchronizer reports success only for the exact candidate SHA after
every required job has completed successfully or been skipped by its existing
condition. Missing or renamed jobs, failures and incomplete runs never report
success. Statuses link to the actual full run. New runs replace stale statuses,
and unchanged reports are not written repeatedly. The workflow needs
`statuses: write` for these reports. No branch protection is removed or bypassed.

If `main` contains personal commits or upstream rewrites history, the workflow
stops rather than overwriting either history. A conflicting or failing custom
update leaves its PR open. GitHub can delay scheduled runs and hosted Mac jobs.
Upstream CI failures do not prevent the original commit from reaching mirror
`main`, but the custom branch still requires its own passing candidate checks.

## Repository setup

- Set `nikey/custom` as the default branch so GitHub schedules its workflow.
- Protect `main` against deletion and force pushes. Do not require PRs or fork
  status checks on this upstream mirror.
- Protect `nikey/custom` with PR-only updates, all ten jobs in `tests.yml`, strict
  up-to-date checks, no bypass, no deletion and no force pushes.
- Enable Actions and allow Actions to create PRs in Settings, Actions, General.
  Only the built-in `GITHUB_TOKEN` is used, with no PAT or repository secret.
- Enable **tests** and **Fork upstream sync**. API-created PRs do not start ordinary
  PR workflows, so the synchronizer explicitly dispatches the complete test suite.
- Disable the inherited **Sync upstream** engine-pin workflow. The synchronizer
  also disables it when registered. This fork follows the engine version chosen
  by `LNPANDY/NX2Apple`, not a separate `seedds/nxnative` update track.

To start a run, use Actions, Fork upstream sync, Run workflow, on `nikey/custom`.
The workflow always checks out the trusted custom branch, including on
`workflow_run` events, and never executes automation from the candidate branch.

## Local work

Commit personal changes on feature branches and target `nikey/custom` in their PRs.
After synchronization, fetch `origin` and integrate `origin/nikey/custom` into the
local custom branch when its work is ready. Remote synchronization never changes
uncommitted files on this Mac. Do not reset or clean a working tree for updates.

Validation of the automation:

```sh
python3 -m unittest discover -s .github/scripts/tests -p test_fork_sync.py -v
```
