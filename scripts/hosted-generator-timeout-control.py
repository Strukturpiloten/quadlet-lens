#!/usr/bin/env python3
"""Closed hosted-only root timeout self-control, not a general process launcher."""

import ctypes
import json
import os
import pathlib
import select
import signal
import subprocess
import sys
import time

WORKER = r"""
import json, os, select, signal, sys
assert os.getuid() == os.geteuid() == 0
signal.signal(signal.SIGTERM, signal.SIG_IGN)
def identity(pid):
    raw = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
    return [pid, int(raw[19])]
controller, start = int(sys.argv[1]), int(sys.argv[2])
controller_fd = os.pidfd_open(controller)
assert identity(controller) == [controller, start]
assert not select.select([controller_fd], [], [], 0)[0]
child = os.fork()
if child == 0:
    pass
else:
    print(json.dumps({"uid": os.geteuid(), "worker": identity(os.getpid()), "child": identity(child)}), flush=True)
# No elapsed-time self-expiry: only the exact retained controller's death
# triggers this lifetime backstop. Both sides of fork retain the same pidfd.
select.select([controller_fd], [], [])
os.kill(os.getpid(), signal.SIGKILL)
"""

PREFIX = ["/usr/bin/sudo", "-n", "/usr/bin/timeout", "--signal=TERM", "--kill-after=2s", "1s"]


def identity(pid):
    raw = pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    uid = next(
        line.split()[1:]
        for line in pathlib.Path(f"/proc/{pid}/status").read_text().splitlines()
        if line.startswith("Uid:")
    )
    if uid != ["0", "0", "0", "0"]:
        raise ValueError("non-root probe process")
    return int(raw[19])


def children(pid):
    return [
        int(value) for value in pathlib.Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    ]


def remember(held, pid):
    if pid in held:
        return
    descriptor = os.pidfd_open(pid)
    try:
        start = identity(pid)
    except BaseException:
        os.close(descriptor)
        raise
    held[pid] = (start, descriptor)


def collect(held, pid):
    for child in children(pid):
        try:
            remember(held, child)
            if len(held) > 12:
                raise ValueError("unexpected probe process count")
            collect(held, child)
        except (FileNotFoundError, ProcessLookupError):
            # /proc children can race both disappearance and pidfd_open ESRCH.
            pass


