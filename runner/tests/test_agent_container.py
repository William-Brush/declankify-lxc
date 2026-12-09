"""A run that exceeds its time limit must stop its container, not just the docker client (found by the 2026-11-29 fact-check).

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s runner/tests -p "test_agent_container.py" -v

No Pi, no Docker, no Lofty: subprocess.run is faked, and agent-batch.sh runs against a stand-in `docker` that only records its arguments.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BUNDLE = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(BUNDLE / "review"))
sys.path.insert(0, str(BUNDLE / "review" / "tests"))
import demo_data as D  # noqa: E402
import payload as P  # noqa: E402
import run_memos as RM  # noqa: E402

MEMO = "DEMO-20261128-1529-100030"
NAME = f"declankify-agent-{D.CLIENT}_{MEMO}-apply"


def runner(**cfg):
    return RM.Runner(D.CLIENT, {"agent_command": "/nonexistent/agent-batch.sh", "agent_timeout_s": 3, **cfg}, Path("/tmp"), Path("/tmp"), log=lambda *_: None)


class TheNameTheRunnerGives(unittest.TestCase):
    def test_a_named_run_passes_the_name_to_the_script_in_its_environment(self):
        r = runner()
        r.run_name = NAME
        seen = {}

        def fake_run(args, **kw):
            seen["args"], seen["env"] = args, kw["env"]
            return subprocess.CompletedProcess(args, 0, "out", "")
        with mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
            self.assertEqual(r.run_agent(["-p", "hi"]), (0, "out", ""))
        self.assertEqual(seen["env"]["DECLANKIFY_CONTAINER"], NAME)
        self.assertEqual(seen["args"], ["/nonexistent/agent-batch.sh", D.CLIENT, "-p", "hi"])

    def test_no_name_or_a_bad_name_means_an_anonymous_container(self):
        for bad in (None, "", "other-name", "declankify-agent-", "declankify-agent-x; rm -rf /", "declankify-agent-" + "a" * 201):
            r = runner()
            r.run_name = bad
            seen = {}

            def fake_run(args, **kw):
                seen["env"] = kw["env"]
                return subprocess.CompletedProcess(args, 0, "", "")
            with mock.patch.dict(os.environ, {"DECLANKIFY_CONTAINER": ""}), mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
                r.run_agent([])
            self.assertFalse(seen["env"].get("DECLANKIFY_CONTAINER"), bad)


class WhenTheRunTimesOut(unittest.TestCase):
    def test_the_container_is_removed_by_name_and_the_message_says_so(self):
        r = runner()
        r.run_name = NAME
        calls = []

        def fake_run(args, **kw):
            calls.append(args)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(args, kw["timeout"], output=b"partial events", stderr=b"slow")
            return subprocess.CompletedProcess(args, 0, "", "")
        with mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
            rc, out, err = r.run_agent([])
        self.assertEqual(rc, 124)
        self.assertEqual(out, "partial events")
        self.assertEqual(calls[1], ["docker", "rm", "-f", NAME])
        self.assertIn("its container was stopped", err)

    def test_docker_rm_that_fails_is_not_reported_as_stopped(self):
        r = runner()
        r.run_name = NAME

        def fake_run(args, **kw):
            if args[0] == "docker":
                return subprocess.CompletedProcess(args, 1, "", "no such container")
            raise subprocess.TimeoutExpired(args, 1)
        with mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
            _, _, err = r.run_agent([])
        self.assertIn("could NOT be stopped", err)
        self.assertNotIn("its container was stopped", err)

    def test_a_failed_removal_is_reported_not_raised(self):
        r = runner()
        r.run_name = NAME

        def fake_run(args, **kw):
            if args[0] == "docker":
                raise OSError("no docker")
            raise subprocess.TimeoutExpired(args, 1)
        with mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
            rc, _, err = r.run_agent([])
        self.assertEqual(rc, 124)
        self.assertIn("could NOT be stopped", err)

    def test_a_real_exit_code_of_124_is_not_a_timeout(self):
        r = runner()
        r.run_name = NAME
        with mock.patch.object(RM.subprocess, "run", return_value=subprocess.CompletedProcess([], 124, "", "")):
            self.assertEqual(r.run_agent([])[0], 124)
        self.assertFalse(r.timed_out)

    def test_an_unnamed_run_has_nothing_to_remove(self):
        r = runner()
        calls = []

        def fake_run(args, **kw):
            calls.append(args)
            raise subprocess.TimeoutExpired(args, 1)
        with mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
            self.assertEqual(r.run_agent([])[0], 124)
        self.assertEqual(len(calls), 1)


class TheLeftoverSweep(unittest.TestCase):
    def test_only_this_clients_run_containers_are_removed(self):
        calls = []
        listing = "\n".join([f"declankify-agent-{D.CLIENT}_{MEMO}-apply", f"declankify-agent-{D.CLIENT}_{MEMO}-extract",
                             "declankify-agent-run-abc123", "declankify-agent-other_X123456789-apply", f"declankify-agent-{D.CLIENT}_bad name-apply"])

        writers = "\n".join([f"declankify-apply-{D.CLIENT}_{MEMO}", "declankify-apply-other_X123456789", f"declankify-apply-{D.CLIENT}_bad!name"])

        def fake_run(args, **kw):
            calls.append(args)
            if args[1] != "ps":
                return subprocess.CompletedProcess(args, 0, "", "")
            return subprocess.CompletedProcess(args, 0, writers if "apply" in args[4] else listing, "")
        with mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
            runner().sweep_containers()
        self.assertIn(f"name=^declankify-agent-{D.CLIENT}_", calls[0])
        self.assertIn(f"name=^declankify-apply-{D.CLIENT}_", calls[1])       # the no-model writer's containers too (D17)
        removed = [c[3] for c in calls[2:]]
        self.assertEqual(removed, [f"declankify-agent-{D.CLIENT}_{MEMO}-apply", f"declankify-agent-{D.CLIENT}_{MEMO}-extract",
                                   f"declankify-apply-{D.CLIENT}_{MEMO}"])

    def test_a_client_whose_name_starts_like_another_never_removes_the_others_live_container(self):
        """Found by the Opus code review: `example` must not match a container of `example-realty`, which may be applying right now."""
        calls = []
        others = ["declankify-agent-example-realty_EX-20261128-1529-454132-apply", "declankify-agent-example-realty_EX-20261128-1529-454132-extract"]

        def fake_run(args, **kw):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "\n".join(others) if args[1] == "ps" else "", "")
        r = RM.Runner("example", {"agent_command": "/x", "agent_timeout_s": 3}, Path("/tmp"), Path("/tmp"), log=lambda *_: None)
        with mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
            r.sweep_containers()
        self.assertEqual([c for c in calls if c[1] == "rm"], [])
        self.assertEqual(r.container_name("EX-20261128-1529-454132", "apply"), "declankify-agent-example_EX-20261128-1529-454132-apply")
        self.assertFalse(RM.re.fullmatch(r"declankify-agent-example_[A-Za-z0-9_-]+-(extract|apply)", others[0]))

    def test_no_docker_is_not_an_error(self):
        with mock.patch.object(RM.subprocess, "run", side_effect=OSError("no docker")):
            runner().sweep_containers()


class ApplyRecordsIt(unittest.TestCase):
    def test_apply_names_its_container_and_a_timeout_is_a_failure_that_says_to_check_lofty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = D._fresh(Path(tmp))
            (root / "pi" / f"agent-{D.CLIENT}").mkdir(parents=True)
            payload = D.payload(D.lead("Test", "Testerson"), [], None, [D.reminder("2026-12-04T09:00:00-08:00", "Call Test", "call him")])
            D.write_memo(root, MEMO, "2026-11-28T23:29:40+00:00", {"phase": "held", "apply_mode": "hold"}, payload, [])
            names = []
            holder = {}

            def agent(args):
                names.append(holder["r"].run_name)
                holder["r"].timed_out = True                       # what run_agent sets when the time limit was hit
                return 124, "", "agent run exceeded 3 s; its container was stopped; "
            r = RM.Runner(D.CLIENT, {"apply_mode": "hold", "allowed_lead_ids": ["100001"]}, root, root, agent=agent, log=lambda *_: None)
            holder["r"] = r
            ctx = P.context_for(MEMO, {"received_at": "2026-11-28T23:29:40+00:00"}, "America/Los_Angeles", "09:00")
            phase = r.apply(MEMO, root / "derived" / D.CLIENT / MEMO, ctx, payload)
            self.assertEqual(names, [NAME])
            self.assertEqual(phase, "apply_failed")
            st = json.loads((root / "derived" / D.CLIENT / MEMO / "state.json").read_text())
            self.assertIn("timed out", st["error"])
            self.assertIn("before --retry", st["error"])


class ApplyChecksTheChosenIdFirst(unittest.TestCase):
    def test_a_bad_id_leaves_the_phase_alone_and_the_agent_unrun(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = D._fresh(Path(tmp))
            (root / "pi" / f"agent-{D.CLIENT}").mkdir(parents=True)
            payload = D.payload(D.lead("Test", "Testerson"), [], None, [D.reminder("2026-12-04T09:00:00-08:00", "Call Test", "call him")])
            D.write_memo(root, MEMO, "2026-11-28T23:29:40+00:00", {"phase": "held", "apply_mode": "hold"}, payload, [])
            ran = []
            r = RM.Runner(D.CLIENT, {"apply_mode": "hold"}, root, root, agent=lambda a: ran.append(a) or (0, "", ""), log=lambda *_: None)
            ctx = P.context_for(MEMO, {"received_at": "2026-11-28T23:29:40+00:00"}, "America/Los_Angeles", "09:00")
            with self.assertRaises(ValueError):
                r.apply(MEMO, root / "derived" / D.CLIENT / MEMO, ctx, payload, "7002; x")
            self.assertEqual(json.loads((root / "derived" / D.CLIENT / MEMO / "state.json").read_text())["phase"], "held")
            self.assertEqual(ran, [])


class TheScript(unittest.TestCase):
    """agent-batch.sh against a stand-in docker that records its arguments."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.here = t / "bundle"
        (self.here / "pi" / "agent-demo").mkdir(parents=True)
        shutil.copy(BUNDLE / "agent-batch.sh", self.here / "agent-batch.sh")
        self.data = t / "data"
        for d in ("buckets", "derived"):
            (self.data / d / "demo").mkdir(parents=True)
        self.log = t / "docker.log"
        bindir = t / "bin"
        bindir.mkdir()
        stub = bindir / "docker"
        stub.write_text(f'#!/bin/sh\necho "$@" >> "{self.log}"\n')
        stub.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "DATA_DIR": str(self.data)}
        self.env.pop("DECLANKIFY_CONTAINER", None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, **extra):
        env = {**self.env, **extra}
        p = subprocess.run(["bash", str(self.here / "agent-batch.sh"), "demo", "-p", "hi"], env=env, capture_output=True, text=True)
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return p, lines

    def test_with_a_name_it_removes_a_leftover_and_starts_the_named_container(self):
        p, lines = self.run_script(DECLANKIFY_CONTAINER=NAME)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(lines[0], f"rm -f {NAME}")
        self.assertEqual(lines[1], f"compose --profile agents run --rm -T --name {NAME} agent -p hi")

    def test_a_slug_that_starts_with_the_clients_name_is_not_accepted_for_it(self):
        """`demo` must not be able to start or remove a container named for `demo-realty`."""
        p, lines = self.run_script(DECLANKIFY_CONTAINER=f"declankify-agent-demo-realty_{MEMO}-apply")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(lines, [])

    def test_without_a_name_nothing_changes(self):
        p, lines = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(lines, ["compose --profile agents run --rm -T agent -p hi"])

    def test_a_bad_name_is_refused_before_docker_runs(self):
        for bad in ("evil", "declankify-agent-", "declankify-agent-demo_", "declankify-agent-demo", "declankify-agent-other_" + MEMO + "-apply",
                    "declankify-agent-demo-" + MEMO + "-apply",             # a hyphen after the slug is not the separator (demo-realty would pass for demo)
                    "declankify-agent-demo_a b", "declankify-agent-demo_a;rm", "declankify-agent-demo_$(id)", "x-declankify-agent-demo_a"):
            if self.log.exists():
                self.log.unlink()
            p, lines = self.run_script(DECLANKIFY_CONTAINER=bad)
            self.assertEqual(p.returncode, 2, bad)
            self.assertEqual(lines, [], bad)


if __name__ == "__main__":
    unittest.main()
