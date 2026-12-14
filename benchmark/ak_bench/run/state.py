import fcntl
import json
import os
import socket
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from ak_bench.errors import BenchConfigError, DeploymentLocked
from ak_bench.hosts.host import Deployment, RunInfo
from ak_bench.hosts.registry import HostRegistry
from ak_bench.results.common.keyed_csv import KeyedCsv
from ak_bench.results.common.layout import ResultsLayout
from ak_bench.run.run_log import RunLog


class DeploymentState:
    """state.json in the deployment directory. Mode 0600: it holds the auth secret until finish."""

    def __init__(self, path: Path):
        self.path = Path(path)

    @classmethod
    def locate(cls, results_root: Path, deployment_id: str) -> "DeploymentState":
        """Run ids, host and mode contain no '-', so the id splits into exactly three parts."""
        parts = deployment_id.split("-")
        if len(parts) != 3:
            raise BenchConfigError(f"deployment id '{deployment_id}' is not <run-id>-<host>-<mode>")
        run_id, host, mode = parts
        platform = HostRegistry.get(host).platform
        path = ResultsLayout(results_root, run_id).deployment_dir(platform, host, mode) / "state.json"
        if not path.exists():
            raise BenchConfigError(f"no deployment '{deployment_id}': {path} not found")
        return cls(path)

    @classmethod
    def create(cls, path: Path, data: dict[str, Any]) -> "DeploymentState":
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".state.", suffix=".tmp")  # created 0600
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
            os.link(tmp, path)  # atomic and exclusive: no one ever reads a half-written state.json
        except FileExistsError as e:
            raise BenchConfigError(f"{path} already exists") from e
        finally:
            os.unlink(tmp)
        return cls(path)

    @contextmanager
    def update(self) -> Iterator[dict[str, Any]]:
        """Read-modify-write under an exclusive flock on state.json.lock; nothing is written if the body raises."""
        with self.path.with_name("state.json.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # released when the file closes
            data = self.read()
            yield data
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".state.", suffix=".tmp")  # created 0600
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, self.path)

    def read(self) -> dict[str, Any]:
        return json.loads(self.path.read_text())

    def deployment(self) -> Deployment:
        return Deployment.from_json(self.read()["deployment"])

    def steps_not_read(self) -> list[str]:
        """Steps whose per-step data after-all-steps hasn't read: those that ended after after_all_steps_at, or all of them."""
        data = self.read()
        read_at = data.get("after_all_steps_at")
        return [k for k, s in data["steps"].items() if not read_at or datetime.fromisoformat(s["ended"]) > datetime.fromisoformat(read_at)]

    def run_info(self) -> RunInfo:
        data = self.read()
        return RunInfo(data["run_id"], data["deployment_id"], data["host"], data["platform"], data["mode"])


class DeploymentLock:
    """One command at a time per deployment: the lock in state.json (process id + machine), taken by every command
    that works on a deployment. Also a context manager: acquire on enter, release on every exit; on Ctrl-C it also logs
    that the deployment may still be running, since nothing is torn down then."""

    def __init__(self, state: DeploymentState, run_log: RunLog, command: str):
        self.state = state
        self.run_log = run_log
        self.command = command

    def acquire(self) -> None:
        """DeploymentLocked while another live process (or another machine) holds it. A dead local holder is taken over."""
        with self.state.update() as data:
            held = data.get("lock")
            if held:
                if held["host"] != socket.gethostname() or self._alive(held["pid"]):
                    raise DeploymentLocked(self._describe(held))
                self.run_log.warning(f"took over stale deployment lock of pid {held['pid']} since {held['since']}")
            data["lock"] = {"pid": os.getpid(), "host": socket.gethostname(), "command": self.command, "since": KeyedCsv.cell(datetime.now(UTC))}
        self.run_log.info(f"deployment lock taken for {self.command}")

    def release(self) -> None:
        """Clears the lock only if this process holds it."""
        with self.state.update() as data:
            held = data.get("lock")
            released = bool(held) and held["pid"] == os.getpid() and held["host"] == socket.gethostname()
            if released:
                data["lock"] = None
        if released:  # logged after the write, so a failing run.log can't keep the lock held
            self.run_log.info(f"deployment lock released by {self.command}")

    def force_unlock(self, confirm: Callable[[str], bool]) -> None:
        """Clears a lock this machine can't check (another machine's, or a dead local process) after confirm()."""
        held = self.state.read().get("lock")
        if not held:
            print("no deployment lock held")
            return
        if held["host"] == socket.gethostname() and self._alive(held["pid"]):
            raise DeploymentLocked(f"{self._describe(held)}; that process is running on this machine, stop it instead")
        print(self._describe(held))
        # Asked outside the file lock, so a prompt left open doesn't block other commands.
        if not confirm("clear this deployment lock? [y/N] "):
            print("deployment lock kept")
            return
        with self.state.update() as data:
            if data.get("lock") != held:
                raise DeploymentLocked("deployment lock changed while confirming; run --force-unlock again")
            data["lock"] = None
        self.run_log.warning(f"force-unlocked {self._describe(held)}")

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, *exc: object) -> None:
        self.release()
        if exc_type is KeyboardInterrupt:
            data = self.state.read()
            if not data["teardown_at"]:
                deployment_id = data["deployment_id"]
                self.run_log.warning(
                    f"interrupted: {deployment_id} was not torn down and its resources may still be running; "
                    f"`ak-bench finish --deployment {deployment_id}` tears them down"
                )

    @staticmethod
    def _describe(held: dict[str, Any]) -> str:
        return f"deployment lock held by pid {held['pid']} on {held['host']} since {held['since']} ({held['command']})"

    @staticmethod
    def _alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # exists, owned by another user
        return True
