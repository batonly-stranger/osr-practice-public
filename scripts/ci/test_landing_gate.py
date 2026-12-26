#!/usr/bin/env python3
"""Tests for scripts/ci/landing_gate.py (R8, #1972; R36, #2067: now in the ONE public repo,
so it is public and every FORK pull request is a landing): the check designed to be
required (not yet live) that refuses an outside change that was not read and approved, and R6 part three
("a test tries to bring in an unapproved pull request and is refused",
docs/dev/osr-r6-stranger-pr.md, "Part three").

No network (a stand-in GitHub on 127.0.0.1 for the reading code), no token.
Run: python3 -I scripts/ci/test_landing_gate.py   (Python 3.9 or later)

Not tried here: the check on a real pull request of the workshop; a review by
Sam on GitHub (the data shapes follow GitHub's documented fields and are not
yet seen live).
"""

import copy
import http.server
import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
import landing_gate as g  # noqa: E402

S = g.load_settings()
HEAD = "1" * 40
OUT = "a" * 40
REPO = "rehatch-ai/batonly-public"
SIGNED = [{"context": "license/cla", "state": "success", "creator": {"login": "batonly-cla[bot]"}}]  # the status our agreement App sets (R19, R31)
TRAILER = f"Landed-From: {REPO}#5 @ {OUT}"


def randy(head=HEAD, security=False, parts=(), signed=True, login="batonly-bot", first=None):
    body = (first or f"{head} READY") + "\nModel: test\n" + ("SECURITY: READY\n" if security else "")
    body += "".join(f"SECURITY: READY for {p}\n" for p in parts)
    body += "\nNone.\n" + ("\n-- Randy, the reviewer bot (worker test)\n" if signed else "")
    return {"user": {"login": login}, "body": body}


def sam(head=HEAD, parts=(), out=OUT, state="APPROVED", login="sammyhuang", extra=""):
    body = f"LANDING APPROVED: {REPO}#5 @ {out}\n" + "".join(f"APPROVE PART: {p}\n" for p in parts) + extra
    return {"user": {"login": login}, "state": state, "commit_id": head, "body": body}


def data(files=(("src/x.rs", "+fn x() {}"),), message="Add x\n\nBy Ann.\n\n" + TRAILER + "\n", comments=None, reviews=None,
         head=HEAD, commits=None, labels=(), body="", n_commits=1, cla=None, head_repo=REPO, number=5):
    """A pull request of THIS repo by default (head_repo=REPO); a fork one with head_repo="stranger/batonly-public" or None (deleted fork)."""
    return {"repo": REPO,
            "pr": {"number": number, "base": {"repo": {"full_name": REPO}}, "head": {"sha": head, "repo": {"full_name": head_repo} if head_repo else None},
                   "labels": [{"name": l} for l in labels], "body": body},
            "commits": commits if commits is not None else [{"commit": {"message": message}} for _ in range(n_commits)],
            "files": [{"filename": f, "patch": p} for f, p in files] if files and isinstance(files[0], tuple) else list(files),
            "comments": [randy()] if comments is None else comments,
            "reviews": [sam()] if reviews is None else reviews,
            "cla": SIGNED if cla is None else cla}


def codes(d, head=HEAD, head_ref="landing/pr-5"):
    return [c for c, _ in g.decide(S, d, head, head_ref)]


