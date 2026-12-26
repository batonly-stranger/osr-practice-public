#!/usr/bin/env python3
"""R8 (#1972), reworked by R36 (#2067) for the ONE public repo: the check, designed to be
required (not yet: see docs/dev/osr-r8-landing.md 5a), that guards the way into develop for an outside pull request (design:
docs/dev/osr-r0-two-repos.md 6.4 and section 3 fact 5; R8's note:
docs/dev/osr-r8-landing.md; the one-repo plan: one-repo-cutover-replan.md).

Run by the job `landing gate` of ci.yml on every pull request of the public repo:

    python3 -I scripts/ci/landing_gate.py --repo OWNER/NAME --pr N --head SHA --head-ref REF

(GITHUB_TOKEN in the environment, read only; `--data FILE` reads a JSON file
instead of GitHub, for the tests.) Standard library only, Python 3.9 or later.

What it decides. A pull request is a LANDING when it comes from a FORK (its head
repo is not the repo it is sent to, or that cannot be told: a deleted fork), or one
of its commits carries a `Landed-From: <repo>#<n> @ <40-char head id>` trailer, or
its branch starts with `landing/`, or it has the label `landing`. A fork pull request
is a landing WHATEVER its branch name, label or commit text say: a stranger can name
a branch `feature/x` or leave off every label (R36, security finding 1). Any other
pull request (a branch of this repo) passes at once (the gate is about outside
changes, not our own). A pull request of this repo whose branch is an integration
branch (`merge-train/N`, `feature/...`) passes too: what it carries was gated on the
pull request it came in with; that early pass is NEVER given to a fork. A landing
passes only when ALL of:

  1. shape (not for a fork pull request: it is merged as it stands, by a maintainer,
     and a stranger's commit text is not read at all): exactly one commit, with
     exactly one well-formed trailer naming the public repo, a title that points at
     no workshop number (note 7);
  2. Randy's verdict: a comment by a reviewer login whose first line is
     `<this pull request's head id> READY` and whose last line signs him
     (`-- Randy, the reviewer bot ...`), i.e. a verdict on THIS head, not an earlier one;
  3. Sam's approval: a review APPROVED by an approver login ON THIS HEAD (its
     commit id), whose text holds the line `LANDING APPROVED: <repo>#<n> @ <outside head id>`
     naming exactly the head in the trailer (for a fork pull request: `<this repo>#<this
     pull request's number> @ <its head id>`), and it is that login's latest review;
  4. a change in a sensitive folder (docs/dev/osr-review-load.md section 2) also
     needs the line `SECURITY: READY` in Randy's comment;
  5. a change that touches a PART (tests, the choice of machines, the scripts for
     our machines) also needs, per part, `SECURITY: READY for <part>` in Randy's
     comment and `APPROVE PART: <part>` in Sam's review;
  6. the contributor agreement (R19, #1983; docs/dev/osr-r19-cla.md): the OUTSIDE
     head named in the trailer (for a fork pull request: its own head) carries a commit status `license/cla` = success on
     the public repo, set by our own contributor agreement App (R31, #2036; its bot login is in cla_status_creators; the status
     is read through the API, public, read only; a stranger cannot set one). No
     such status, a pending or failed one, or one set by another account is
     NO_CLA; a status that cannot be read is an error (red), never a pass.

Only comments and reviews of the listed logins are read: the pull request's
text, its commit messages and anyone else's comment never count (R6 part three).
Missing or unreadable data is a refusal, never a pass.

Exit codes: 0 pass; 1 refused (each reason is a named code on its own line,
`REFUSED <CODE>: <plain words>`); 2 error (bad input, GitHub unreachable): the
check is red, which is also a refusal.
"""

import argparse
import fnmatch
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SETTINGS = HERE / "landing-gate.json"

