"""Read-only check of the reviewed internal PRs in a Localune release."""

import argparse
import json
import re
import subprocess
import sys

# Stable GitHub IDs for localune/localune, jahu, github-actions[bot] and web-flow.
REPO = 1383571728
OWNER = 7642643
BOT = 41898282
WEB_FLOW = 19864447


def fetch(path):
    return json.loads(subprocess.check_output(["gh", "api", f"repos/localune/localune/{path}"]))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def check_pr(pr, number, base, author):
    require(pr["number"] == number and pr["user"]["id"] == author, f"Unexpected author or PR #{number}")
    require(pr["base"]["ref"] == base, f"Unexpected base for #{number}")
    for side in ("base", "head"):
        require(pr[side]["repo"]["id"] == REPO, f"Foreign repository in #{number}")


def check_commit(commit, previous, committer):
    require(
        commit["author"]["id"] == OWNER and commit["committer"]["id"] == committer,
        "Unknown or external author or committer",
    )
    require([p["sha"] for p in commit["parents"]] == [previous], "Unexpected parent or merge")
    require(
        not re.search(r"^\s*co-authored-by\s*:", commit["commit"]["message"], re.I | re.M),
        "Co-author requires owner review",
    )


def commits(pr, get):
    rows = get(f"pulls/{pr['number']}/commits?per_page=100")
    require(0 < len(rows) == pr["commits"] <= 100, "Missing or truncated commit list")
    return rows


def verify(number, base, head, reviewed, get=fetch):
    """Reviewed is an ordered list of (source PR number, trusted feature head)."""
    require(
        all(re.fullmatch("[0-9a-f]{40}", sha) for sha in [base, head, *(s for _, s in reviewed)]),
        "Full commit IDs required",
    )
    protection = get("branches/master/protection")
    reviews = protection["required_pull_request_reviews"]
    require(
        protection["enforce_admins"]["enabled"]
        and not protection["allow_force_pushes"]["enabled"]
        and not protection["allow_deletions"]["enabled"]
        and protection["required_conversation_resolution"]["enabled"]
        and reviews["dismiss_stale_reviews"]
        and reviews["require_code_owner_reviews"]
        and reviews["required_approving_review_count"] >= 1,
        "Expected master protection is missing",
    )
    release = get(f"pulls/{number}")
    check_pr(release, number, "master", BOT)
    require(
        release["state"] == "open" and not release["draft"] and release["head"]["ref"] == "develop",
        "Expected an open develop promotion",
    )
    require(release["base"]["sha"] == base and release["head"]["sha"] == head, "Release changed")
    changes = commits(release, get)
    require(len(changes) == len(reviewed), "Unaccounted changes")
    previous = changes[0]["parents"][0]["sha"]
    master = get(f"commits/{base}")
    require(
        previous == base or previous in {p["sha"] for p in master["parents"]},
        "Unexpected starting point for develop",
    )
    require(
        get(f"commits/{previous}")["commit"]["tree"] == master["commit"]["tree"],
        "Initial develop tree differs from master",
    )
    for squash, (source, trusted) in zip(changes, reviewed, strict=True):
        check_commit(squash, previous, WEB_FLOW)
        require(squash["commit"]["verification"]["verified"] is True, "Unverified squash")
        pr = get(f"pulls/{source}")
        check_pr(pr, source, "develop", OWNER)
        require(
            pr["merged"] and pr["merged_by"]["id"] == OWNER and pr["merge_commit_sha"] == squash["sha"],
            f"Unrecognized merge for #{source}",
        )
        require(pr["base"]["sha"] == previous and pr["head"]["sha"] == trusted, f"Source #{source} changed")
        chain = commits(pr, get)
        for commit in chain:
            check_commit(commit, previous, OWNER)
            previous = commit["sha"]
        require(
            previous == trusted and chain[-1]["commit"]["tree"] == squash["commit"]["tree"],
            f"Content differs from review of #{source}",
        )
        previous = squash["sha"]
    require(
        previous == head and get("commits/master")["sha"] == base and get("commits/develop")["sha"] == head,
        "Branch tips changed",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=int)
    parser.add_argument("master_sha")
    parser.add_argument("develop_sha")
    parser.add_argument("--reviewed", nargs=2, action="append", required=True, metavar=("PR", "FEATURE_SHA"))
    args = parser.parse_args()
    try:
        verify(args.release, args.master_sha, args.develop_sha, [(int(n), sha) for n, sha in args.reviewed])
    except (ValueError, KeyError, TypeError, IndexError, subprocess.CalledProcessError) as error:
        sys.exit(f"Manual owner review required. {error}")
    print(
        f"Internal PR chain verified for #{args.release} at {args.develop_sha}. No review or merge submitted."
    )


if __name__ == "__main__":
    main()