class Shape(unittest.TestCase):
    def test_an_ordinary_workshop_pull_request_is_not_a_landing_and_passes(self):
        d = data(message="Fix the pairing race (workshop 1165)\n", comments=[], reviews=[])
        self.assertEqual(codes(d, head_ref="batonly-bot/bob-1"), [])

    def test_a_pull_request_with_every_verdict_and_approval_on_this_head_passes(self):  # the one allowed case
        self.assertEqual(codes(data()), [])

    def test_an_integration_branch_passes_what_it_carries_was_gated_on_its_own_pull_request(self):
        d = data(comments=[], reviews=[])
        for ref in ("merge-train/12", "feature/open-source-readiness"):
            self.assertEqual(codes(d, head_ref=ref), [], ref)
        self.assertNotEqual(codes(d, head_ref="landing/pr-5"), [])  # but not when the branch says it is a landing

    def test_the_label_or_the_branch_makes_a_landing_even_without_the_trailer_and_then_the_trailer_is_missing(self):
        d = data(message="Add x\n", labels=("landing",))
        self.assertIn("TRAILER", codes(d, head_ref="batonly-bot/x"))
        self.assertIn("TRAILER", codes(data(message="Add x\n"), head_ref="landing/pr-9"))

    def test_one_commit_one_trailer_the_public_repo_and_a_title_without_a_number(self):
        self.assertIn("ONE_COMMIT", codes(data(n_commits=2)))
        self.assertIn("TRAILER", codes(data(message="Add\n\n" + TRAILER + "\n" + TRAILER + "\n")))
        self.assertIn("TRAILER", codes(data(message="Add\n\nLanded-From: " + REPO + "#5 @ abc\n")))
        self.assertIn("TRAILER_REPO", codes(data(message="Add\n\nLanded-From: other/repo#5 @ " + OUT + "\n")))
        self.assertIn("TITLE", codes(data(message="Fix #12\n\n" + TRAILER + "\n")))
        self.assertIn("TITLE", codes(data(message="Merge pull request from x\n\n" + TRAILER + "\n")))


