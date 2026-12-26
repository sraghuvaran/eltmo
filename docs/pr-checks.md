# Pull request checks (slim CI)

Eltmo checks pull requests into an environment's branch, by default **Production's** (the
Staging to Production promote pull request). It does not use GitHub Actions.

For each pull request it builds only what changed (`dbt build --select +state:modified+`) into a
temporary schema (`dbt_ci_pr_<n>`) on the environment's connection, runs the tests, works out the
impact (downstream models, exposures, dashboards, reports, breaking changes, contract changes), diffs the
data against the environment, and runs the SQL style check. The result is posted as the
`Eltmo CI (<project>)` commit status and one pull request comment. The Deploy page shows it next
to the waiting pull request.

* **Which pull requests:** PR checks > Settings > "Check pull requests into" (Production by default;
  tick Staging to check Dev to Staging too). A pull request is compared with the environment whose
  branch it goes into.
* **How they start:** Eltmo looks at open pull requests every minute (`ELTMO_CI_POLL_SECONDS`,
  0 turns it off), so no public URL is needed. The optional GitHub webhook makes it instant.
* **Blocking a merge:** add `Eltmo CI (<project>)` to the branch's required status checks in the
  GitHub ruleset. Breaking changes to public or contracted models also need a project admin's
  approval in Eltmo before the status turns green.
* Schemas and checkouts are removed when the pull request closes.
