#!/usr/bin/env python3
"""Authored, mocked prerequisite/launcher controls: never install or launch Podman."""

import ast
import copy
import errno
import importlib.util
import io
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "hosted_generator_podman", pathlib.Path(__file__).with_name("hosted-generator-podman.py")
)
assert SPEC is not None and SPEC.loader is not None
HOSTED = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HOSTED)
CONTROL_SPEC = importlib.util.spec_from_file_location(
    "hosted_timeout_control",
    pathlib.Path(__file__).with_name("hosted-generator-timeout-control.py"),
)
assert CONTROL_SPEC is not None and CONTROL_SPEC.loader is not None
CONTROL = importlib.util.module_from_spec(CONTROL_SPEC)
CONTROL_SPEC.loader.exec_module(CONTROL)

AUTHORED: dict[str, object] = {
    "host": {
        "os": "linux",
        "security": {"rootless": False},
        "serviceIsRemote": False,
        "ociRuntime": {"name": "crun", "version": "crun version 1.2.3"},
    },
    "version": {"Version": "4.9.3"},
}
MOCK_TIMEOUT = {
    "schema": 1,
    "result": "passed",
    "uid": 0,
    "descendants": "sigkill-reaped",
    "elapsed_ms": 3000,
}
GNU_TIMEOUT_PREREQUISITE = (
    subprocess.CompletedProcess([], 0, b"gnu-coreutils installed ok\n"),
    subprocess.CompletedProcess([], 0, b"gnu-coreutils: /usr/bin/gnutimeout\n"),
    subprocess.CompletedProcess([], 0, b"timeout (GNU coreutils) 9.7\n"),
)
MOCK_RUN_ID = "generator-123-1"
MOCK_TIMEOUT_STATE = b"fixture GNU executable and dpkg state\n"
MOCK_GNU_VERSION = GNU_TIMEOUT_PREREQUISITE[-1]