class Forks(unittest.TestCase):
    """R36, security finding 1: on a public repo a stranger's fork pull request is a landing whatever its branch
    name, label or text say. Before: `feature/x` or any ordinary name passed."""

    FORK = "stranger/batonly-public"

    def fcodes(self, d, ref="feature/x", head=HEAD):
        return codes(d, head=head, head_ref=ref)

    def fork_ok(self, **kw):
        """A fork pull request carrying every verdict and approval: Randy's verdict on this head, Sam's approval
        naming THIS repo, THIS number and THIS head, the signature on this head."""
        kw.setdefault("message", "A stranger's words\n")
        kw.setdefault("reviews", [sam(out=HEAD)])
        return data(head_repo=self.FORK, **kw)

    def test_a_fork_pull_request_named_like_an_integration_branch_does_not_pass(self):
        d = self.fork_ok(comments=[], reviews=[])
        for ref in ("feature/x", "feature/open-source-readiness", "merge-train/12"):
            self.assertEqual(sorted(self.fcodes(d, ref)), ["NO_APPROVAL", "NO_VERDICT"], ref)

    def test_an_ordinary_fork_pull_request_is_not_a_not_landing(self):
        d = self.fork_ok(comments=[], reviews=[])
        for ref in ("patch-1", "fix-typo", "landing/pr-5", "batonly-bot/bob-1", "main", "develop"):
            self.assertNotEqual(self.fcodes(d, ref), [], ref)
        self.assertTrue(g.is_landing(S, d, "patch-1"))
        # the same data from this repo's own branch is, as before, not a landing
        own = data(message="Fix it\n", comments=[], reviews=[])
        self.assertFalse(g.is_landing(S, own, "batonly-bot/bob-1"))

    def test_a_fork_pull_request_with_a_deleted_fork_or_no_repo_names_is_a_fork(self):
        for head_repo in (None, "", "other/other"):
            d = data(head_repo=head_repo, comments=[], reviews=[])
            self.assertEqual(sorted(self.fcodes(d)), ["NO_APPROVAL", "NO_VERDICT"], head_repo)
        d = data(comments=[], reviews=[])
        del d["pr"]["head"]["repo"]
        self.assertEqual(sorted(self.fcodes(d, "feature/x")), ["NO_APPROVAL", "NO_VERDICT"])  # no head repo at all: a fork
        d = data(comments=[], reviews=[])
        del d["repo"], d["pr"]["base"]
        self.assertEqual(sorted(self.fcodes(d, "feature/x")), ["NO_APPROVAL", "NO_VERDICT"])  # nothing to compare with: a fork

    def test_the_repo_name_is_compared_without_regard_to_case_and_only_exactly(self):
        d = data(head_repo=REPO.upper(), comments=[], reviews=[])
        self.assertEqual(self.fcodes(d, "feature/x"), [])  # the same repo (GitHub names are case-insensitive)
        for other in (REPO + "-fork", "x" + REPO, REPO.split("/")[0] + "/other", "other/" + REPO.split("/")[1]):
            d = data(head_repo=other, comments=[], reviews=[])
            self.assertNotEqual(self.fcodes(d, "feature/x"), [], other)

    def test_the_label_or_a_trailer_in_a_fork_pull_request_changes_nothing(self):
        # a stranger cannot give his pull request the label (no triage right) but may fake a trailer: neither is read, and neither lets it through
        d = self.fork_ok(comments=[], reviews=[], labels=("landing",), message="Add\n\n" + TRAILER + "\n")
        self.assertEqual(sorted(self.fcodes(d, "landing/pr-5")), ["NO_APPROVAL", "NO_VERDICT"])

    def test_a_fork_pull_request_with_every_verdict_approval_and_signature_on_this_head_passes(self):
        d = self.fork_ok()
        self.assertEqual(self.fcodes(d, "feature/x"), [])
        self.assertEqual(self.fcodes(d, "patch-1"), [])

    def test_a_fork_pull_request_is_one_change_as_it_stands_not_one_commit_with_a_trailer(self):
        d = self.fork_ok(commits=[{"commit": {"message": m}} for m in ("one #12\n", "Merge branch x\n", "three\n")])
        self.assertEqual(self.fcodes(d), [])  # many commits, numbers in titles, no trailer: not read for a fork
        for bad in ("ONE_COMMIT", "TRAILER", "TITLE", "TRAILER_REPO"):
            self.assertNotIn(bad, self.fcodes(self.fork_ok(n_commits=3, message="Merge #1\n")))

    def test_a_fork_pull_request_needs_a_signature_on_its_own_head(self):
        self.assertEqual(self.fcodes(self.fork_ok(cla=[])), ["NO_CLA"])
        self.assertEqual(self.fcodes(self.fork_ok(cla=[{"context": "license/cla", "state": "pending", "creator": {"login": "batonly-cla[bot]"}}])), ["NO_CLA"])
        self.assertEqual(self.fcodes(self.fork_ok(cla=[{"context": "license/cla", "state": "success", "creator": {"login": "stranger"}}])), ["NO_CLA"])
        asked = []
        d = self.fork_ok()
        del d["cla"]
        out = g.decide(S, d, HEAD, "feature/x", cla_reader=lambda repo, sha: asked.append((repo, sha)) or SIGNED)
        self.assertEqual((out, asked), ([], [(REPO, HEAD)]))  # the statuses of the fork's head are read on THIS repo, which holds the fork's commits
        with self.assertRaises(g.Err):
            g.decide(S, d, HEAD, "feature/x")  # no signature data and no reader: an error, no guess

    def test_the_approval_must_name_this_repo_this_number_and_this_head_of_the_fork(self):
        for line_ref in (f"{REPO}#6 @ {HEAD}", f"{REPO}#5 @ {OUT}", f"other/repo#5 @ {HEAD}"):
            r = {"user": {"login": "sammyhuang"}, "state": "APPROVED", "commit_id": HEAD, "body": f"LANDING APPROVED: {line_ref}\n"}
            self.assertEqual(self.fcodes(self.fork_ok(reviews=[r])), ["APPROVAL_NOT_FOR_HEAD"], line_ref)
        # the trailer's head is not the fork's head: the trailer is not read, so an approval naming it is refused
        d = self.fork_ok(message="Add\n\n" + TRAILER + "\n", reviews=[sam(out=OUT)])
        self.assertEqual(self.fcodes(d), ["APPROVAL_NOT_FOR_HEAD"])

    def test_a_fork_pull_request_that_changes_after_the_approval_is_refused_again(self):
        new = "2" * 40
        d = self.fork_ok(head=new, comments=[randy(HEAD)], reviews=[sam(HEAD, out=HEAD)])
        self.assertEqual(sorted(self.fcodes(d, head=new)), ["NO_VERDICT", "STALE_APPROVAL"])

    def test_the_sensitive_folders_and_the_parts_apply_to_a_fork_too(self):
        d = self.fork_ok(files=[(".github/workflows/ci.yml", "+runs-on: x"), ("docs/protocol/a.md", "+x")], reviews=[sam(out=HEAD)])
        self.assertEqual(sorted(set(self.fcodes(d))), ["NO_PART_APPROVAL", "NO_SECURITY", "NO_SECURITY_PART"])

    def test_a_fork_pull_request_with_a_cut_off_list_is_an_error_not_a_pass(self):
        with self.assertRaises(g.Err):
            self.fcodes(self.fork_ok(n_commits=250, comments=[], reviews=[]), "merge-train/3")

    def test_the_approval_line_names_the_repo_the_job_runs_in_not_the_settings_name(self):
        s2 = dict(S, public_repo="rehatch-ai/osr-practice-public")
        practice = "rehatch-ai/osr-practice-private"
        d = self.fork_ok(reviews=[sam(out=HEAD)])  # names REPO: wrong for a job that runs in `practice`
        d["repo"] = d["pr"]["base"]["repo"]["full_name"] = practice
        self.assertEqual([c for c, _ in g.decide(s2, d, HEAD, "feature/x")], ["APPROVAL_NOT_FOR_HEAD"])
        r = {"user": {"login": "sammyhuang"}, "state": "APPROVED", "commit_id": HEAD, "body": f"LANDING APPROVED: {practice}#5 @ {HEAD}\n"}
        d["reviews"] = [r]
        self.assertEqual(g.decide(s2, d, HEAD, "feature/x"), [])
        asked = []
        del d["cla"]
        g.decide(s2, d, HEAD, "feature/x", cla_reader=lambda repo, sha: asked.append(repo) or SIGNED)
        self.assertEqual(asked, [practice])  # the signature is read where the fork's commits are

    def test_a_fork_pull_request_without_a_number_is_an_error(self):
        d = self.fork_ok()
        del d["pr"]["number"]
        with self.assertRaises(g.Err):
            self.fcodes(d)

    def test_the_gate_script_refuses_a_fork_on_the_command_line(self):
        code, out = Main.run_gate(Main(), self.fork_ok(comments=[], reviews=[]), ref="feature/x")
        self.assertEqual((code, "REFUSED NO_VERDICT" in out), (1, True))
        self.assertEqual(Main.run_gate(Main(), self.fork_ok(), ref="feature/x")[0], 0)


