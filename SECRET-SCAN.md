# Shared secret scan

One workflow, `.github/workflows/secret-scan-required.yml`, checks every pull request for passwords, keys and tokens. An organization ruleset makes it required, so repositories need no copy of their own.

**Merging this file turns nothing on in other repositories.** Until the ruleset exists, the scan runs only on pull requests in this repository.

## What it checks

- Every commit a pull request adds, including lines later removed and changes made only in a merge commit.
- It does not re-check history already on the base branch. Clean that up separately. One exception: settling a merge conflict in a file git takes for binary can report a value that was already on the base branch.
- Rules are gitleaks' defaults, the same for every repository. A repository's own custom rules are not used.
- Exceptions come from the base branch, so a pull request cannot approve its own finding.
- Findings are printed as `commit:file:rule:line`, never the value.

It does not read commit messages, pull request text, files inside archives, or text saved as UTF-16. Gitleaks' defaults also skip some files by name, such as images, PDFs, Office documents, lock files and `node_modules`.

It compares a pull request with its base branch at the time it runs. In this repository, changing the base branch starts a new scan. Through the ruleset it may not, and the result from the old base branch can still count as a pass. If you change a pull request's base branch, push again before merging. This matters most when the ruleset covers more than one branch.

## The setting to turn on

An organization owner does this once.

1. Organization **Settings**, then **Repository**, then **Rulesets**, then **New branch ruleset**.
2. Name: `Secret scan`. Enforcement status: **Evaluate**. This reports results and blocks nothing.
3. Target repositories: start with one or two. Target branches: the default branch, plus any other branch that is deployed.
4. Select **Require workflows to pass before merging**. Choose the `.github` repository, the `main` branch, and `.github/workflows/secret-scan-required.yml`.
5. Create it. Check one ordinary pull request that passes, and one with a made-up key that fails.
6. Add the other repositories. Change the status to **Active** when the results look right.

Before making it Active:

- **It blocks direct pushes to the target branches.** Every change has to arrive by pull request, so check whether any bot or person pushes directly.
- Pull requests that were already open may need a new push before the scan runs.

To undo it, set the status to **Disabled**.

## When it reports something

- **Real secret:** replace it first, because it is already in the repository. Then rebuild the branch without that commit.
- **Not a secret,** such as made-up test data: if you can, change the test data in the commit that added it. A later commit that removes it still fails. Otherwise add the printed line to `.gitleaksignore` on the base branch, in its own reviewed pull request, then run the scan again. An exception covers one line in one commit, so rebasing the branch needs a new one. A merge queue that squashes or rebases makes a new commit each time, so an exception can't pass one: there, change the test data in the commit that added it. After a merge conflict the printed path can start with `b/`; keep that in the exception.
