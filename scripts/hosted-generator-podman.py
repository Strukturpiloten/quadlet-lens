#!/usr/bin/env python3
"""Explicit rootful hosted Podman prerequisite/launcher; never a Docker fallback."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import pathlib
import re
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Mapping
from contextlib import contextmanager


class Rejected(ValueError):
    """A refusal with a fixed message written by this launcher."""


class PreparationFailed(Exception):
    """A preparation stage and a cause safe for hosted logs."""


GNU_TIMEOUT = "/usr/bin/gnutimeout"
GNU_PREREQUISITE_SECONDS = 7
GNU_OWNERSHIP_SECONDS = 4
PODMAN_INSTALL_WATCHDOG_SECONDS = 85
PREINSTALLED_PODMAN_RESERVE_SECONDS = 10
PREPARATION_WATCHDOG_SECONDS = 120
PREPARATION_OVERHEAD_SECONDS = 4
PODMAN_PACKAGE_SECONDS = 3
ROOT_CONTROL_WATCHDOG_SECONDS = 9
STARTUP_WATCHDOG_MARGIN_SECONDS = 4  # Two seconds each for kill grace and wrapper overhead.


# Only accept stage/cleanup pairs consistent with the controller's execution order.
ROOT_TIMEOUT_FAILURE = re.compile(
    rb"quadlet-root-timeout (?:"
    rb"(?:root-identity|subreaper|setup) not-started|"
    rb"(?:inner-launch|process-custody|observation|worker-report|cancelled|elapsed-window|"
    rb"inner-exit|descendant-reap|residual-process) (?:failed|passed)|"
    rb"final-cleanup failed|proof-emission passed)\n"
)


def require(value: bool, message: str) -> None:
    if not value:
        raise Rejected(message)


@contextmanager
def preparation_stage(stage: str):
    # Subprocess exceptions can carry command arguments and captured streams.
    # Parser and I/O exceptions can include input values and host paths.
    try:
        yield
    except Rejected as error:
        raise PreparationFailed(f"{stage}: {error}") from None
    except subprocess.TimeoutExpired:
        raise PreparationFailed(f"{stage}: command timed out") from None
    except subprocess.CalledProcessError as error:
        status = error.returncode
        reason = f"killed by signal {-status}" if status < 0 else f"command exited {status}"
        raise PreparationFailed(f"{stage}: {reason}") from None
    except subprocess.SubprocessError:
        raise PreparationFailed(f"{stage}: subprocess failure") from None
    except OSError as error:
        reason = errno.errorcode.get(error.errno or 0, "I/O failure")
        raise PreparationFailed(f"{stage}: {reason}") from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise PreparationFailed(f"{stage}: invalid or missing data") from None


def hosted_environment(environment: Mapping[str, str], release: str) -> None:
    require(
        environment.get("GITHUB_ACTIONS") == "true" and environment.get("RUNNER_OS") == "Linux",
        "hosted launcher requires a Linux GitHub Actions runner",
    )
    fields = dict(line.split("=", 1) for line in release.splitlines() if "=" in line)
    require(
        fields.get("ID", "").strip('"') == "ubuntu"
        and re.fullmatch(r"[0-9]{2}\.[0-9]{2}", fields.get("VERSION_ID", "").strip('"'))
        is not None,
        "hosted launcher requires the workflow's Ubuntu prerequisite",
    )


def require_gnu_timeout(seconds: float) -> None:
    report = subprocess.run(
        [GNU_TIMEOUT, "--version"],
        env={**os.environ, "LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=seconds,
    ).stdout
    require(
        re.fullmatch(
            rb"(?:gnu)?timeout \(GNU coreutils\) [0-9]{1,3}(?:\.[0-9]{1,3}){1,2}",
            report.partition(b"\n")[0],
        )
        is not None,
        "GNU coreutils timeout identity is unavailable",
    )


def timeout_prerequisite_state() -> bytes:
    stamps = []
    for path in (
        GNU_TIMEOUT,
        "/var/lib/dpkg/status",
        "/var/lib/dpkg/info",
        "/var/lib/dpkg/updates",
        "/var/lib/dpkg/diversions",
    ):
        try:
            current = os.stat(path)
        except FileNotFoundError:
            if path != "/var/lib/dpkg/diversions":
                raise
            stamps.append(None)
        else:
            stamps.append(
                (
                    current.st_dev,
                    current.st_ino,
                    current.st_size,
                    current.st_mtime_ns,
                    current.st_ctime_ns,
                )
            )
    return (json.dumps(stamps) + "\n").encode("ascii")


def timeout_receipt_path() -> pathlib.Path:
    run = f"generator-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    require(
        re.fullmatch(r"generator-[0-9]+-[0-9]+", run) is not None
        and len(run) <= 80
        and run == os.environ.get("QUADLET_LENS_GENERATOR_RUN_ID"),
        "invalid hosted generator run identity",
    )
    directory = pathlib.Path(os.environ["RUNNER_TEMP"])
    require(directory.is_absolute(), "invalid hosted runner temporary directory")
    return directory / f"quadlet-lens-timeout-prepared-{run}"


def verify_gnu_timeout_prerequisite(
    deadline: float | None = None, *, ownership_seconds: int = GNU_OWNERSHIP_SECONDS
) -> bytes:
    def allowance(limit: int) -> float:
        if deadline is None:
            return limit
        remaining = deadline - time.monotonic()
        require(remaining > 0, "GNU timeout prerequisite budget exhausted")
        return min(limit, remaining)

    dpkg = ["/usr/bin/dpkg-query", "--admindir=/var/lib/dpkg"]
    environment = {**os.environ, "LC_ALL": "C"}
    with preparation_stage("read GNU timeout prerequisite state"):
        before = timeout_prerequisite_state()
    with preparation_stage("read installed GNU timeout package"):
        status = subprocess.run(
            [
                *dpkg,
                "--show",
                "--showformat=${binary:Package} ${db:Status-Status} ${db:Status-Eflag}\\n",
                "gnu-coreutils",
            ],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=allowance(1),
        ).stdout
        installed = re.fullmatch(rb"(gnu-coreutils(?::[a-z0-9-]+)?) installed ok\n", status)
        if installed is None:
            raise Rejected("one installed Ubuntu gnu-coreutils package is required")
    with preparation_stage("verify GNU timeout ownership"):
        # A package file list cannot exclude another owner. Search the exact
        # path and refuse any extra owners or diversion records.
        owner = subprocess.run(
            [*dpkg, "--search", GNU_TIMEOUT],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=allowance(ownership_seconds),
        ).stdout
        require(
            owner == installed[1] + b": " + os.fsencode(GNU_TIMEOUT) + b"\n",
            "Ubuntu gnu-coreutils must be the unique undiverted owner of the hosted timeout",
        )
    with preparation_stage("verify GNU timeout version"):
        require_gnu_timeout(allowance(2))
        require(
            before == timeout_prerequisite_state(),
            "GNU timeout prerequisite changed during verification",
        )
    return before


def require_prepared_gnu_timeout() -> None:
    receipt = timeout_receipt_path()
    state = timeout_prerequisite_state()
    expected = receipt.name.encode("ascii") + b"\n" + state
    with open(
        os.open(receipt, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb", buffering=0
    ) as source:
        require(stat.S_ISREG(os.fstat(source.fileno()).st_mode), "invalid GNU timeout receipt")
        require(
            source.read(len(expected) + 1) == expected,
            "GNU timeout preparation is stale or incomplete",
        )
    require_gnu_timeout(1)
    require(
        state == timeout_prerequisite_state(), "GNU timeout prerequisite changed after preparation"
    )


def privileged_timeout_prefix(seconds: int) -> list[str]:
    return [
        "/usr/bin/sudo",
        "-n",
        GNU_TIMEOUT,
        "--signal=TERM",
        "--kill-after=2s",
        f"{seconds}s",
    ]


def command(arguments: list[str], environment: Mapping[str, str]) -> list[str]:
    require(
        bool(arguments) and arguments[0] in {"run", "ps", "inspect", "rm", "info", "version"},
        "unsupported hosted Podman operation",
    )
    seconds = {"ps": 16, "inspect": 6, "rm": 6, "info": 8, "version": 8}.get(arguments[0])
    if seconds is None:
        value = environment.get("QUADLET_LENS_ENGINE_RUN_TIMEOUT_SECONDS", "1800")
        require(value in {"1800", "240"}, "invalid hosted generator command budget")
        seconds = int(value)
    return podman_command(arguments, seconds)


def podman_command(arguments: list[str], seconds: int) -> list[str]:
    # Timeout shares Podman's root privileges; an outer unprivileged timeout
    # alone cannot reliably terminate a privileged child behind sudo.
    return [*privileged_timeout_prefix(seconds), "/usr/bin/podman", "--remote=false", *arguments]


def native_timeout_control() -> dict:
    """Actually exercise UID-0 timeout enforcement, only during hosted prepare."""
    hosted_environment(os.environ, pathlib.Path("/etc/os-release").read_text(encoding="utf-8"))
    controller = pathlib.Path(__file__).with_name("hosted-generator-timeout-control.py")
    controller_digest = hashlib.sha256(controller.read_bytes()).hexdigest()
    started = time.monotonic()
    deadline = (
        started + ROOT_CONTROL_WATCHDOG_SECONDS
    )  # Root backstop: six seconds plus two-second kill grace; one for launch/reap.
    cancelled = False
    previous = {}

    def cancel(_signum, _frame):
        nonlocal cancelled
        cancelled = True

    process = None
    try:
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            previous[signum] = signal.signal(signum, cancel)
        process = subprocess.Popen(
            [
                *privileged_timeout_prefix(6),
                "/usr/bin/python3",
                "-I",
                "-B",
                str(controller),
                *privileged_timeout_prefix(1),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        raw, _ = process.communicate(timeout=max(0.001, deadline - time.monotonic()))
        require(not cancelled, "root timeout control cancelled")
        require(time.monotonic() < deadline, "root timeout control exceeded its deadline")
        status = process.returncode
        if status is not None and status != 0:
            if status == 1 and len(raw) <= 64 and ROOT_TIMEOUT_FAILURE.fullmatch(raw):
                _, stage, cleanup = raw.decode("ascii").split()
                raise Rejected(f"command exited 1 (controller stage {stage}, cleanup {cleanup})")
            raise subprocess.CalledProcessError(status, "root timeout control")
        require(status == 0 and len(raw) <= 4096, "invalid root timeout control output")
        actual = json.loads(raw)
        require(
            set(actual) == {"schema", "result", "uid", "descendants", "elapsed_ms"}
            and actual["schema"] == 1
            and actual["result"] == "passed"
            and type(actual["uid"]) is int
            and actual["uid"] == 0
            and actual["descendants"] == "sigkill-reaped"
            and type(actual["elapsed_ms"]) is int
            and 2500 <= actual["elapsed_ms"] < 4000,
            "native root timeout evidence unavailable",
        )
        require(
            hashlib.sha256(controller.read_bytes()).hexdigest() == controller_digest,
            "root timeout controller changed",
        )
        return {**actual, "controller_sha256": controller_digest}
    finally:
        try:
            if process is not None:
                # Never send unprivileged arbitrary kills at root descendants.
                # The fixed controller cleans exact pidfd-owned children; its
                # original root backstop remains authoritative on cancellation.
                if process.poll() is None:
                    process.wait(timeout=max(0.001, deadline - time.monotonic()))
                if process.stdout is not None:
                    process.stdout.close()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)


def profile(raw: bytes, package: str) -> dict:
    actual = json.loads(raw)
    host = actual["host"]
    require(
        host["os"] == "linux"
        and host["security"]["rootless"] is False
        and host["serviceIsRemote"] is False,
        "hosted Podman must be local and rootful",
    )
    version = actual["version"]["Version"]
    require(
        isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) is not None,
        "Podman version is unavailable",
    )
    require(
        re.fullmatch(r"[A-Za-z0-9.+:~_-]{1,128}", package) is not None,
        "Podman package identity is unavailable",
    )
    runtime = host["ociRuntime"]
    require(
        isinstance(runtime["name"], str) and isinstance(runtime["version"], str),
        "OCI runtime identity is unavailable",
    )
    return {
        "schema": 1,
        "engine": "podman",
        "version": version,
        "package": package,
        "rootless": False,
        "remote": False,
        "oci_runtime": runtime["name"],
        "oci_runtime_version": runtime["version"],
        "installation": "ubuntu-signed-apt-prerequisite",
    }


def prepare(destination: pathlib.Path) -> None:
    startup_deadline = (
        time.monotonic()
        + PREPARATION_WATCHDOG_SECONDS
        - PREPARATION_OVERHEAD_SECONDS
        - PODMAN_PACKAGE_SECONDS
        - ROOT_CONTROL_WATCHDOG_SECONDS
    )
    with preparation_stage("check evidence destination"):
        require(
            destination == pathlib.Path("target/release-evidence/outer-podman.json"),
            "invalid prerequisite output",
        )
    with preparation_stage("reset GNU timeout preparation receipt"):
        receipt = timeout_receipt_path()
        receipt.unlink(missing_ok=True)
    with preparation_stage("plan Podman prerequisite budget"):
        podman = pathlib.Path("/usr/bin/podman")
        install_reserved = not podman.is_file()
    ownership_seconds = GNU_OWNERSHIP_SECONDS
    if not install_reserved:
        # Reuse the APT watchdog budget while retaining extra setup headroom.
        ownership_seconds += PODMAN_INSTALL_WATCHDOG_SECONDS - PREINSTALLED_PODMAN_RESERVE_SECONDS
    prerequisite_started = time.monotonic()
    timeout_state = verify_gnu_timeout_prerequisite(ownership_seconds=ownership_seconds)
    prerequisite_elapsed = time.monotonic() - prerequisite_started

    def require_current_timeout_prerequisite() -> None:
        require(
            timeout_state == timeout_prerequisite_state(),
            "GNU timeout prerequisite changed during preparation",
        )

    installed_podman = False
    with preparation_stage("install Podman prerequisite"):
        if not podman.is_file():
            require(install_reserved, "Podman is missing without a reserved installation budget")
            # Ubuntu's signed APT archive owns package versions/integrity. This is
            # a documented host-prerequisite exception, not an inner generator pin.
            require_current_timeout_prerequisite()
            subprocess.run(
                [
                    *privileged_timeout_prefix(80),
                    "/bin/sh",
                    "-ceu",
                    "apt-get update && apt-get install --yes --no-install-recommends podman",
                ],
                check=True,
                timeout=PODMAN_INSTALL_WATCHDOG_SECONDS,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            installed_podman = True
    if installed_podman:
        with preparation_stage("read GNU timeout prerequisite state after APT"):
            recheck_timeout = timeout_state != timeout_prerequisite_state()
        if recheck_timeout:
            timeout_state = verify_gnu_timeout_prerequisite(
                time.monotonic() + GNU_PREREQUISITE_SECONDS - prerequisite_elapsed
            )
    with preparation_stage("read rootful Podman info"):
        require_current_timeout_prerequisite()
        # Round down so the enclosing watchdog cannot spend the downstream reserve.
        startup_watchdog = int(startup_deadline - time.monotonic())
        startup_seconds = startup_watchdog - STARTUP_WATCHDOG_MARGIN_SECONDS
        require(startup_seconds > 0, "Podman startup budget exhausted")
        raw = subprocess.run(
            podman_command(["info", "--format", "json"], startup_seconds),
            check=True,
            timeout=startup_watchdog,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ).stdout
    with preparation_stage("read Podman package identity"):
        package = subprocess.run(
            ["/usr/bin/dpkg-query", "--show", "--showformat=${Version}", "podman"],
            check=True,
            timeout=PODMAN_PACKAGE_SECONDS,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ).stdout.decode("ascii")
    with preparation_stage("validate rootful Podman profile"):
        metadata = profile(raw, package)
    with preparation_stage("verify root timeout control"):
        require_current_timeout_prerequisite()
        metadata["timeout_self_control"] = native_timeout_control()
    with preparation_stage("write outer Podman evidence"):
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("x", encoding="utf-8") as output:
            json.dump(metadata, output, sort_keys=True)
            output.write("\n")
    with preparation_stage("publish GNU timeout preparation receipt"):
        require_current_timeout_prerequisite()
        with receipt.open("xb") as output:
            output.write(receipt.name.encode("ascii") + b"\n" + timeout_state)


def main(arguments: list[str]) -> int:
    try:
        if len(arguments) == 2 and arguments[0] == "prepare":
            with preparation_stage("check hosted runner"):
                hosted_environment(
                    os.environ, pathlib.Path("/etc/os-release").read_text(encoding="utf-8")
                )
            prepare(pathlib.Path(arguments[1]))
        else:
            hosted_environment(
                os.environ, pathlib.Path("/etc/os-release").read_text(encoding="utf-8")
            )
            argv = command(arguments, os.environ)
            require_prepared_gnu_timeout()
            os.execv(argv[0], argv)
        return 0
    except PreparationFailed as error:
        print(f"hosted Podman preparation failed at {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("hosted Podman prerequisite/operation failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