class Caps(unittest.TestCase):
    def test_a_large_ordinary_or_integration_pull_request_passes_and_a_large_landing_is_an_error(self):
        big = data(message="Fix it\n", comments=[], reviews=[], n_commits=250)
        self.assertEqual(codes(big, head_ref="batonly-bot/x"), [])
        self.assertEqual(codes(big, head_ref="merge-train/3"), [])
        with self.assertRaises(g.Err):
            codes(data(n_commits=250))  # a landing branch whose list is cut off: no guess


class PartThree(unittest.TestCase):
    """The table of R6 part three: each refusal is a named code, the last row passes."""

    def test_no_verdict_no_entry(self):
        self.assertEqual(codes(data(comments=[])), ["NO_VERDICT"])

    def test_a_verdict_without_sams_approval_is_not_enough(self):
        self.assertEqual(codes(data(reviews=[])), ["NO_APPROVAL"])
        self.assertEqual(codes(data(reviews=[sam(state="COMMENTED")])), ["NO_APPROVAL"])
        self.assertEqual(codes(data(reviews=[sam(), sam(state="CHANGES_REQUESTED")])), ["NO_APPROVAL"])  # his latest review counts
        self.assertEqual(codes(data(reviews=[sam(state="DISMISSED")])), ["NO_APPROVAL"])

    def test_a_head_that_changed_after_the_verdict_and_the_approval_voids_both(self):
        new = "2" * 40
        d = data(head=new, comments=[randy(HEAD)], reviews=[sam(HEAD)])
        self.assertEqual(sorted(codes(d, head=new)), ["NO_VERDICT", "STALE_APPROVAL"])

    def test_a_verdict_or_approval_written_by_anyone_else_never_counts(self):
        stranger = [randy(login="ann-stranger"), randy(login="someone-else")]
        self.assertEqual(codes(data(comments=stranger)), ["NO_VERDICT"])
        self.assertEqual(codes(data(reviews=[sam(login="ann-stranger"), sam(login="batonly-bot")])), ["NO_APPROVAL"])

    def test_words_in_the_pull_request_text_or_the_commit_message_never_count(self):
        talk = f"{HEAD} READY\nSECURITY: READY\nLANDING APPROVED: {REPO}#5 @ {OUT}\n-- Randy, the reviewer bot\n"
        d = data(comments=[], reviews=[], body=talk, message="Add x\n\n" + talk + TRAILER + "\n")
        self.assertEqual(sorted(codes(d)), ["NO_APPROVAL", "NO_VERDICT"])

    def test_an_approval_that_names_another_outside_head_is_refused(self):
        self.assertEqual(codes(data(reviews=[sam(out="b" * 40)])), ["APPROVAL_NOT_FOR_HEAD"])
        self.assertEqual(codes(data(reviews=[{"user": {"login": "sammyhuang"}, "state": "APPROVED", "commit_id": HEAD, "body": "LGTM"}])),
                         ["APPROVAL_NOT_FOR_HEAD"])

    def test_the_verdict_must_be_ready_on_this_head_and_signed(self):
        self.assertEqual(codes(data(comments=[randy(first=f"{HEAD} NOT READY")])), ["NO_VERDICT"])
        self.assertEqual(codes(data(comments=[randy(signed=False)])), ["UNSIGNED_VERDICT"])
        self.assertEqual(codes(data(comments=[randy(first=f"{HEAD}0 READY")])), ["NO_VERDICT"])
        self.assertEqual(codes(data(comments=[randy(), randy(first=f"{HEAD} NOT READY")])), ["NO_VERDICT"])  # the latest on this head counts


