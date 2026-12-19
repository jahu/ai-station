# Release branch policy

`develop` is the integration branch. Feature/fix pull requests receive full diff
review and successful validation, then use squash merge. Hosted Actions are
currently manual; equivalent successful local checks are required. Actual test
failures are not waived.

## Who can release

On 2026-12-19 @jahu authorized Codex to use the owner's local `gh` session to
approve and merge **verified internal** release PRs to `master`. The delegation
covers only work by @jahu and Codex acting for @jahu. Any external, mixed or
uncertain contribution requires personal review by @jahu before integration
and a personal release review and merge. The [contributor agreement](../CONTRIBUTING.md)
is still required. Credentials alone establish no permission.

Never push directly to `master` or `main`, bypass protection, rewrite published
history or move a release tag. The workflow never receives owner credentials.

## GitHub enforcement

The owner made the repository public on 2026-10-26. The earlier private/free-plan
restriction no longer applies. **Server-enforced protection is active on master**,
verified through GitHub's branch-protection API:

- Require a pull request with one approving review and code-owner approval.
- [CODEOWNERS](../.github/CODEOWNERS) names only @jahu.
- Dismiss stale approvals after new commits and require resolved review conversations.
- Block force pushes and branch deletion.
- Enforce these requirements for administrators too; no review bypass is configured.

Required hosted status checks remain unset under the existing local-verification
policy. This does not waive actual failed checks. Linear history is not required,
so release promotions can preserve `develop` ancestry with merge commits.

The code-owner requirement checks the account, so a review submitted by Codex
through the owner's session appears under @jahu. Always identify it as delegated.
The author cannot approve their own PR. The bot opens the release PR, and its
identity alone tells us nothing about the origin of the changes.

## Public release information

Before promoting a release, align `website/site.config.json` with the application
version, update the landing page’s “What's new” section and review the root README.
Keep the README an introduction and installation entry point; detailed change
history, qualification logs and model-specific setup belong in the linked docs.
Run `backend/tests/test_public_install_guide.py` and `python3 website/build.py`.
Check the compiled landing and installation pages against the actual GitHub release
asset names before publication. The version regression check refuses a stale
website configuration even when the application packages agree with each other.

Cloudflare Pages publishes the website from `master` after the protected merge.
A published GitHub tag alone does not change the website. Check the public page
and installation links after the Pages deployment. Once the assets are public,
set `published_version` in `website/site.config.json` to the verified release
version to enable direct downloads. Do not move a release tag or
rebuild installers for documentation-only corrections.

## Prepare a release PR

After reviewing and validating `develop`, the owner or an authorized agent using
the owner's CLI session runs:

```bash
gh workflow run ci.yml --ref develop -f operation=release-pr
```

The manual CI workflow defaults to `checks`. The `release-pr` operation runs only the short release job
with GitHub's automatically issued, repository-scoped token: `contents: read` and
`pull-requests: write`. It performs no checkout, code execution from the worktree,
approval, merge, push, tag or deployment, and needs no stored PAT/App secret or
additional account. The owner must enable Actions' **Allow GitHub Actions to
create and approve pull requests** repository setting. The organization
policy must also allow this setting. This workflow only creates PRs and cannot satisfy @jahu's required
code-owner approval.

Only an owner-triggered run on `develop` can prepare the fixed `develop → master`
PR. Repeated runs reuse an existing bot-authored PR; no file differences create
no PR. An existing release PR with another author is reported for owner
resolution, never closed or replaced silently. Release jobs serialize to prevent
duplicate PRs. This operation prepares a proposal; it does not assert that checks
or human review have passed.

## Delegated internal release

1. Record each source PR number and its full feature head SHA from trusted local
   review and passing checks, in merge order. Personally verify the origin of
   all work, including any copied patches. Never infer trust from commit email,
   the bot author or a list supplied by the release PR. Stop for @jahu if any
   evidence is missing, any contributor is external or the scope is uncertain.
2. Review the complete release diff and validate the resulting tree. Check
   branch protection, open conversations, reviews and available CI results.
   Resolve any failure before proceeding. Record both reviewed branch tips.
3. From a trusted local copy run the following read-only check immediately
   before approval and repeat it immediately before merging. Repeat the
   `--reviewed` pair once per source PR in order.

   ```bash
   python3 scripts/check_release_provenance.py "$release" "$master_sha" "$develop_sha" \
     --reviewed "$source_pr" "$reviewed_feature_sha"
   ```

   It checks the fixed repository, account IDs, branches, signed squash commits,
   source history and tree equality. Unknown identities, co-authors, forks,
   non-linear or truncated histories and API failures require owner review.
   A successful check alone cannot establish who wrote a patch.
4. Submit a review pinned to `commit_id=$develop_sha` via the GitHub reviews API.
   Start the body with **Delegated review by Codex acting for @jahu**. Include
   the source PRs, reviewed SHA and validation results. Never claim human review.
5. Confirm the approval, current checks and branch tips. After repeating step 3,
   use `gh pr merge "$release" --merge --match-head-commit "$develop_sha"`.
   Stop if either tip changes and start a fresh review. Never use an admin override
   or leave an unattended merge queued. Verify the resulting tree and deployment.

See [workflow token authentication](https://docs.github.com/en/actions/tutorials/authenticate-with-github_token).

See GitHub's [protected branch documentation](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches).