def cleanup(held, deadline, reap):
    while time.monotonic() < deadline:
        collect(held, os.getpid())
        for _start, descriptor in held.values():
            if not select.select([descriptor], [], [], 0)[0]:
                try:
                    signal.pidfd_send_signal(descriptor, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        reap()
        if not children(os.getpid()) and time.monotonic() < deadline:
            return
        time.sleep(0.01)
    raise ValueError("probe cleanup incomplete")


def observed_state(pid, held, reaped):
    if pid in reaped:
        status = reaped[pid]
        if os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL:
            return "sigkill"
        return "other-wait"
    if pid in held:
        try:
            return "exited" if select.select([held[pid][1]], [], [], 0)[0] else "alive"
        except (OSError, ValueError):
            pass
    return "unknown"


def run(prefix, diagnostic, observe=False):
    if prefix != PREFIX or os.getuid() != 0 or os.geteuid() != 0:
        raise ValueError("closed root probe only")
    # This controller creates only the fixed timeout tree. Adoption permits
    # actual waitpid SIGKILL evidence for the worker and its descendant.
    diagnostic["stage"] = "subreaper"
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise OSError("subreaper unavailable")
    diagnostic["stage"] = "setup"
    started = time.monotonic()
    deadline = started + 5.5
    observation_deadline = started + 4.0  # Reserve 1.5s for exact failure cleanup/reaping.
    cancelled = False

    def cancel(_signum, _frame):
        nonlocal cancelled
        cancelled = True

    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, cancel)
    held, reaped = {}, {}
    process = None
    inner_status_ms = report_ms = "unknown"
    worker = descendant = None
    elapsed = None

    def reap():
        nonlocal inner_status_ms
        for pid in held:
            if process is not None and pid == process.pid:
                continue
            try:
                actual, status = os.waitpid(pid, os.WNOHANG)
                if actual:
                    reaped[pid] = status
            except ChildProcessError:
                pass
        if process is not None:
            status = process.poll()
            if observe and inner_status_ms == "unknown" and status is not None:
                inner_status_ms = int((time.monotonic() - started) * 1000)

    try:
        diagnostic["stage"] = "inner-launch"
        process = subprocess.Popen(
            [
                *prefix,
                "/usr/bin/python3",
                "-I",
                "-B",
                "-c",
                WORKER,
                str(os.getpid()),
                str(identity(os.getpid())),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        diagnostic["stage"] = "process-custody"
        remember(held, process.pid)
        assert process.stdout is not None
        os.set_blocking(process.stdout.fileno(), False)
        raw = bytearray()
        observed = None
        diagnostic["stage"] = "observation"
        while time.monotonic() < observation_deadline:
            if cancelled:
                diagnostic["stage"] = "cancelled"
                raise ValueError("probe cancelled")
            collect(held, os.getpid())
            if select.select([process.stdout], [], [], 0.01)[0]:
                raw.extend(os.read(process.stdout.fileno(), 4097 - len(raw)))
                if len(raw) > 4096:
                    diagnostic["stage"] = "worker-report"
                    raise ValueError("probe output exceeded bound")
                if observed is None and b"\n" in raw:
                    diagnostic["stage"] = "worker-report"
                    observed = json.loads(raw)
                    diagnostic["stage"] = "process-custody"
                    collect(held, os.getpid())
                    diagnostic["stage"] = "worker-report"
                    if set(observed) != {"uid", "worker", "child"} or observed["uid"] != 0:
                        raise ValueError("probe identity unavailable")
                    diagnostic["stage"] = "process-custody"
                    for pid, start in (observed["worker"], observed["child"]):
                        if pid not in held or held[pid][0] != start:
                            raise ValueError("probe custody unavailable")
                    if observe:
                        worker, descendant = observed["worker"][0], observed["child"][0]
                        report_ms = int((time.monotonic() - started) * 1000)
                    diagnostic["stage"] = "observation"
            reap()
            if process.returncode is not None and not children(os.getpid()):
                break
        elapsed = time.monotonic() - started
        if observed is None:
            diagnostic["stage"] = "worker-report"
            raise ValueError("root timeout result unavailable")
        if cancelled:
            diagnostic["stage"] = "cancelled"
            raise ValueError("root timeout result unavailable")
        if not 2.5 <= elapsed < 4.0:
            diagnostic["stage"] = "elapsed-window"
            raise ValueError("root timeout result unavailable")
        if process.returncode not in (137, -signal.SIGKILL):
            diagnostic["stage"] = "inner-exit"
            raise ValueError("root timeout result unavailable")
        diagnostic["stage"] = "descendant-reap"
        for pid, _start in (observed["worker"], observed["child"]):
            status = reaped.get(pid)
            if (
                status is None
                or not os.WIFSIGNALED(status)
                or os.WTERMSIG(status) != signal.SIGKILL
            ):
                raise ValueError("root descendant SIGKILL/reaping unavailable")
        diagnostic["stage"] = "residual-process"
        if any(
            not select.select([descriptor], [], [], 0)[0] for _start, descriptor in held.values()
        ):
            raise ValueError("root probe process remains")
        diagnostic["stage"] = "final-cleanup"
        return {
            "schema": 1,
            "result": "passed",
            "uid": 0,
            "descendants": "sigkill-reaped",
            "elapsed_ms": round(elapsed * 1000),
        }
    finally:
        diagnostic["cleanup"] = "failed"
        try:
            if observe and elapsed is not None:
                status = process.returncode if process is not None else None
                diagnostic["observation"] = (
                    f"observe elapsed_ms={int(elapsed * 1000)} report_ms={report_ms} "
                    f"inner_status={status if status is not None else 'unknown'} "
                    f"inner_status_ms={inner_status_ms} worker={observed_state(worker, held, reaped)} "
                    f"descendant={observed_state(descendant, held, reaped)}\n"
                )
        finally:
            try:
                cleanup(held, deadline, reap)
            finally:
                if process is not None and process.stdout is not None:
                    process.stdout.close()
                for _start, descriptor in held.values():
                    os.close(descriptor)
        diagnostic["cleanup"] = "passed"


def write_failure_line(fd: int, line: bytes) -> None:
    # Leave no buffered output for interpreter shutdown, even on a broken pipe.
    try:
        os.write(fd, line)
    except OSError:
        pass


def main(prefix):
    diagnostic = {"stage": "root-identity", "cleanup": "not-started"}
    observe = prefix[:1] == ["--diagnostic"]
    try:
        evidence = run(prefix[1:] if observe else prefix, diagnostic, observe)
        diagnostic["stage"] = "proof-emission"
        proof = (json.dumps(evidence, sort_keys=True) + "\n").encode("ascii")
        if os.write(1, proof) != len(proof):
            raise OSError("incomplete root timeout proof write")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        write_failure_line(2, b"root timeout self-control failed\n")
        record = f"quadlet-root-timeout {diagnostic['stage']} {diagnostic['cleanup']}\n"
        record += diagnostic.get("observation", "")
        write_failure_line(1, record.encode("ascii"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