TRAILER_ANY = re.compile(r"(?mi)^[ \t]*Landed-From[ \t]*:")
TRAILER = re.compile(r"(?m)^Landed-From:[ \t]+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)#([1-9][0-9]{0,8})[ \t]+@[ \t]+([0-9a-f]{40})[ \t]*\r?$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
MAX_PAGES = 30

# The sensitive folders (docs/dev/osr-review-load.md section 2; GOVERNANCE.md, CONTRIBUTING.md).
SENSITIVE = ("crates/batonly-core/", "docs/protocol/", "docs/security/", "crates/batonly-update/",
             ".github/workflows/release.yml", ".github/workflows/publish-update.yml", ".github/workflows/friend-page-release.yml",
             ".github/workflows/friend-terms-release.yml", "scripts/release/", "GOVERNANCE.md", "CONTRIBUTING.md",
             # R36: the gate itself, the merge gate and the owners' file: a change to what judges a pull request
             ".github/workflows/ci.yml", ".github/workflows/landing-gate.yml", ".github/CODEOWNERS", "scripts/ci/landing_gate.py", "scripts/ci/landing-gate.json",
             # the publish scan's allow list decides what the scan lets through (one exact file; the scan's other files are not listed)
             "scripts/publish-scan/allow.txt",
             # the cut: the accept list of the cross-reference check and the builder decide what reaches the public tree (exact files)
             "scripts/publish-scan/xref-accept.txt", "scripts/publish-scan/build_candidate_tree.py")

# The parts (fact 5 of R0 section 3). A path matches a part by glob; anything under
# .github/ counts as "machines" (a workflow chooses its machine with `runs-on`).
TEST_GLOBS = ("test-*.sh", "test_*.sh", "test-*.js", "*_test.rs", "*/tests.rs", "*.spec.mjs", "*.test.mjs", "*/tests/*", "tests/*", "*/test/*", "*/testdata/*", "*/fixtures/*", "*/__tests__/*", "*/e2e/*",
              "*/test_*.py", "test_*.py", "*/test-*.sh", "*/test-*.js", "*/test_*.sh", "*/*_test.py", "*/*_test.go",
              "*.test.ts", "*.test.tsx", "*.test.js", "*.spec.ts", "*.spec.tsx", "*.spec.js", "*_live.rs", "*/conftest.py")
RUST_TEST_MARKERS = re.compile(r"#\[(cfg\(test\)|test|tokio::test|rstest)[\]\(]|^\s*mod tests\b", re.M)
MACHINE_GLOBS = (".github/*",)
SCRIPT_SUFFIXES = (".yml", ".yaml", ".sh", ".ps1", ".py", ".json", ".toml", ".js")
RUNNER_WORDS = re.compile(r"(?i)\bruns-on\b|\bBATONLY_[A-Z0-9_]*RUNNER\b|\bself-hosted\b")
MACHINE_SCRIPT_PREFIXES = ("scripts/ci/", "scripts/deploy/", "scripts/live-test/", "scripts/openclaw-it/", "scripts/ops/",
                           "scripts/sync/", "scripts/publish-scan/", "scripts/release/", "scripts/hermes-live-test.sh")
PARTS = ("tests", "machine-choice", "machine-scripts")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """The token goes to api.github.com only: a redirect is an error, never followed with the Authorization header."""

    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


class Err(Exception):
    pass


def load_settings(path=SETTINGS):
    try:
        s = json.loads(Path(path).read_text(encoding="utf-8"))
        for k in ("public_repo", "reviewer_logins", "approver_logins", "integration_heads", "landing_head_prefix", "landing_label", "cla_status_context", "cla_status_creators"):
            s[k]
        if not s["reviewer_logins"] or not s["approver_logins"] or not s["cla_status_creators"] or not s["cla_status_context"]:
            raise ValueError("no login")
        for r in s["integration_heads"]:
            re.compile(r)
        return s
    except (OSError, ValueError, KeyError, TypeError, re.error) as e:
        raise Err(f"settings {path}: {type(e).__name__}: {e}")


# ---------------------------------------------------------------- what a pull request touches

def parts_of(files):
    """-> (set of parts touched, set of sensitive folders touched). `files`: the API's
    list (filename, previous_filename, status, patch). A rename or a removal counts for
    both names; a .rs file without its patch (too large) counts as touching tests."""
    parts, sens = set(), set()
    for f in files:
        names = [f.get("filename", "")]
        if f.get("previous_filename"):
            names.append(f["previous_filename"])
        patch = f.get("patch")
        for name in names:
            if not isinstance(name, str) or not name:
                raise Err("a changed file without a name")
            low = name
            if any(fnmatch.fnmatchcase(low, g) for g in TEST_GLOBS) or low.startswith("tests/"):
                parts.add("tests")
            if low.endswith(".rs"):
                if patch is None or RUST_TEST_MARKERS.search(patch):
                    parts.add("tests")
            if any(fnmatch.fnmatchcase(low, g) for g in MACHINE_GLOBS):
                parts.add("machine-choice")
            elif low.endswith(SCRIPT_SUFFIXES) and (patch is None or RUNNER_WORDS.search(patch)):
                parts.add("machine-choice")  # a script that names a runner variable, or one we cannot read
            if any(low.startswith(p) for p in MACHINE_SCRIPT_PREFIXES):
                parts.add("machine-scripts")
            for p in SENSITIVE:
                if low == p or (p.endswith("/") and low.startswith(p)):
                    sens.add(p)
    return parts, sens


# ---------------------------------------------------------------- the data

def check_api_url(url):
    if not re.fullmatch(r"https://api\.github\.com|http://(127\.0\.0\.1|localhost)(:[0-9]{2,5})?", url.rstrip("/")):
        raise Err("api url must be https://api.github.com (or a loopback stand-in for tests)")
    return url.rstrip("/")


def fetch_all(api, token, path):
    out = []
    for page in range(1, MAX_PAGES + 1):
        req = urllib.request.Request(f"{api}{path}{'&' if '?' in path else '?'}per_page=100&page={page}",
                                     headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "batonly-landing-gate"})
        try:
            with OPENER.open(req, timeout=30) as r:
                batch = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise Err(f"GitHub answered {e.code} to GET {path}")
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise Err(f"cannot read {path}: {type(e).__name__}")
        if not isinstance(batch, list):
            raise Err(f"GET {path} did not give a list")
        out += batch
        if len(batch) < 100:
            return out
    raise Err(f"GET {path}: more than {MAX_PAGES * 100} items: refused to guess")


