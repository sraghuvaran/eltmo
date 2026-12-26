# Git and pull request workflow

Day-to-day Git (branches, diffs, commits, push, pull, conflicts) happens on the project's **Git** page.
**Sending work for review and moving it between environments happens on Run > Deploy** ([deploying.md](deploying.md)):
the Git page links there for commit, pull request and promote. Actions are sent to GitHub with the
credentials described in [Connecting to GitHub](#connecting-to-github-without-personal-tokens), so GitHub's
branch protection, required reviews and required checks apply exactly as on github.com.

**GitHub Actions are never triggered by Eltmo.** If your repository has workflows, Eltmo only shows
their check runs on pull requests. Eltmo's own pull request checks ([pr-checks.md](pr-checks.md)) run inside Eltmo.

## Changes tab
Switch/create branches, diff, commit, push, pull, discard one file or **Discard all**, **Stash**
(push, pop, drop) and **Stay up to date**: merge or rebase a base branch into yours. After a
rebase, **Force push safely** (`--force-with-lease`) appears.

Conflicts stop the merge or rebase and show a banner with a per-hunk resolver (keep current,
incoming, both, or edit). The Develop editor shows the same choices above any file with conflict
markers. **Continue** finishes the merge or rebase, **Abort** puts the branch back. Committing is
blocked while conflicts remain.

## Pull requests tab
List open/closed pull requests; open one to see description, files with diffs, conversation,
reviews and **checks** (GitHub Actions check runs plus commit statuses such as Eltmo CI).
From there: approve, request changes, comment, request reviewers, update the branch from its base,
close/reopen, and **merge** (squash, merge commit or rebase, limited to what the repository allows,
optionally deleting the branch). Who may merge into each environment's branch is a setting on the
Environments page (by default developers up to Staging, admins only into Production), on top of whatever GitHub requires.

**New pull request** pushes the branch if needed, defaults the base to the development
environment's branch, and takes title, description, draft flag and reviewers.

## Branches tab
Last commit, merged/protected markers; delete local and/or origin branches. The default branch and
every environment's branch are protected from deletion.

## CI workflow tab
Promoting moved to **Deploy**, which shows what each environment has and opens and merges the pull
request ([deploying.md](deploying.md)). This tab only offers an example `dbt-ci.yml` GitHub Actions
workflow (PR checks plus deploy jobs per environment branch) that you can preview and add to your branch
to commit. It is optional: Eltmo's own PR checks need no Actions.

## Connecting to GitHub without personal tokens

Like Looker, Eltmo can reach a repository with credentials the app owns, so people do not each create a token.
An admin sets this up under **Settings > Connect GitHub**:

* **Deploy key (git push, pull, fetch).** One SSH key pair per repository. Eltmo creates it, shows the public key,
  and you add it on GitHub under the repository's Settings > Deploy keys with "Allow write access". The private
  key is stored encrypted (same key as other secrets). Commits keep the signed-in person's name and email as
  author. GitHub allows a key on one repository only, so each repository gets its own. If a branch ruleset blocks
  direct pushes (for example `prod`), the key is blocked too unless you add deploy keys to the ruleset's bypass list.
* **GitHub App (pull requests, merging, checks, statuses).** "Connect GitHub App" uses GitHub's app manifest flow:
  GitHub shows the App for confirmation, then you choose the repositories to install it on. Each Eltmo install
  creates its own App. Pull requests it opens end with "Opened in Eltmo by <name>". The App key is encrypted on the
  server. Set `ELTMO_PUBLIC_URL` to the address people use, because GitHub redirects the browser back to it.
* **Approvals stay with people.** GitHub counts an approval only from a real account, so reviewers approve on GitHub
  (or in the app with their own connected account). The app reads the review state and enables Merge when GitHub allows it.

Order of use: deploy key (git) and GitHub App (API) first, then a person's own token, then the shared token from
Settings. Teams that do not want an App can use only the deploy key and open pull requests on GitHub. A deploy key
cannot call the API, so it cannot open pull requests by itself.

## API
All under `/api/projects/{id}/git/`: `pulls`, `pulls/{n}` (+ `merge`, `review`, `comment`,
`reviewers`, `state`, `update-branch`), `pr-options`, `pull-request`, `promote/paths`,
`promote/preview`, `promote`, `workflow-template`, `sync`, `compare`, `continue`, `abort`,
`conflict`, `conflict/resolve`, `stash`, `discard-all`, `branch-details`, `branch/delete`.
