"""Offline GitHub snapshots for the read-only release policy check."""

import check_release_provenance as policy
import pytest

BASE, START, FEATURE, HEAD = [c * 40 for c in "abcd"]


def commit(sha, parent, committer):
    return {
        "sha": sha,
        "author": {"id": policy.OWNER},
        "committer": {"id": committer},
        "parents": [{"sha": parent}],
        "commit": {"message": "Internal work", "verification": {"verified": True}, "tree": {"sha": "e" * 40}},
    }


def pr(number, author, base, head, start, end):
    return {
        "number": number,
        "user": {"id": author},
        "commits": 1,
        "base": {"ref": base, "sha": start, "repo": {"id": policy.REPO}},
        "head": {"ref": head, "sha": end, "repo": {"id": policy.REPO}},
    }


@pytest.fixture
def snapshot():
    return {
        "branches/master/protection": {
            "enforce_admins": {"enabled": True},
            "allow_deletions": {"enabled": False},
            "allow_force_pushes": {"enabled": False},
            "required_conversation_resolution": {"enabled": True},
            "required_pull_request_reviews": {
                "dismiss_stale_reviews": True,
                "require_code_owner_reviews": True,
                "required_approving_review_count": 1,
            },
        },
        "pulls/2": dict(pr(2, policy.BOT, "master", "develop", BASE, HEAD), state="open", draft=False),
        "pulls/1": dict(
            pr(1, policy.OWNER, "develop", "feature", START, FEATURE),
            merged=True,
            merged_by={"id": policy.OWNER},
            merge_commit_sha=HEAD,
        ),
        "pulls/2/commits?per_page=100": [commit(HEAD, START, policy.WEB_FLOW)],
        "pulls/1/commits?per_page=100": [commit(FEATURE, START, policy.OWNER)],
        "commits/master": {"sha": BASE},
        "commits/develop": {"sha": HEAD},
        f"commits/{BASE}": {"parents": [{"sha": START}], "commit": {"tree": {"sha": "f" * 40}}},
        f"commits/{START}": {"commit": {"tree": {"sha": "f" * 40}}},
    }


def test_internal_promotion(snapshot):
    policy.verify(2, BASE, HEAD, [(1, FEATURE)], snapshot.__getitem__)


def test_multiple_reviewed_prs_must_form_one_chain(snapshot):
    middle, first = "1" * 40, "2" * 40
    snapshot["pulls/2"]["commits"] = 2
    snapshot["pulls/3"] = dict(
        pr(3, policy.OWNER, "develop", "earlier", START, first),
        merged=True,
        merged_by={"id": policy.OWNER},
        merge_commit_sha=middle,
    )
    snapshot["pulls/3/commits?per_page=100"] = [commit(first, START, policy.OWNER)]
    snapshot["pulls/2/commits?per_page=100"] = [
        commit(middle, START, policy.WEB_FLOW),
        commit(HEAD, middle, policy.WEB_FLOW),
    ]
    snapshot["pulls/1"]["base"]["sha"] = middle
    snapshot["pulls/1/commits?per_page=100"] = [commit(FEATURE, middle, policy.OWNER)]
    policy.verify(2, BASE, HEAD, [(3, first), (1, FEATURE)], snapshot.__getitem__)
    with pytest.raises(ValueError):
        policy.verify(2, BASE, HEAD, [(1, FEATURE)], snapshot.__getitem__)
    snapshot["pulls/3"]["user"]["id"] = 1
    with pytest.raises(ValueError):
        policy.verify(2, BASE, HEAD, [(3, first), (1, FEATURE)], snapshot.__getitem__)


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        (("branches/master/protection", "enforce_admins", "enabled"), False),
        (("pulls/2", "head", "ref"), "other"),
        (("pulls/2", "user", "id"), policy.OWNER),
        (("pulls/2", "commits"), 2),
        (("pulls/2", "draft"), True),
        (("pulls/1", "user", "id"), 1),
        (("pulls/1", "head", "repo", "id"), 1),
        (("pulls/1", "head", "sha"), HEAD),
        (("pulls/1", "merged_by", "id"), 1),
        (("pulls/1", "merge_commit_sha"), BASE),
        (("pulls/1/commits?per_page=100", 0, "committer", "id"), 1),
        (("pulls/1/commits?per_page=100", 0, "author"), None),
        (("pulls/1/commits?per_page=100", 0, "parents"), [{"sha": START}, {"sha": BASE}]),
        (("pulls/1/commits?per_page=100", 0, "commit", "message"), "Subject\n\n Co-Authored-By: Other"),
        (("pulls/2/commits?per_page=100", 0, "commit", "tree", "sha"), BASE),
        (("pulls/2/commits?per_page=100", 0, "commit", "verification", "verified"), False),
        ((f"commits/{BASE}", "parents"), []),
        ((f"commits/{START}", "commit", "tree", "sha"), HEAD),
        (("commits/master", "sha"), START),
        (("commits/develop", "sha"), BASE),
    ],
)
def test_untrusted_or_changed_input_stops_review(snapshot, path, replacement):
    row = snapshot
    for key in path[:-1]:
        row = row[key]
    row[path[-1]] = replacement
    with pytest.raises((ValueError, TypeError)):
        policy.verify(2, BASE, HEAD, [(1, FEATURE)], snapshot.__getitem__)


def test_cli_stops_on_api_failure(monkeypatch):
    def offline(argv):
        assert argv[:2] == ["gh", "api"] and len(argv) == 3
        raise policy.subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(policy.subprocess, "check_output", offline)
    monkeypatch.setattr(policy.sys, "argv", ["check", "2", BASE, HEAD, "--reviewed", "1", FEATURE])
    with pytest.raises(SystemExit, match="Manual owner review required"):
        policy.main()