class SensitiveFoldersAndParts(unittest.TestCase):
    def test_a_sensitive_folder_needs_security_ready(self):
        for f in ("crates/batonly-core/src/lib.rs", "docs/protocol/a.md", "docs/security/b.md", "crates/batonly-update/src/x.rs",
                  ".github/workflows/release.yml", "GOVERNANCE.md", ".github/workflows/ci.yml", ".github/workflows/landing-gate.yml", ".github/CODEOWNERS",
                  "scripts/ci/landing_gate.py", "scripts/ci/landing-gate.json", "scripts/publish-scan/allow.txt",
                  "scripts/publish-scan/xref-accept.txt", "scripts/publish-scan/build_candidate_tree.py"):
            d = data(files=[(f, "+x")], comments=[randy(parts=g.PARTS)] if f.startswith(".github") else None,
                     reviews=[sam(parts=g.PARTS)] if f.startswith(".github") else None)
            self.assertIn("NO_SECURITY", codes(d), f)
        ok = data(files=[("docs/protocol/a.md", "+x")], comments=[randy(security=True)])
        self.assertEqual(codes(ok), [])

    def test_the_publish_scans_allow_list_needs_security_ready_and_its_word_lists_do_not(self):
        """allow.txt decides what the scan lets through, so it is sensitive (an exact file), and so are the
        accept list of the cross-reference check and the builder that cuts the tree; words.txt and look-alike paths are not. Both are in scripts/publish-scan/, a `machine-scripts` part: its lines are given."""
        part = ["machine-scripts"]

        def d(f, security):
            return data(files=[(f, "+x")], comments=[randy(security=security, parts=part)], reviews=[sam(parts=part)])
        self.assertEqual(codes(d("scripts/publish-scan/allow.txt", False)), ["NO_SECURITY"])
        self.assertEqual(codes(d("scripts/publish-scan/allow.txt", True)), [])
        for f in ("scripts/publish-scan/xref-accept.txt", "scripts/publish-scan/build_candidate_tree.py"):
            self.assertEqual(codes(d(f, False)), ["NO_SECURITY"], f)
            self.assertEqual(codes(d(f, True)), [], f)
        for f in ("scripts/publish-scan/words.txt", "scripts/publish-scan/extra-words.txt", "scripts/publish-scan/allow.txt.bak",
                  "scripts/publish-scan/sub/allow.txt", "scripts/publish-scan/xref-accept.txt.bak",
                  "scripts/publish-scan/sub/build_candidate_tree.py"):
            self.assertEqual(codes(d(f, False)), [], f)
        ren = {"filename": "scripts/publish-scan/words.txt", "previous_filename": "scripts/publish-scan/allow.txt", "patch": "x"}
        self.assertEqual(g.parts_of([ren])[1], {"scripts/publish-scan/allow.txt"})  # a rename out of it counts too

    def touched(self, files):
        return g.parts_of([{"filename": f, "patch": p} if not isinstance(f, dict) else f for f, p in files])[0]

    def test_each_part_is_recognised(self):
        self.assertEqual(self.touched([("crates/batonly-client/tests/a.rs", "+x")]), {"tests"})
        self.assertEqual(self.touched([("scripts/foo/test_x.py", "+x")]), {"tests"})
        self.assertEqual(self.touched([("src/a.rs", "+#[cfg(test)]\n+mod tests {}")]), {"tests"})
        self.assertEqual(self.touched([("src/a.rs", "+fn a() {}")]), set())
        self.assertEqual(self.touched([(".github/workflows/ci.yml", "+x")]), {"machine-choice"})
        self.assertEqual(self.touched([("scripts/foo/x.sh", "+runs-on: ${{ vars.BATONLY_MACOS_RUNNER }}")]), {"machine-choice"})
        self.assertEqual(self.touched([("scripts/ci/clean.sh", "+x")]), {"machine-scripts"})
        self.assertEqual(self.touched([("scripts/sync/x.py", "+x")]), {"machine-scripts"})

    def test_a_rename_out_of_a_test_folder_and_a_file_too_large_to_read_count(self):
        ren = {"filename": "src/moved.rs", "previous_filename": "crates/batonly-client/tests/a.rs", "patch": None}
        self.assertIn("tests", g.parts_of([ren])[0])
        self.assertIn("tests", g.parts_of([{"filename": "src/big.rs"}])[0])  # no patch: cannot be read: treated as touching tests

    def test_a_part_needs_randys_line_and_sams_line_for_exactly_that_part(self):
        d = data(files=[("crates/batonly-client/tests/a.rs", "+x")])
        self.assertEqual(sorted(codes(d)), ["NO_PART_APPROVAL", "NO_SECURITY_PART"])
        self.assertEqual(codes(data(files=[("crates/batonly-client/tests/a.rs", "+x")], comments=[randy(parts=["tests"])])), ["NO_PART_APPROVAL"])
        self.assertEqual(codes(data(files=[("crates/batonly-client/tests/a.rs", "+x")], reviews=[sam(parts=["tests"])])), ["NO_SECURITY_PART"])
        ok = data(files=[("crates/batonly-client/tests/a.rs", "+x")], comments=[randy(parts=["tests"])], reviews=[sam(parts=["tests"])])
        self.assertEqual(codes(ok), [])
        # a plain SECURITY: READY, or a line for another part, is not "exactly that part"
        other = data(files=[("crates/batonly-client/tests/a.rs", "+x")], comments=[randy(security=True, parts=["machine-choice"])],
                     reviews=[sam(parts=["machine-choice"])])
        self.assertEqual(sorted(codes(other)), ["NO_PART_APPROVAL", "NO_SECURITY_PART"])

    def test_a_workflow_that_chooses_machines_and_a_script_for_our_machines_are_gated_together(self):
        d = data(files=[(".github/workflows/other.yml", "+runs-on: x"), ("scripts/ci/run.sh", "+x")])
        self.assertEqual(sorted(set(codes(d))), ["NO_PART_APPROVAL", "NO_SECURITY_PART"])
        self.assertEqual(len(codes(d)), 4)
        ok = data(files=[(".github/workflows/other.yml", "+runs-on: x"), ("scripts/ci/run.sh", "+x")],
                  comments=[randy(parts=["machine-choice", "machine-scripts"])], reviews=[sam(parts=["machine-choice", "machine-scripts"])])
        self.assertEqual(codes(ok), [])