def fetch_data(repo, pr, api_url, token):
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", repo):
        raise Err("--repo must be owner/name")
    if not token:
        raise Err("no token: the gate cannot read the pull request, and does not guess")
    api = check_api_url(api_url)
    base = f"/repos/{repo}"
    req = urllib.request.Request(f"{api}{base}/pulls/{pr}", headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                                                                       "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "batonly-landing-gate"})
    try:
        with OPENER.open(req, timeout=30) as r:
            prd = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Err(f"cannot read the pull request: {type(e).__name__}")
    return {"repo": repo, "pr": prd, "commits": fetch_all(api, token, f"{base}/pulls/{pr}/commits"), "files": fetch_all(api, token, f"{base}/pulls/{pr}/files"),
            "reviews": fetch_all(api, token, f"{base}/pulls/{pr}/reviews"), "comments": fetch_all(api, token, f"{base}/issues/{pr}/comments")}


def fetch_cla_statuses(public_repo, sha, api_url, token):
    """The commit statuses of the OUTSIDE head on the public repo (newest first), read only.
    Public data: it needs no secret of the public repo, and nothing is written anywhere."""
    if not token:
        raise Err("no token: the gate cannot read the signature status, and does not guess")
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", public_repo) or not HEX40.match(sha):
        raise Err("the public repo or the outside head id is malformed")
    return fetch_all(check_api_url(api_url), token, f"/repos/{public_repo}/commits/{sha}/statuses")


def cla_signed(s, statuses):
    """True when the newest status of the CLA context is `success` and was set by a listed account."""
    if not isinstance(statuses, list):
        raise Err("the signature statuses are not a list")
    creators = {x.lower() for x in s["cla_status_creators"]}
    for st in statuses:  # newest first: only the newest of the context counts (a later failure voids an earlier success)
        if not isinstance(st, dict):
            raise Err("a signature status that is not an object")
        if st.get("context") == s["cla_status_context"]:
            return st.get("state") == "success" and (login_of({"user": st.get("creator")}) or "").lower() in creators
    return False


# ---------------------------------------------------------------- the decision

def login_of(x):
    u = x.get("user") if isinstance(x, dict) else None
    return (u or {}).get("login", "") if isinstance(u, dict) else ""


def lines_of(text):
    return [ln.rstrip("\r") for ln in (text or "").split("\n")]


def repo_names(data):
    """-> (the repo the pull request is sent to, the repo its head branch lives in), lower case; '' where unknown.
    The first is what the gate was asked about (`data["repo"]`, set by fetch_data) or else the base repo of the pull request."""
    pr = data["pr"]
    base = ((pr.get("base") or {}).get("repo") or {}).get("full_name") or ""
    head = ((pr.get("head") or {}).get("repo") or {}).get("full_name") or ""
    own = data.get("repo") or base
    return str(own).lower(), str(head).lower()


def is_fork(data):
    """True unless the head branch is positively in the repo the pull request is sent to. A deleted fork
    (head.repo null), a missing name or a different repo are all a fork: the gate never guesses for the stranger."""
    own, head = repo_names(data)
    return not own or not head or own != head


def is_landing(s, data, head_ref):
    if is_fork(data):
        return True
    msgs = [(c.get("commit") or {}).get("message", "") for c in data["commits"]]
    labels = [(l or {}).get("name", "") for l in (data["pr"].get("labels") or [])]
    return (any(TRAILER_ANY.search(m) for m in msgs) or (head_ref or "").startswith(s["landing_head_prefix"])
            or s["landing_label"] in labels)


def decide(s, data, head, head_ref, cla_reader=None):
    """-> list of (CODE, words); empty = pass. Raises Err on data that cannot be trusted.
    The signature statuses come from data["cla"] (tests) or from `cla_reader(public_repo, outside_head)`."""
    for k in ("pr", "commits", "files", "reviews", "comments"):
        if k not in data:
            raise Err(f"the data has no {k}")
    pr_head = ((data["pr"].get("head") or {}).get("sha") or "")
    if not HEX40.match(head) or pr_head != head:
        raise Err("the head id given and the pull request's head differ (a newer push?): run the check again")
    if not is_landing(s, data, head_ref):
        return []
    fork = is_fork(data)
    labels = [(l or {}).get("name", "") for l in (data["pr"].get("labels") or [])]
    if (not fork and not (head_ref or "").startswith(s["landing_head_prefix"]) and s["landing_label"] not in labels
            and any(re.match(r, head_ref or "") for r in s["integration_heads"])):
        return []  # an integration branch OF THIS REPO: what it carries was gated on its own pull request (never for a fork)
    if len(data["commits"]) >= 250 or len(data["files"]) >= 3000:  # (an integration branch passed above: trains are large)
        raise Err("GitHub's list of commits or files is at its cap: the gate cannot see all of it, and does not guess")
    out = []
    commits = data["commits"]
    out_head = None
    cla_repo = s["public_repo"]
    if fork:
        # A fork pull request IS the outside change: it is merged as it stands. Its head id is the outside head, its
        # number the one in the approval line; the stranger's commit text, trailer and title are never read.
        number = data["pr"].get("number")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise Err("the pull request has no number: the gate does not guess")
        out_head = head
        # the repo the pull request is sent to (the one the job runs in), not the settings' name: they agree on the real
        # repo, and on a practice repo the job's own repo is the one that is true
        own_name = data.get("repo") or ((data["pr"].get("base") or {}).get("repo") or {}).get("full_name") or s["public_repo"]
        cla_repo = own_name
        ref = f"{own_name}#{number} @ {out_head}"
    else:
        if len(commits) != 1:
            out.append(("ONE_COMMIT", f"a landing is exactly one commit; this pull request has {len(commits)}"))
        msg = (commits[0].get("commit") or {}).get("message", "") if commits else ""
        found = TRAILER_ANY.findall(msg)
        m = TRAILER.search(msg)
        if len(found) != 1 or not m:
            out.append(("TRAILER", "the commit needs exactly one line `Landed-From: <owner>/<repo>#<n> @ <40-character head id>`"))
        elif m.group(1).lower() != s["public_repo"].lower():
            out.append(("TRAILER_REPO", f"the trailer names {m.group(1)}, not the public repo {s['public_repo']}"))
        else:
            out_head = m.group(3)
            ref = f"{m.group(1)}#{m.group(2)} @ {out_head}"
        title = msg.split("\n", 1)[0]
        if re.search(r"#[0-9]+", title) or title.startswith("Merge"):
            out.append(("TITLE", "the title points at a number or is a merge title (note 7): write `workshop 1234` or no number"))

    parts, sens = parts_of(data["files"])
    if out_head is not None:
        if "cla" in data:
            statuses = data["cla"]
        elif cla_reader is not None:
            statuses = cla_reader(cla_repo, out_head)
        else:
            raise Err("the data has no signature statuses (cla): the gate does not guess")
        if not cla_signed(s, statuses):
            out.append(("NO_CLA", "the outside pull request has no signature on record: the author has not signed the contributor agreement through the agreement App "
                                  f"(no `{s['cla_status_context']}` = success on {out_head[:12]}); a pull request without a signature cannot land"))
    # Randy: the latest verdict comment of a reviewer login that names this head
    reviewers = {x.lower() for x in s["reviewer_logins"]}
    verdicts = [c for c in data["comments"] if login_of(c).lower() in reviewers
                and (lines_of(c.get("body"))[0:1] or [""])[0].startswith(head + " ")]
    randy = verdicts[-1] if verdicts else None
    rl = lines_of(randy.get("body")) if randy else []
    if not randy or rl[0].strip() != head + " READY":
        out.append(("NO_VERDICT", "no verdict `<this head> READY` by the reviewer on this exact head (a verdict on an earlier head does not carry over)"))
    elif not any(ln.startswith("-- Randy, the reviewer bot") for ln in rl[-3:]):
        out.append(("UNSIGNED_VERDICT", "the reviewer's verdict on this head is not signed `-- Randy, the reviewer bot ...`"))
    elif sens and "SECURITY: READY" not in [ln.strip() for ln in rl]:
        out.append(("NO_SECURITY", "the change touches a sensitive folder (" + ", ".join(sorted(sens)) + ") and the verdict has no line `SECURITY: READY`"))
    for part in sorted(parts):
        if not randy or f"SECURITY: READY for {part}" not in [ln.strip() for ln in rl]:
            out.append(("NO_SECURITY_PART", f"the change touches the part `{part}` and the verdict has no line `SECURITY: READY for {part}`"))
    # Sam: his latest review, on this head, APPROVED
    approvers = {x.lower() for x in s["approver_logins"]}
    sam = [r for r in data["reviews"] if login_of(r).lower() in approvers]
    last = sam[-1] if sam else None
    if not last or last.get("state") != "APPROVED":
        out.append(("NO_APPROVAL", "no approval by Sam (his latest review must be an approval)"))
    elif last.get("commit_id") != head:
        out.append(("STALE_APPROVAL", "Sam's approval is on an earlier head: it does not carry over to a new push"))
    else:
        body = [ln.strip() for ln in lines_of(last.get("body"))]
        if out_head is None or f"LANDING APPROVED: {ref}" not in body:
            out.append(("APPROVAL_NOT_FOR_HEAD", "Sam's approval does not name the outside head: it needs the line `LANDING APPROVED: <repo>#<n> @ <outside head id>` exactly as in the trailer"))
        for part in sorted(parts):
            if f"APPROVE PART: {part}" not in body:
                out.append(("NO_PART_APPROVAL", f"the change touches the part `{part}` and Sam's approval has no line `APPROVE PART: {part}`"))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--repo")
    ap.add_argument("--pr", type=int)
    ap.add_argument("--head", required=True)
    ap.add_argument("--head-ref", default="")
    ap.add_argument("--data", help="read this JSON file instead of GitHub (tests)")
    ap.add_argument("--settings", default=str(SETTINGS))
    ap.add_argument("--api-url", default=os.environ.get("GITHUB_API_URL", "https://api.github.com"))
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    try:
        s = load_settings(a.settings)
        if a.data:
            data = json.loads(Path(a.data).read_text(encoding="utf-8"))
        else:
            if not a.repo or not a.pr:
                raise Err("--repo and --pr are needed")
            data = fetch_data(a.repo, a.pr, a.api_url, os.environ.get("GITHUB_TOKEN", ""))
        api = a.api_url
        token = os.environ.get("GITHUB_TOKEN", "")
        refusals = decide(s, data, a.head, a.head_ref, lambda repo, sha: fetch_cla_statuses(repo, sha, api, token))
    except Err as e:
        print("ERROR: " + str(e), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as e:
        print(f"ERROR: the data could not be read ({type(e).__name__}): the gate does not guess", file=sys.stderr)
        return 2
    if refusals:
        for code, words in refusals:
            plain = re.sub(r"[\x00-\x1f\x7f]", " ", words)
            print(f"REFUSED {code}: {plain}")
        return 1
    print("landing gate: pass (a branch of this repo that is not a landing, an integration branch of this repo, or every verdict and approval is on this head)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