class HostedPodmanTests(unittest.TestCase):
    def test_shared_workflow_preserves_budget_and_all_consumers(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/generator-matrix.yml").read_text()
        self.assertIn("timeout-minutes: 45", workflow)
        allocations = (
            ("Prepare and record rootful outer Podman", 2),
            ("Run every pinned supported generator", 33),
            ("Validate real-application generated semantics", 5),
        )
        for name, minutes in allocations:
            self.assertRegex(workflow, rf"name: {re.escape(name)}\n\s+timeout-minutes: {minutes}\n")
        self.assertIn(
            "timeout-minutes: 2\n        run: bash ./scripts/cleanup-generator-containers.sh",
            workflow,
        )
        self.assertEqual(sum(minutes for _, minutes in allocations) + 2 + 3, 45)
        release = (root / ".github/workflows/release.yml").read_text()
        self.assertIn("uses: ./.github/workflows/generator-matrix.yml", release)
        self.assertIn('.outer_runtime.engine == "podman"', release)
        self.assertIn(".outer_runtime.rootless == false", release)
        self.assertIn(".outer_runtime.remote == false", release)
        self.assertIn('.outer_runtime.timeout_self_control.result == "passed"', release)
        self.assertIn(
            '.outer_runtime.timeout_self_control.descendants == "sigkill-reaped"', release
        )

    def test_privilege_correct_local_engine_and_budgets(self):
        for operation, seconds in (
            ("run", 1800),
            ("ps", 16),
            ("inspect", 6),
            ("rm", 6),
            ("info", 8),
            ("version", 8),
        ):
            self.assertEqual(
                HOSTED.command([operation, "authored-argument"], {}),
                [
                    "/usr/bin/sudo",
                    "-n",
                    "/usr/bin/gnutimeout",
                    "--signal=TERM",
                    "--kill-after=2s",
                    f"{seconds}s",
                    "/usr/bin/podman",
                    "--remote=false",
                    operation,
                    "authored-argument",
                ],
            )
        self.assertIn(
            "240s", HOSTED.command(["run"], {"QUADLET_LENS_ENGINE_RUN_TIMEOUT_SECONDS": "240"})
        )
        for arguments in ([], ["docker"], ["--remote=true", "run"]):
            with self.assertRaises(ValueError):
                HOSTED.command(arguments, {})
        with self.assertRaises(ValueError):
            HOSTED.command(["run"], {"QUADLET_LENS_ENGINE_RUN_TIMEOUT_SECONDS": "3600"})

    def test_reviewed_host_only(self):
        HOSTED.hosted_environment(
            {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Linux"}, 'ID=ubuntu\nVERSION_ID="24.04"\n'
        )
        for environment, release in (
            ({}, 'ID=ubuntu\nVERSION_ID="24.04"'),
            ({"GITHUB_ACTIONS": "true", "RUNNER_OS": "Linux"}, "ID=fedora\nVERSION_ID=45"),
        ):
            with self.assertRaises(ValueError):
                HOSTED.hosted_environment(environment, release)

    def test_actual_profile_refuses_rootless_remote_or_missing_version(self):
        self.assertEqual(
            HOSTED.profile(json.dumps(AUTHORED).encode(), "4.9.3+ds1-1ubuntu0.2"),
            {
                "schema": 1,
                "engine": "podman",
                "version": "4.9.3",
                "package": "4.9.3+ds1-1ubuntu0.2",
                "rootless": False,
                "remote": False,
                "oci_runtime": "crun",
                "oci_runtime_version": "crun version 1.2.3",
                "installation": "ubuntu-signed-apt-prerequisite",
            },
        )
        for field in ("rootless", "remote", "version"):
            value = copy.deepcopy(AUTHORED)
            host = value["host"]
            version = value["version"]
            assert isinstance(host, dict) and isinstance(version, dict)
            if field == "rootless":
                security = host["security"]
                assert isinstance(security, dict)
                security["rootless"] = True
            elif field == "remote":
                host["serviceIsRemote"] = True
            else:
                version["Version"] = "unavailable"
            with self.assertRaises(ValueError):
                HOSTED.profile(json.dumps(value).encode(), "4.9.3+ds1")

    def preparation_destination(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix="quadlet-hosted-podman-"))
        self.addCleanup(os.chdir, pathlib.Path.cwd())
        os.chdir(scratch)
        self.enterContext(
            mock.patch.dict(
                os.environ,
                {
                    "RUNNER_TEMP": scratch,
                    "GITHUB_RUN_ID": "123",
                    "GITHUB_RUN_ATTEMPT": "1",
                    "QUADLET_LENS_GENERATOR_RUN_ID": MOCK_RUN_ID,
                },
            )
        )
        self.enterContext(
            mock.patch.object(HOSTED, "timeout_prerequisite_state", return_value=MOCK_TIMEOUT_STATE)
        )
        return pathlib.Path("target/release-evidence/outer-podman.json")

    def prepare_mock_host(self, destination) -> mock.MagicMock:
        with (
            mock.patch.object(pathlib.Path, "is_file", return_value=True),
            mock.patch.object(HOSTED, "hosted_environment"),
            mock.patch.object(HOSTED, "native_timeout_control", return_value=MOCK_TIMEOUT),
            mock.patch.object(
                HOSTED.subprocess,
                "run",
                side_effect=[
                    *GNU_TIMEOUT_PREREQUISITE,
                    subprocess.CompletedProcess([], 0, json.dumps(AUTHORED).encode()),
                    subprocess.CompletedProcess([], 0, b"4.9.3+ds1"),
                ],
            ) as run,
        ):
            self.assertEqual(HOSTED.main(["prepare", str(destination)]), 0)
        return run

    def test_preinstalled_podman_reallocates_installation_budget_to_ownership(self):
        destination = self.preparation_destination()
        with mock.patch.object(HOSTED.time, "monotonic", side_effect=[0, 0, 3, 6.25]):
            run = self.prepare_mock_host(destination)
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [1, 79, 2, 97, 3])
        self.assertEqual(
            run.call_args_list[3].args[0][3:],
            [
                "--signal=TERM",
                "--kill-after=2s",
                "93s",
                "/usr/bin/podman",
                "--remote=false",
                "info",
                "--format",
                "json",
            ],
        )
        self.assertTrue(HOSTED.timeout_receipt_path().is_file())

    def test_startup_budget_allows_one_full_second_and_refuses_less_before_sudo(self):
        destination = self.preparation_destination()
        for elapsed, expected_exit in ((99, 0), (99.01, 1)):
            destination.unlink(missing_ok=True)
            diagnostics = io.StringIO()
            responses = [
                *GNU_TIMEOUT_PREREQUISITE,
                subprocess.CompletedProcess([], 0, json.dumps(AUTHORED).encode()),
                subprocess.CompletedProcess([], 0, b"4.9.3+ds1"),
            ]
            with (
                self.subTest(elapsed=elapsed),
                mock.patch.object(pathlib.Path, "is_file", return_value=True),
                mock.patch.object(HOSTED, "hosted_environment"),
                mock.patch.object(
                    HOSTED, "native_timeout_control", return_value=MOCK_TIMEOUT
                ) as native,
                mock.patch.object(HOSTED.time, "monotonic", side_effect=[0, 0, 3, elapsed]),
                mock.patch.object(HOSTED.subprocess, "run", side_effect=responses) as run,
                redirect_stderr(diagnostics),
            ):
                self.assertEqual(HOSTED.main(["prepare", str(destination)]), expected_exit)
            if expected_exit:
                self.assertEqual(run.call_count, 3)
                self.assertIn("Podman startup budget exhausted", diagnostics.getvalue())
                self.assertFalse(destination.exists())
                self.assertFalse(HOSTED.timeout_receipt_path().exists())
                native.assert_not_called()
            else:
                self.assertEqual(run.call_args_list[3].args[0][5], "1s")
                self.assertEqual(run.call_args_list[3].kwargs["timeout"], 5)
                self.assertTrue(HOSTED.timeout_receipt_path().is_file())
                native.assert_called_once_with()

    def test_preinstalled_podman_disappearance_refuses_late_installation(self):
        destination = self.preparation_destination()
        diagnostics = io.StringIO()
        with (
            mock.patch.object(pathlib.Path, "is_file", side_effect=[True, False]),
            mock.patch.object(HOSTED, "hosted_environment"),
            mock.patch.object(HOSTED, "native_timeout_control") as native,
            mock.patch.object(
                HOSTED.subprocess, "run", side_effect=GNU_TIMEOUT_PREREQUISITE
            ) as run,
            redirect_stderr(diagnostics),
        ):
            self.assertEqual(HOSTED.main(["prepare", str(destination)]), 1)
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [1, 79, 2])
        self.assertIn(
            "Podman is missing without a reserved installation budget", diagnostics.getvalue()
        )
        native.assert_not_called()
        self.assertFalse(destination.exists())
        self.assertFalse(HOSTED.timeout_receipt_path().exists())

    def test_setup_installation_and_evidence(self):
        destination = self.preparation_destination()
        raw = json.dumps(AUTHORED).encode()
        responses = [
            *GNU_TIMEOUT_PREREQUISITE,
            subprocess.CompletedProcess([], 0),
            subprocess.CompletedProcess([], 0, raw),
            subprocess.CompletedProcess([], 0, b"4.9.3+ds1"),
        ]
        diagnostics = io.StringIO()
        with (
            mock.patch.object(pathlib.Path, "is_file", return_value=False),
            mock.patch.object(HOSTED, "hosted_environment"),
            mock.patch.object(
                HOSTED, "native_timeout_control", return_value=MOCK_TIMEOUT
            ) as native,
            mock.patch.object(HOSTED.time, "monotonic", side_effect=[0, 0, 5, 89.25]),
            mock.patch.object(HOSTED.subprocess, "run", side_effect=responses) as run,
            redirect_stderr(diagnostics),
        ):
            self.assertEqual(HOSTED.main(["prepare", str(destination)]), 0)
        self.assertEqual(diagnostics.getvalue(), "")
        self.assertEqual(
            json.loads(destination.read_text()),
            {**HOSTED.profile(raw, "4.9.3+ds1"), "timeout_self_control": MOCK_TIMEOUT},
        )
        self.assertEqual(
            run.call_args_list[0].args[0],
            [
                "/usr/bin/dpkg-query",
                "--admindir=/var/lib/dpkg",
                "--show",
                "--showformat=${binary:Package} ${db:Status-Status} ${db:Status-Eflag}\\n",
                "gnu-coreutils",
            ],
        )
        self.assertEqual(
            run.call_args_list[1].args[0],
            ["/usr/bin/dpkg-query", "--admindir=/var/lib/dpkg", "--search", "/usr/bin/gnutimeout"],
        )
        self.assertEqual(
            run.call_args_list[2].args[0],
            ["/usr/bin/gnutimeout", "--version"],
        )
        self.assertEqual(
            run.call_args_list[3].args[0],
            [
                "/usr/bin/sudo",
                "-n",
                "/usr/bin/gnutimeout",
                "--signal=TERM",
                "--kill-after=2s",
                "80s",
                "/bin/sh",
                "-ceu",
                "apt-get update && apt-get install --yes --no-install-recommends podman",
            ],
        )
        self.assertEqual(
            [call.kwargs["timeout"] for call in run.call_args_list], [1, 4, 2, 85, 14, 3]
        )
        self.assertEqual(run.call_args_list[4].args[0][5], "10s")
        for call in run.call_args_list:
            self.assertTrue(call.kwargs["check"])
            self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)
        native.assert_called_once_with()

    def test_prepare_refuses_incomplete_or_ambiguous_gnu_timeout_before_privileged_work(self):
        destination = self.preparation_destination()
        installed, owner, _ = GNU_TIMEOUT_PREREQUISITE
        package_stage = "read installed GNU timeout package"
        ownership_stage = "verify GNU timeout ownership"
        version_stage = "verify GNU timeout version"
        cases = [
            (
                [subprocess.CalledProcessError(1, ["dpkg-query"])],
                package_stage,
                "command exited 1",
            ),
            (
                [subprocess.TimeoutExpired(["dpkg-query", "--show"], 1)],
                package_stage,
                "command timed out",
            ),
            (
                [installed, subprocess.CalledProcessError(1, ["dpkg-query", "--search"])],
                ownership_stage,
                "command exited 1",
            ),
            (
                [installed, subprocess.TimeoutExpired(["dpkg-query", "--search"], 4)],
                ownership_stage,
                "command timed out",
            ),
            (
                [installed, owner, FileNotFoundError(errno.ENOENT, "fixture-private-path")],
                version_stage,
                "ENOENT",
            ),
            (
                [
                    installed,
                    owner,
                    subprocess.CompletedProcess([], 0, b"timeout (uutils coreutils) 0.10.0\n"),
                ],
                version_stage,
                "GNU coreutils timeout identity is unavailable",
            ),
            (
                [installed, owner, subprocess.TimeoutExpired(["gnutimeout"], 2)],
                version_stage,
                "command timed out",
            ),
        ]
        for status in (
            b"gnu-coreutils unpacked ok\n",
            b"gnu-coreutils installed reinstreq\n",
            b"gnu-coreutils:amd64 installed ok\ngnu-coreutils:arm64 installed ok\n",
        ):
            cases.append(
                (
                    [subprocess.CompletedProcess([], 0, status)],
                    package_stage,
                    "one installed Ubuntu gnu-coreutils package is required",
                )
            )
        for reported_owner in (
            b"rust-coreutils: /usr/bin/gnutimeout\n",
            b"gnu-coreutils: /usr/bin/timeout\n",
            b"gnu-coreutils, rust-coreutils: /usr/bin/gnutimeout\n",
            b"gnu-coreutils:amd64: /usr/bin/gnutimeout\n",
            b"local diversion from: /usr/bin/gnutimeout\n"
            b"local diversion to: /usr/bin/gnutimeout.distrib\n"
            b"gnu-coreutils: /usr/bin/gnutimeout\n",
        ):
            cases.append(
                (
                    [installed, subprocess.CompletedProcess([], 0, reported_owner)],
                    ownership_stage,
                    "Ubuntu gnu-coreutils must be the unique undiverted owner of the hosted timeout",
                )
            )
        for responses, stage, refusal in cases:
            with (
                self.subTest(stage=stage, refusal=refusal, last_reply=responses[-1]),
                mock.patch.object(HOSTED, "hosted_environment"),
                mock.patch.object(HOSTED.subprocess, "run", side_effect=responses) as run,
                mock.patch.object(HOSTED, "native_timeout_control") as native,
                redirect_stderr(io.StringIO()) as errors,
            ):
                self.assertEqual(HOSTED.main(["prepare", str(destination)]), 1)
                self.assertEqual(
                    errors.getvalue(),
                    f"hosted Podman preparation failed at {stage}: {refusal}\n",
                )
                self.assertEqual(run.call_count, len(responses))
                self.assertTrue(
                    all(call.args[0][0] != "/usr/bin/sudo" for call in run.call_args_list)
                )
                native.assert_not_called()
                self.assertFalse(destination.exists())
            with (
                self.subTest(cleanup_after=stage, refusal=refusal),
                mock.patch.object(HOSTED, "hosted_environment"),
                mock.patch.object(
                    HOSTED.subprocess, "run", return_value=MOCK_GNU_VERSION
                ) as version,
                mock.patch.object(HOSTED.os, "execv") as execute,
                redirect_stderr(io.StringIO()),
            ):
                for operation in ("ps", "inspect", "rm"):
                    self.assertEqual(HOSTED.main([operation]), 1)
                version.assert_not_called()
                execute.assert_not_called()

    def test_hosted_cleanup_operation_executes_only_with_gnu_timeout(self):
        destination = self.preparation_destination()
        self.prepare_mock_host(destination)
        command = ["ps", "--all", "--quiet"]
        for response, status in (
            (subprocess.CompletedProcess([], 0, b"gnutimeout (GNU coreutils) 9.7\n"), 0),
            (subprocess.CompletedProcess([], 0, b"timeout (uutils coreutils) 0.10.0\n"), 1),
            (FileNotFoundError(errno.ENOENT, "fixture-private-path"), 1),
            (subprocess.TimeoutExpired(["gnutimeout"], 1), 1),
        ):
            with (
                self.subTest(status=status),
                mock.patch.object(HOSTED, "hosted_environment"),
                mock.patch.object(HOSTED.subprocess, "run", side_effect=[response]) as run,
                mock.patch.object(HOSTED.os, "execv") as execute,
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(HOSTED.main(command), status)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], ["/usr/bin/gnutimeout", "--version"])
                self.assertEqual(run.call_args.kwargs["timeout"], 1)
                if status:
                    execute.assert_not_called()
                else:
                    execute.assert_called_once_with("/usr/bin/sudo", HOSTED.command(command, {}))

    def test_incomplete_or_stale_preparation_receipts_refuse_sudo(self):
        destination = self.preparation_destination()
        self.prepare_mock_host(destination)
        receipt = HOSTED.timeout_receipt_path()
        complete = receipt.read_bytes()
        for data, state in (
            (complete[:-1], MOCK_TIMEOUT_STATE),
            (complete.replace(b"generator-123-1", b"generator-123-2"), MOCK_TIMEOUT_STATE),
            (complete, b"changed GNU executable or dpkg database\n"),
        ):
            with (
                self.subTest(data=data, state=state),
                mock.patch.object(HOSTED, "hosted_environment"),
                mock.patch.object(HOSTED, "timeout_prerequisite_state", return_value=state),
                mock.patch.object(
                    HOSTED.subprocess, "run", return_value=MOCK_GNU_VERSION
                ) as version,
                mock.patch.object(HOSTED.os, "execv") as execute,
                redirect_stderr(io.StringIO()),
            ):
                receipt.write_bytes(data)
                self.assertEqual(HOSTED.main(["ps"]), 1)
                version.assert_not_called()
                execute.assert_not_called()
        receipt.write_bytes(complete)
        with (
            mock.patch.object(HOSTED, "hosted_environment"),
            mock.patch.object(
                HOSTED.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, b"gnu-coreutils unpacked ok\n"),
            ),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(HOSTED.main(["prepare", str(destination)]), 1)
        self.assertFalse(receipt.exists())

    def test_exact_run_cleanup_uses_preparation_after_failed_or_cancelled_generation(self):
        destination = self.preparation_destination()
        self.prepare_mock_host(destination)
        root = pathlib.Path.cwd()
        source = pathlib.Path(__file__).resolve().with_name("hosted-generator-podman.py")
        cleanup = root / "cleanup-generator-containers.sh"
        cleanup.write_bytes(source.with_name(cleanup.name).read_bytes())
        engine = root / source.name
        engine.write_text(
            """#!/usr/bin/env python3
import json, os, runpy, subprocess, sys
from unittest import mock

launcher = runpy.run_path(os.environ["MOCK_LAUNCHER"])
entry = launcher["main"]
full_id = "a" * 64

def version(argv, **kwargs):
    assert argv == ["/usr/bin/gnutimeout", "--version"] and kwargs["timeout"] == 1
    return subprocess.CompletedProcess(argv, 0, b"timeout (GNU coreutils) 9.7\\n")

def fake_sudo(executable, argv):
    assert executable == "/usr/bin/sudo"
    assert argv[2] == "/usr/bin/gnutimeout" and argv[7] == "--remote=false"
    with open(os.environ["MOCK_OPERATIONS"], "a") as log:
        log.write(json.dumps(argv[8:]) + "\\n")
    if argv[8] == "ps":
        print(full_id)
    elif argv[8] == "inspect":
        assert argv[-1] == full_id
        print(os.environ["QUADLET_LENS_GENERATOR_RUN_ID"])
    else:
        assert argv[8:] == ["rm", "--force", full_id]

with (
    mock.patch.dict(entry.__globals__, {
        "hosted_environment": lambda *_: None,
        "timeout_prerequisite_state": lambda: b"fixture GNU executable and dpkg state\\n",
    }),
    mock.patch.object(subprocess, "run", side_effect=version),
    mock.patch.object(os, "execv", side_effect=fake_sudo),
):
    sys.exit(entry(sys.argv[1:]))
""",
            encoding="utf-8",
        )
        engine.chmod(0o700)
        operations = root / "operations.jsonl"
        env = {
            **os.environ,
            "QUADLET_LENS_CONTAINER_ENGINE": str(engine),
            "MOCK_LAUNCHER": str(source),
            "MOCK_OPERATIONS": str(operations),
        }
        full_id = "a" * 64
        for reason, generator_status in (("exit 1", 1), ("kill -TERM $$", -signal.SIGTERM)):
            with self.subTest(generator_status=generator_status):
                mock_generator = subprocess.run(["bash", "-c", reason], timeout=5)
                self.assertEqual(mock_generator.returncode, generator_status)
                operations.unlink(missing_ok=True)
                result = subprocess.run(
                    ["bash", str(cleanup)], env=env, capture_output=True, timeout=10
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                ps, inspect, remove = map(json.loads, operations.read_text().splitlines())
                self.assertEqual(
                    ps,
                    [
                        "ps",
                        "--all",
                        "--quiet",
                        "--no-trunc",
                        "--filter",
                        f"label=io.github.strukturpiloten.quadlet-lens.generator-run={MOCK_RUN_ID}",
                    ],
                )
                self.assertEqual(inspect[0], "inspect")
                self.assertEqual(inspect[-1], full_id)
                self.assertEqual(remove, ["rm", "--force", full_id])

    def test_apt_state_change_rechecks_full_prerequisite_within_the_existing_budget(self):
        destination = self.preparation_destination()
        updated_state = b"GNU and dpkg state after APT\n"
        with (
            mock.patch.object(pathlib.Path, "is_file", return_value=False),
            mock.patch.object(HOSTED, "hosted_environment"),
            mock.patch.object(HOSTED, "native_timeout_control", return_value=MOCK_TIMEOUT),
            mock.patch.object(
                HOSTED,
                "timeout_prerequisite_state",
                side_effect=[*([MOCK_TIMEOUT_STATE] * 3), *([updated_state] * 6)],
            ),
            mock.patch.object(
                HOSTED.time, "monotonic", side_effect=[0, 0, 3, 80, 80, 80.25, 83.25, 84.5]
            ),
            mock.patch.object(
                HOSTED.subprocess,
                "run",
                side_effect=[
                    *GNU_TIMEOUT_PREREQUISITE,
                    subprocess.CompletedProcess([], 0),
                    *GNU_TIMEOUT_PREREQUISITE,
                    subprocess.CompletedProcess([], 0, json.dumps(AUTHORED).encode()),
                    subprocess.CompletedProcess([], 0, b"4.9.3+ds1"),
                ],
            ) as run,
        ):
            self.assertEqual(HOSTED.main(["prepare", str(destination)]), 0)
        self.assertEqual(
            [call.kwargs["timeout"] for call in run.call_args_list],
            [1, 4, 2, 85, 1, 3.75, 0.75, 19, 3],
        )
        self.assertEqual(run.call_args_list[7].args[0][5], "15s")
        self.assertTrue(HOSTED.timeout_receipt_path().read_bytes().endswith(updated_state))

    def test_timeout_state_drift_before_apt_or_info_refuses_sudo(self):
        destination = self.preparation_destination()
        for podman_installed, stage in (
            (False, "install Podman prerequisite"),
            (True, "read rootful Podman info"),
        ):
            with (
                self.subTest(stage=stage),
                mock.patch.object(pathlib.Path, "is_file", return_value=podman_installed),
                mock.patch.object(HOSTED, "hosted_environment"),
                mock.patch.object(HOSTED, "native_timeout_control") as native,
                mock.patch.object(
                    HOSTED,
                    "timeout_prerequisite_state",
                    side_effect=[MOCK_TIMEOUT_STATE, MOCK_TIMEOUT_STATE, b"changed state\n"],
                ),
                mock.patch.object(
                    HOSTED.subprocess, "run", side_effect=GNU_TIMEOUT_PREREQUISITE
                ) as run,
                redirect_stderr(io.StringIO()) as errors,
            ):
                self.assertEqual(HOSTED.main(["prepare", str(destination)]), 1)
                self.assertEqual(run.call_count, len(GNU_TIMEOUT_PREREQUISITE))
                native.assert_not_called()
                self.assertEqual(
                    errors.getvalue(),
                    f"hosted Podman preparation failed at {stage}: "
                    "GNU timeout prerequisite changed during preparation\n",
                )
                self.assertFalse(destination.exists())
                self.assertFalse(HOSTED.timeout_receipt_path().exists())

    def test_timeout_state_drift_after_info_or_package_read_refuses_controller(self):
        destination = self.preparation_destination()
        reads = (
            ["info", "--format", "json"],
            ["/usr/bin/dpkg-query", "--show", "--showformat=${Version}", "podman"],
        )
        for drift_at in reads:
            destination.unlink(missing_ok=True)
            state = MOCK_TIMEOUT_STATE
            responses = iter(
                [
                    *GNU_TIMEOUT_PREREQUISITE,
                    subprocess.CompletedProcess([], 0, json.dumps(AUTHORED).encode()),
                    subprocess.CompletedProcess([], 0, b"4.9.3+ds1"),
                ]
            )

            def read(argv, **_kwargs):
                nonlocal state
                result = next(responses)
                if argv[-len(drift_at) :] == drift_at:
                    state = b"changed state\n"
                return result

            with (
                self.subTest(drift_at=drift_at),
                mock.patch.object(pathlib.Path, "is_file", return_value=True),
                mock.patch.object(HOSTED, "hosted_environment"),
                mock.patch.object(
                    HOSTED, "native_timeout_control", return_value=MOCK_TIMEOUT
                ) as native,
                mock.patch.object(HOSTED, "timeout_prerequisite_state", side_effect=lambda: state),
                mock.patch.object(HOSTED.subprocess, "run", side_effect=read) as run,
                redirect_stderr(io.StringIO()) as errors,
            ):
                self.assertEqual(HOSTED.main(["prepare", str(destination)]), 1)
                native.assert_not_called()
                self.assertEqual(run.call_count, len(GNU_TIMEOUT_PREREQUISITE) + len(reads))
                self.assertEqual(
                    errors.getvalue(),
                    "hosted Podman preparation failed at verify root timeout control: "
                    "GNU timeout prerequisite changed during preparation\n",
                )
                self.assertFalse(destination.exists())
                self.assertFalse(HOSTED.timeout_receipt_path().exists())

    def test_preparation_failures_report_only_stage_and_safe_cause(self):
        destination = self.preparation_destination()
        sensitive = "fixture-private-value"
        installed = subprocess.CompletedProcess([], 0)
        info = subprocess.CompletedProcess([], 0, json.dumps(AUTHORED).encode())
        package = subprocess.CompletedProcess([], 0, b"4.9.3+ds1")
        cases = (
            (
                "install Podman prerequisite: command exited 100",
                [subprocess.CalledProcessError(100, sensitive, stderr=sensitive)],
            ),
            (
                "read rootful Podman info: command timed out",
                [installed, subprocess.TimeoutExpired(sensitive, 12, output=sensitive)],
            ),
            (
                "read rootful Podman info: command exited 137",
                [installed, subprocess.CalledProcessError(137, sensitive)],
            ),
            (
                "read rootful Podman info: command exited 124",
                [installed, subprocess.CalledProcessError(124, sensitive)],
            ),
            (
                "read Podman package identity: killed by signal 9",
                [installed, info, subprocess.CalledProcessError(-9, sensitive)],
            ),
            (
                "validate rootful Podman profile: invalid or missing data",
                [installed, subprocess.CompletedProcess([], 0, sensitive.encode()), package],
            ),
            (
                "validate rootful Podman profile: invalid or missing data",
                [
                    installed,
                    subprocess.CompletedProcess([], 0, b"[" * 10_000 + b"0" + b"]" * 10_000),
                    package,
                ],
            ),
            (
                "validate rootful Podman profile: Podman package identity is unavailable",
                [installed, info, subprocess.CompletedProcess([], 0, (sensitive + "!").encode())],
            ),
        )
        for expected, responses in cases:
            with (
                self.subTest(expected=expected),
                mock.patch.object(pathlib.Path, "is_file", return_value=False),
                mock.patch.object(HOSTED, "hosted_environment"),
                mock.patch.object(HOSTED, "native_timeout_control") as native,
                mock.patch.object(
                    HOSTED.subprocess, "run", side_effect=[*GNU_TIMEOUT_PREREQUISITE, *responses]
                ) as run,
                redirect_stderr(io.StringIO()) as diagnostics,
            ):
                self.assertEqual(HOSTED.main(["prepare", str(destination)]), 1)
                self.assertEqual(
                    diagnostics.getvalue(), f"hosted Podman preparation failed at {expected}\n"
                )
                self.assertFalse(destination.exists())
                self.assertEqual(run.call_count, len(GNU_TIMEOUT_PREREQUISITE) + len(responses))
                native.assert_not_called()

    def test_prepare_preserves_existing_evidence_on_write_refusal(self):
        destination = self.preparation_destination()
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"existing evidence")
        with (
            mock.patch.object(pathlib.Path, "is_file", return_value=True),
            mock.patch.object(HOSTED, "hosted_environment"),
            mock.patch.object(HOSTED, "native_timeout_control", return_value=MOCK_TIMEOUT),
            mock.patch.object(
                HOSTED.subprocess,
                "run",
                side_effect=[
                    *GNU_TIMEOUT_PREREQUISITE,
                    subprocess.CompletedProcess([], 0, json.dumps(AUTHORED).encode()),
                    subprocess.CompletedProcess([], 0, b"4.9.3+ds1"),
                ],
            ),
            redirect_stderr(io.StringIO()) as diagnostics,
        ):
            self.assertEqual(HOSTED.main(["prepare", str(destination)]), 1)
        self.assertEqual(
            diagnostics.getvalue(),
            "hosted Podman preparation failed at write outer Podman evidence: EEXIST\n",
        )
        self.assertEqual(destination.read_bytes(), b"existing evidence")

    def test_native_probe_is_mocked_and_uses_the_production_prefix(self):
        controller = pathlib.Path(__file__).with_name("hosted-generator-timeout-control.py")
        assignments = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in ast.parse(controller.read_text()).body
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        }
        self.assertEqual(assignments["PREFIX"], HOSTED.privileged_timeout_prefix(1))
        ast.parse(assignments["WORKER"])
        self.assertIn("controller_fd = os.pidfd_open(controller)", assignments["WORKER"])
        self.assertIn("assert identity(controller) == [controller, start]", assignments["WORKER"])
        self.assertIn("select.select([controller_fd], [], [])", assignments["WORKER"])
        for forbidden in ("monotonic", "sleep", "start_new_session"):
            self.assertNotIn(forbidden, assignments["WORKER"])
        process = mock.Mock(returncode=0)
        process.communicate.return_value = (json.dumps(MOCK_TIMEOUT).encode(), None)
        process.poll.return_value = 0
        with (
            mock.patch.object(HOSTED, "hosted_environment"),
            mock.patch.object(HOSTED.signal, "signal"),
            mock.patch.object(HOSTED.subprocess, "Popen", return_value=process) as spawn,
        ):
            observed = HOSTED.native_timeout_control()
        self.assertEqual(observed["descendants"], "sigkill-reaped")
        argv = spawn.call_args.args[0]
        self.assertEqual(argv[:6], HOSTED.privileged_timeout_prefix(6))
        self.assertEqual(argv[-6:], HOSTED.privileged_timeout_prefix(1))
        self.assertTrue(argv[-7].endswith("/scripts/hosted-generator-timeout-control.py"))
        process.communicate.assert_called_once()
        self.assertLessEqual(process.communicate.call_args.kwargs["timeout"], 9)

    def test_failed_native_probe_never_publishes_prerequisite_evidence(self):
        destination = self.preparation_destination()
        record = b"quadlet-root-timeout descendant-reap passed\n"
        proof = (json.dumps(MOCK_TIMEOUT, sort_keys=True) + "\n").encode("ascii")
        cases = (
            (1, record, "command exited 1 (controller stage descendant-reap, cleanup passed)"),
            (
                1,
                b"quadlet-root-timeout root-identity not-started\n",
                "command exited 1 (controller stage root-identity, cleanup not-started)",
            ),
            (
                1,
                b"quadlet-root-timeout final-cleanup failed\n",
                "command exited 1 (controller stage final-cleanup, cleanup failed)",
            ),
            (
                1,
                b"quadlet-root-timeout proof-emission passed\n",
                "command exited 1 (controller stage proof-emission, cleanup passed)",
            ),
            (1, b"quadlet-root-timeout root-identity passed\n", "command exited 1"),
            (1, b"quadlet-root-timeout subreaper passed\n", "command exited 1"),
            (1, b"quadlet-root-timeout setup failed\n", "command exited 1"),
            (1, b"quadlet-root-timeout descendant-reap not-started\n", "command exited 1"),
            (1, b"quadlet-root-timeout final-cleanup passed\n", "command exited 1"),
            (1, b"quadlet-root-timeout proof-emission failed\n", "command exited 1"),
            (1, b"quadlet-root-timeout complete passed\n", "command exited 1"),
            (1, b"fixture-private-output", "command exited 1"),
            (1, b"quadlet-root-timeout private-stage passed\n", "command exited 1"),
            (1, b"quadlet-root-timeout descendant-reap private-cleanup\n", "command exited 1"),
            (1, record + b"y", "command exited 1"),
            (1, record * 1024, "command exited 1"),
            (124, record, "command exited 124"),
            (1, proof, "command exited 1"),
            (0, record, "invalid or missing data"),
            (0, proof + record, "invalid or missing data"),
        )
        for status, raw, expected in cases:
            process = mock.Mock(returncode=status)
            process.communicate.return_value = (raw, b"fixture-private-stderr")
            process.poll.return_value = status
            with (
                self.subTest(status=status, expected=expected),
                mock.patch.object(pathlib.Path, "is_file", return_value=True),
                mock.patch.object(HOSTED, "hosted_environment"),
                mock.patch.object(HOSTED.signal, "signal"),
                mock.patch.object(HOSTED.subprocess, "Popen", return_value=process) as spawn,
                mock.patch.object(
                    HOSTED.subprocess,
                    "run",
                    side_effect=[
                        *GNU_TIMEOUT_PREREQUISITE,
                        subprocess.CompletedProcess([], 0, json.dumps(AUTHORED).encode()),
                        subprocess.CompletedProcess([], 0, b"4.9.3+ds1"),
                    ],
                ),
                redirect_stderr(io.StringIO()) as diagnostics,
            ):
                self.assertEqual(HOSTED.main(["prepare", str(destination)]), 1)
                self.assertEqual(spawn.call_args.kwargs["stderr"], subprocess.DEVNULL)
                self.assertEqual(
                    diagnostics.getvalue(),
                    f"hosted Podman preparation failed at verify root timeout control: {expected}\n",
                )
                self.assertLessEqual(len(diagnostics.getvalue()), 160)
                self.assertFalse(destination.exists())
                process.stdout.close.assert_called_once()
                process.wait.assert_not_called()

    def test_prepare_refuses_unreadable_host_identity_without_disclosing_path(self):
        with (
            mock.patch.object(
                pathlib.Path,
                "read_text",
                side_effect=PermissionError(
                    errno.EACCES, "fixture-private-error", "/fixture-private"
                ),
            ),
            mock.patch.object(HOSTED.subprocess, "run") as run,
            redirect_stderr(io.StringIO()) as diagnostics,
        ):
            self.assertEqual(
                HOSTED.main(["prepare", "target/release-evidence/outer-podman.json"]), 1
            )
        self.assertEqual(
            diagnostics.getvalue(),
            "hosted Podman preparation failed at check hosted runner: EACCES\n",
        )
        run.assert_not_called()

    def test_cancelled_native_probe_rejects_even_a_successful_mock_report(self):
        handlers = {}

        def handler(signum, callback):
            previous = handlers.get(signum, signal.SIG_DFL)
            handlers[signum] = callback
            return previous

        def completed(**_kwargs):
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            return json.dumps(MOCK_TIMEOUT).encode(), None

        process = mock.Mock(returncode=0)
        process.communicate.side_effect = completed
        process.poll.return_value = 0
        with (
            mock.patch.object(HOSTED, "hosted_environment"),
            mock.patch.object(HOSTED.signal, "signal", side_effect=handler),
            mock.patch.object(HOSTED.subprocess, "Popen", return_value=process),
        ):
            with self.assertRaises(ValueError):
                HOSTED.native_timeout_control()
        self.assertTrue(all(value == signal.SIG_DFL for value in handlers.values()))

    def test_pidfd_open_disappearance_during_collect_is_not_cleanup_failure(self):
        held = {}
        with (
            mock.patch.object(CONTROL, "children", return_value=[201]),
            mock.patch.object(CONTROL.os, "pidfd_open", side_effect=ProcessLookupError),
        ):
            CONTROL.collect(held, 100)
        self.assertEqual(held, {})

    def test_controller_refusal_reports_only_fixed_labels(self):
        with (
            mock.patch.object(CONTROL.subprocess, "Popen") as spawn,
            mock.patch.object(
                CONTROL.os, "write", side_effect=lambda _fd, line: len(line)
            ) as write,
        ):
            self.assertEqual(CONTROL.main(["fixture-private-argument"]), 1)
        self.assertEqual(
            write.call_args_list,
            [
                mock.call(2, b"root timeout self-control failed\n"),
                mock.call(1, b"quadlet-root-timeout root-identity not-started\n"),
            ],
        )
        spawn.assert_not_called()

    def test_controller_refusal_with_closed_stdout_pipe_exits_one(self):
        controller = pathlib.Path(__file__).with_name("hosted-generator-timeout-control.py")
        reader, writer = os.pipe()
        os.close(reader)
        try:
            # The invalid prefix exits before any UID, subreaper or subprocess check.
            result = subprocess.run(
                [sys.executable, "-I", "-B", str(controller), "fixture-private-argument"],
                stdin=subprocess.DEVNULL,
                stdout=writer,
                stderr=subprocess.PIPE,
                timeout=5,
            )
        finally:
            os.close(writer)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, b"root timeout self-control failed\n")

    def model_inner_timeout(
        self,
        *,
        cancel_at=None,
        exit_at=None,
        fail_cleanup=False,
        child_signal=signal.SIGKILL,
        before_write=None,
        worker_only_at=None,
    ):
        # Independent fake kernel/process observations. No sudo, prctl, pidfd,
        # signal, fork, /proc read or process launch is actually performed.
        live, reaped, killed, handlers = {200, 201, 202}, set(), [], {}
        state = {"clock": 0.0, "read": False, "cancelled": False}
        process = mock.Mock(pid=200, returncode=None)
        process.stdout.fileno.return_value = 55
        output = {1: io.BytesIO(), 2: io.BytesIO()}

        def write(fd, data):
            self.assertEqual(reaped, {200, 201, 202})
            process.stdout.close.assert_called_once()
            if before_write is not None:
                before_write(fd, data)
            return output[fd].write(data)

        def clock():
            value = state["clock"]
            state["clock"] += 0.05
            if cancel_at is not None and value >= cancel_at and not state["cancelled"]:
                state["cancelled"] = True
                handlers[signal.SIGTERM](signal.SIGTERM, None)
            if exit_at is not None and value >= exit_at:
                live.clear()
            if worker_only_at is not None and value >= worker_only_at:
                # The wrapper waited for its direct worker. The controller can
                # still observe and must clean the surviving adopted descendant.
                live.difference_update((200, 201))
                reaped.add(201)
            return value

        def descendants(pid):
            if pid == 100:
                return ([200] if 200 not in reaped else []) + [
                    p for p in (201, 202) if p not in reaped and p - 1 not in live
                ]
            if pid in (200, 201):
                return [pid + 1] if pid + 1 not in reaped and pid in live else []
            return []

        def ready(readers, *_args):
            if readers == [process.stdout]:
                return ([process.stdout] if not state["read"] else []), [], []
            descriptor = readers[0]
            return ([descriptor] if descriptor - 1000 not in live else []), [], []

        def read(_descriptor, _limit):
            state["read"] = True
            return b'{"uid":0,"worker":[201,2010],"child":[202,2020]}\n'

        def send(descriptor, signum):
            self.assertIn(descriptor, (1200, 1201, 1202))
            self.assertEqual(signum, signal.SIGKILL)
            killed.append((descriptor, state["clock"]))
            live.discard(descriptor - 1000)

        def wait(pid, _options):
            if pid in live or pid in reaped:
                raise ChildProcessError
            reaped.add(pid)
            return pid, child_signal if pid == 202 else signal.SIGKILL

        def poll():
            if 200 not in live:
                process.returncode = 137 if worker_only_at is not None else -signal.SIGKILL
                reaped.add(200)
            return process.returncode

        process.poll.side_effect = poll
        original_cleanup = CONTROL.cleanup

        def cleanup(*args):
            original_cleanup(*args)
            if fail_cleanup:
                raise OSError("fixture-private-cleanup")

        with (
            mock.patch.object(CONTROL.ctypes, "CDLL") as library,
            mock.patch.object(CONTROL.os, "getuid", return_value=0),
            mock.patch.object(CONTROL.os, "geteuid", return_value=0),
            mock.patch.object(CONTROL.os, "getpid", return_value=100),
            mock.patch.object(CONTROL.os, "pidfd_open", side_effect=lambda pid: pid + 1000),
            mock.patch.object(CONTROL.os, "close"),
            mock.patch.object(CONTROL.os, "set_blocking"),
            mock.patch.object(CONTROL.os, "read", side_effect=read),
            mock.patch.object(CONTROL.os, "write", side_effect=write),
            mock.patch.object(CONTROL.os, "waitpid", side_effect=wait),
            mock.patch.object(CONTROL, "identity", side_effect=lambda pid: pid * 10),
            mock.patch.object(CONTROL, "children", side_effect=descendants),
            mock.patch.object(CONTROL.select, "select", side_effect=ready),
            mock.patch.object(
                CONTROL.signal,
                "signal",
                side_effect=lambda sig, handler: handlers.update({sig: handler}),
            ),
            mock.patch.object(CONTROL.signal, "pidfd_send_signal", side_effect=send),
            mock.patch.object(CONTROL.time, "monotonic", side_effect=clock),
            mock.patch.object(CONTROL.time, "sleep"),
            mock.patch.object(CONTROL.subprocess, "Popen", return_value=process),
            mock.patch.object(CONTROL, "cleanup", side_effect=cleanup),
        ):
            library.return_value.prctl.return_value = 0
            status = CONTROL.main(CONTROL.PREFIX)
        expected_cleanup = {1200, 1201, 1202} if exit_at is None else set()
        if worker_only_at is not None:
            expected_cleanup = {1202}
        self.assertEqual({fd for fd, _when in killed}, expected_cleanup)
        self.assertTrue(all(when < 5.5 for _fd, when in killed))
        self.assertEqual(reaped, {200, 201, 202})
        self.assertFalse(live)
        self.assertLess(state["clock"], 5.5)
        process.stdout.close.assert_called_once()
        return status, output[1].getvalue().decode("ascii"), output[2].getvalue().decode("ascii")

    def test_observed_timeout_preserves_success_evidence(self):
        status, output, errors = self.model_inner_timeout(exit_at=3.0)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        evidence = json.loads(output)
        self.assertIn(evidence.pop("elapsed_ms"), range(2500, 4000))
        self.assertEqual(evidence, {k: v for k, v in MOCK_TIMEOUT.items() if k != "elapsed_ms"})

    def test_controller_distinguishes_wrong_child_wait_status(self):
        self.assertEqual(
            self.model_inner_timeout(exit_at=3.0, child_signal=signal.SIGTERM),
            (
                1,
                "quadlet-root-timeout descendant-reap passed\n",
                "root timeout self-control failed\n",
            ),
        )

    def test_ineffective_inner_timeout_fails_and_uses_reserved_exact_cleanup(self):
        for worker_only_at in (None, 3.011):
            with self.subTest(worker_only_at=worker_only_at):
                self.assertEqual(
                    self.model_inner_timeout(worker_only_at=worker_only_at),
                    (
                        1,
                        "quadlet-root-timeout elapsed-window passed\n",
                        "root timeout self-control failed\n",
                    ),
                )

    def test_late_cancel_fails_and_reaps_inside_the_original_deadline(self):
        self.assertEqual(
            self.model_inner_timeout(cancel_at=3.7),
            (1, "quadlet-root-timeout cancelled passed\n", "root timeout self-control failed\n"),
        )

    def test_cleanup_failure_preserves_initial_diagnostic_and_fails_closed(self):
        self.assertEqual(
            self.model_inner_timeout(fail_cleanup=True),
            (
                1,
                "quadlet-root-timeout elapsed-window failed\n",
                "root timeout self-control failed\n",
            ),
        )
        self.assertEqual(
            self.model_inner_timeout(exit_at=3.0, fail_cleanup=True),
            (
                1,
                "quadlet-root-timeout final-cleanup failed\n",
                "root timeout self-control failed\n",
            ),
        )

    def test_diagnostic_write_errors_preserve_exit_and_cleanup(self):
        with mock.patch.object(CONTROL.sys, "stdout") as stream:
            write_error = mock.Mock(
                side_effect=[OSError(errno.EBADF, "fixture-private-fd"), BrokenPipeError]
            )
            self.assertEqual(self.model_inner_timeout(before_write=write_error), (1, "", ""))
        self.assertEqual(
            write_error.call_args_list,
            [
                mock.call(2, b"root timeout self-control failed\n"),
                mock.call(1, b"quadlet-root-timeout elapsed-window passed\n"),
            ],
        )
        stream.write.assert_not_called()
        stream.flush.assert_not_called()

    def test_failed_proof_write_reports_distinct_stage_after_cleanup(self):
        def fail_proof(fd, data):
            if fd == 1 and data.startswith(b"{"):
                raise BrokenPipeError(errno.EPIPE, "fixture-private-proof")

        self.assertEqual(
            self.model_inner_timeout(exit_at=3.0, before_write=fail_proof),
            (
                1,
                "quadlet-root-timeout proof-emission passed\n",
                "root timeout self-control failed\n",
            ),
        )

    def test_short_proof_write_cannot_return_success(self):
        def completed(_prefix, diagnostic):
            diagnostic["cleanup"] = "passed"
            return MOCK_TIMEOUT

        with (
            mock.patch.object(CONTROL, "run", side_effect=completed),
            mock.patch.object(CONTROL.os, "write", side_effect=[1, 0, 0]) as write,
        ):
            self.assertEqual(CONTROL.main(CONTROL.PREFIX), 1)
        self.assertEqual(
            write.call_args_list,
            [
                mock.call(1, (json.dumps(MOCK_TIMEOUT, sort_keys=True) + "\n").encode("ascii")),
                mock.call(2, b"root timeout self-control failed\n"),
                mock.call(1, b"quadlet-root-timeout proof-emission passed\n"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