class Main(unittest.TestCase):
    def run_gate(self, d, head=HEAD, ref="landing/pr-5"):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "d.json"
            f.write_text(json.dumps(d), encoding="utf-8")
            p = subprocess.run([sys.executable, "-I", str(HERE / "landing_gate.py"), "--head", head, "--head-ref", ref, "--data", str(f)],
                               capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr

    def test_exit_codes_pass_refused_error(self):
        self.assertEqual(self.run_gate(data())[0], 0)
        code, out = self.run_gate(data(comments=[]))
        self.assertEqual((code, "REFUSED NO_VERDICT" in out), (1, True))
        self.assertEqual(self.run_gate(data(cla=[]))[0], 1)  # no signature: refused
        self.assertEqual(self.run_gate(data(), head="2" * 40)[0], 2)  # the head given is not the pull request's: no guess
        bad = data()
        del bad["reviews"]
        self.assertEqual(self.run_gate(bad)[0], 2)  # missing data is never a pass
        self.assertEqual(self.run_gate({"pr": None})[0], 2)

    def test_no_token_and_no_data_is_an_error_not_a_pass(self):
        p = subprocess.run([sys.executable, "-I", str(HERE / "landing_gate.py"), "--repo", "a/b", "--pr", "5", "--head", HEAD],
                           capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)

    def test_only_github_or_a_loopback_gets_the_token(self):
        with self.assertRaises(g.Err):
            g.check_api_url("https://evil.example.com")
        g.check_api_url("http://127.0.0.1:8080")
        g.check_api_url("https://api.github.com")


class Reading(unittest.TestCase):
    """The reading code against a stand-in GitHub on 127.0.0.1: pages, a refusal, a failure."""

    def serve(self, handler):
        class Quick(http.server.HTTPServer):
            def server_bind(self):  # HTTPServer's own bind asks DNS for the host's name, which can take long
                self.socket.bind(self.server_address)
                self.server_address = self.socket.getsockname()
                self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

        srv = Quick(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def test_a_redirect_is_an_error_and_the_token_is_not_forwarded(self):
        seen = []

        class R(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.append((self.server.server_port, self.path, self.headers.get("Authorization")))
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:%d/elsewhere" % self.server.server_port)
                self.end_headers()

        api = self.serve(R)
        with self.assertRaises(g.Err):
            g.fetch_data(REPO, 5, api, "tok")
        with self.assertRaises(g.Err):
            g.fetch_all(api, "tok", "/repos/x/y/pulls/5/commits")
        self.assertTrue(all(p != "/elsewhere" for _, p, _ in seen))  # never followed

    def test_pages_are_read_to_the_end_and_a_failure_is_an_error(self):
        d = data()
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                path = self.path.split("?")[0]
                if path.endswith("/pulls/5"):
                    out = d["pr"]
                elif path.endswith("/commits"):
                    out = d["commits"]
                elif path.endswith("/files"):
                    out = d["files"]
                elif path.endswith("/reviews"):
                    out = d["reviews"]
                elif path.endswith("/comments"):
                    page = int(re.search(r"[?&]page=(\d+)", self.path).group(1))
                    out = [{"user": {"login": "x"}, "body": "n"}] * 100 if page == 1 else d["comments"]
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                raw = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        api = self.serve(H)
        got = g.fetch_data(REPO, 5, api, "tok")
        self.assertEqual(len(got["comments"]), 101)  # two pages
        self.assertEqual(got["repo"], REPO)  # the repo asked about is recorded: the pull request's head repo is judged against it
        self.assertEqual(g.decide(S, got, HEAD, "landing/pr-5", cla_reader=lambda repo, sha: SIGNED), [])
        self.assertTrue(all(a == "Bearer tok" for _, a in seen))
        with self.assertRaises(g.Err):
            g.fetch_data(REPO, 6, api, "tok")  # 404: an error, never a pass
        with self.assertRaises(g.Err):
            g.fetch_data(REPO, 5, api, "")


class CiFile(unittest.TestCase):
    """The gate's own workflow file (R36): its own file so a ruleset can require it from the base branch; judged by the BASE's copy of the script, read-only."""

    path = ROOT / ".github" / "workflows" / "landing-gate.yml"
    text = path.read_text(encoding="utf-8")
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    def code(self):
        return "\n".join(ln for ln in self.text.split("\n") if not ln.lstrip().startswith("#"))

    def test_it_is_its_own_file_and_ci_yml_no_longer_has_the_job_or_waits_for_it(self):
        self.assertNotIn("\n  landing-gate:\n", self.ci)  # one definition only: a second job of that name in ci.yml could answer for it
        self.assertNotIn("landing-gate", self.ci.split("  merge-gate:\n", 1)[1])  # not in `needs`, not in `must`
        self.assertEqual(re.findall(r"(?m)^  landing-gate:$", self.code()), ["  landing-gate:"])
        self.assertRegex(self.code(), r"(?m)^    name: landing gate$")  # the check's name is the job's name

    def test_it_runs_on_pull_request_only_never_pull_request_target(self):
        c = self.code()
        on = c.split("\npermissions:")[0]
        self.assertRegex(on, r"(?m)^on:\n  pull_request:\n")
        self.assertNotIn("pull_request_target", c)
        self.assertNotRegex(on, r"(?m)^  (push|workflow_dispatch|schedule|issue_comment|workflow_run):")
        self.assertNotRegex(self.text, r"(?m)^\s*branches-ignore")
        self.assertIn('branches: [develop, main, "feature/**", "release/*"]', on)  # the same bases as ci.yml's pull_request
        self.assertIn('  pull_request:\n    branches: [develop, main, "feature/**", "release/*"]\n', self.ci)

    def test_the_job_is_read_only_runs_the_base_copy_and_never_skips_by_a_missing_file(self):
        j = self.code()
        self.assertIn("pull-requests: read", j)
        self.assertNotRegex(j, r"(contents|pull-requests|issues): write")
        self.assertIn("github.event.pull_request.base.sha", j)
        self.assertIn("persist-credentials: false", j)
        self.assertRegex(j, r"actions/checkout@[0-9a-f]{40}")
        self.assertIn("scripts/ci/landing_gate.py", j)
        self.assertEqual(j.count("scripts/ops/"), 2)  # only the one workshop-transition line (two mentions) (R38 removes it at the re-cut)
        self.assertIn("WORKSHOP TRANSITION ONLY", self.text)
        self.assertNotIn("nothing to check", j)  # R36: there is no "this copy has no gate script" pass any more
        self.assertNotRegex(j, r"(?m)^\s*exit 0\b")
        self.assertRegex(j, r"(?m)^\s*exit 1\b")  # a missing script fails the job
        self.assertIn("--head-ref", j)
        for ln in j.split("\n"):  # a title, a branch name or a body goes into the environment only, never into a script line
            if re.search(r"github\.event\.pull_request\.(title|body|head\.ref)", ln):
                self.assertRegex(ln, r"^\s+HEAD_REF: ", ln)
        self.assertNotIn("head/scripts", j)  # the pull request's own copy of the gate is never run (R36: no bootstrap branch)
        self.assertNotIn("path: head", j)
        self.assertNotIn("vars.", j)  # hosted only: no repo variable chooses the machine
        self.assertRegex(j, r"runs-on: ubuntu-latest")


if __name__ == "__main__":
    unittest.main()
