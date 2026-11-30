"""``boxd`` provider: KVM micro-VM sandboxes on boxd (``boxd`` extra).

Uses the native async SDK (``boxd.AsyncBoxd``). Each sandbox is one boxd machine: a full
Ubuntu VM created isolated, so it never joins the account's private network and carries no
boxd credentials. Isolation, the egress allowlist, the size and the labels go into the
machine spec of the create call, so they hold from the first boot. ``create`` returns once
the machine runs and an exec round-trips.

Code runs as the interpreter argv from ``language_runtimes`` (default ``python -c``) through
``machines.exec``, as do shell commands and the validated installer argv from
``package_installers``; every exec gets ``boxd.env`` and the SDK's native timeout, which ends
the remote process group when it fires. Files travel via ``machines.fs``: relative paths
start in the machine user's home directory (``/home/boxd``) and writes create missing parent
directories.

``close`` leaves the machine for a later ``attach``; ``destroy`` deletes it. The profile's
``idle_timeout`` is passed as the machine's ``auto_suspend_timeout``, so a machine nobody
uses any more (for example after the process that created it exited) goes to standby and
uses no compute; it is not deleted. A stopped machine is started again on ``attach`` or exec.

Policy mapping: ``deny`` egress becomes the egress allowlist ``["none"]``; an ``allowlist``
becomes that machine's egress allowlist (hostnames, public IPv4 addresses and CIDRs);
cpu/memory pick the smallest machine size that covers both (1 vCPU/4 GiB, 2/8, 4/16, 8/32).

The API key is read from the environment variable named by ``api_key_env`` and passed
explicitly to the client.
"""

import asyncio
import logging
import math
import time
import uuid
from collections.abc import Sequence
from typing import Any

from boxd import AsyncBoxd
from boxd.errors import BoxdError, ConflictError, NotFoundError

from ...secret import SecretManager
from ..base import Sandbox, SandboxProvider
from ..errors import (
    SandboxCapabilityError,
    SandboxConfigError,
    SandboxError,
    SandboxGoneError,
    SandboxPolicyError,
    SandboxProvisionError,
    SandboxTimeoutError,
)
from ..model import IsolationTier, SandboxCapabilities, SandboxPolicy, SandboxPrincipal, SandboxResult
from ..packages import PackageInstaller

logger = logging.getLogger("ak.sandbox.provider")

# (vcpu, memory in GiB) of each boxd machine size, smallest first.
_MACHINE_SIZES: tuple[tuple[int, int], ...] = ((1, 4), (2, 8), (4, 16), (8, 32))
# Statuses from which a machine never runs again; attach treats them as gone.
_GONE_STATUSES = frozenset({"destroyed", "failed"})
# The egress allowlist entry that admits nothing.
_EGRESS_NONE = "none"
# The status code of the ConflictError boxd raises for an exec on a stopped machine.
_STOPPED_CODE = "failed_precondition"
# Seconds between status polls while a started machine leaves "stopped".
_START_POLL_SECONDS = 0.5


class BoxdSandbox(Sandbox):
    """Handle to one boxd machine; every operation is one SDK call addressed by machine id."""

    def __init__(
        self,
        machine_id: str,
        provider: "BoxdSandboxProvider",
        *,
        capabilities: SandboxCapabilities,
        installer: PackageInstaller,
        runtimes: dict[str, list[str]],
        env: dict[str, str],
    ) -> None:
        """Bind the handle to the machine id. ``capabilities`` are the provider instance's;
        ``runtimes`` is its ``language_runtimes``; ``env`` goes with every exec."""
        self.id = machine_id
        self._provider = provider
        self._capabilities = capabilities
        self._installer = installer
        self._runtimes = runtimes
        self._env = env

    async def execute_code(self, code: str, language: str = "python", timeout: float | None = None) -> SandboxResult:
        """Run the language's interpreter argv with the code appended; a non-zero exit is a result."""
        if language not in self._capabilities.languages:
            raise SandboxCapabilityError(self.__class__.__name__, f"language:{language}")
        return await self._exec([*self._runtimes[language], code], timeout, "code execution")

    async def execute_command(self, command: str, timeout: float | None = None) -> SandboxResult:
        """Run a shell command line."""
        return await self._exec(command, timeout, "command")

    async def install_packages(self, packages: list[str], ecosystem: str = "python", timeout: float | None = None) -> SandboxResult:
        """Run the ecosystem's validated installer argv, under the SDK's native timeout."""
        if ecosystem not in self._capabilities.package_ecosystems:
            raise SandboxCapabilityError(self.__class__.__name__, f"package_ecosystem:{ecosystem}")
        return await self._exec(self._installer.argv(packages, ecosystem), timeout, "package install")

    async def _exec(self, command: str | Sequence[str], timeout: float | None, what: str) -> SandboxResult:
        """One ``machines.exec`` under the native timeout. boxd refuses an exec on a stopped
        machine before running anything, so that machine is started and the exec runs once
        more; a machine that no longer exists raises ``SandboxGoneError``."""
        started = time.monotonic()
        try:
            try:
                result = await self._run(command, timeout)
            except ConflictError as exc:
                if exc.code != _STOPPED_CODE or not await self._provider._start_if_stopped(self.id):
                    raise
                result = await self._run(command, _remaining(timeout, started))
        except NotFoundError as exc:
            raise SandboxGoneError(f"boxd machine '{self.id}' no longer exists") from exc
        except BoxdError as exc:
            raise self._exec_error(exc, started, timeout, what) from exc
        return SandboxResult(stdout=result.stdout, stderr=result.stderr, exit_code=result.exit_code)

    async def _run(self, command: str | Sequence[str], timeout: float | None):
        """The bare SDK exec call for this machine."""
        client = self._provider._client()
        return await client.machines.exec(self.id, command, env=self._env or None, timeout=timeout, region=self._provider._region)

    @staticmethod
    def _exec_error(exc: BoxdError, started: float, timeout: float | None, what: str) -> SandboxError:
        """``SandboxTimeoutError`` when the call ran for its whole timeout (the SDK's native
        timeout fired and ended the remote process group). Any other SDK failure stays a plain
        ``SandboxError`` carrying the SDK's message. Decided by elapsed time, not by message text
        (the e2b handle's rule)."""
        if timeout is not None and time.monotonic() - started >= timeout:
            return SandboxTimeoutError(f"boxd {what} exceeded timeout {timeout}s")
        return SandboxError(f"boxd {what} failed: {exc}")

    async def upload_file(self, path: str, content: bytes) -> None:
        """Write the bytes to the machine's filesystem, creating missing parent directories.
        A filesystem failure inside the machine is the matching ``OSError``."""
        client = self._provider._client()
        try:
            await client.machines.fs.write(self.id, path, content, region=self._provider._region)
        except OSError:
            raise
        except NotFoundError as exc:
            raise SandboxGoneError(f"boxd machine '{self.id}' no longer exists") from exc
        except BoxdError as exc:
            raise SandboxError(f"boxd upload to '{path}' failed: {exc}") from exc

    async def download_file(self, path: str) -> bytes:
        """Read the file bytes from the machine's filesystem; a missing file raises ``FileNotFoundError``."""
        client = self._provider._client()
        try:
            return await client.machines.fs.read(self.id, path, region=self._provider._region)
        except OSError:
            raise  # the SDK's filesystem errors are OSErrors: FileNotFoundError, IsADirectoryError, ...
        except NotFoundError as exc:
            raise SandboxGoneError(f"boxd machine '{self.id}' no longer exists") from exc
        except BoxdError as exc:
            raise SandboxError(f"boxd download of '{path}' failed: {exc}") from exc

    async def close(self) -> None:
        """Leave the machine running so a later ``attach`` can reconnect. Idempotent."""
        return None


class BoxdSandboxProvider(SandboxProvider):
    """Machine-per-sandbox provider over the boxd async SDK."""

    capabilities = SandboxCapabilities(
        isolation=IsolationTier.MICRO_VM,
        shell=True,
        languages=["python"],  # the default; each instance declares its language_runtimes keys
        files=True,
        package_ecosystems=["python"],  # the default; each instance declares its package_installers keys
        stateful=False,  # each execute_code is a fresh interpreter process
        attach=True,
        principal_user=False,
        policy_network=True,  # deny -> egress allowlist ["none"]; allowlist -> the machine's egress allowlist
        policy_filesystem=False,
        policy_resources=True,  # cpu/memory -> the smallest machine size covering both
    )

    def __init__(self, config, idle_timeout: float | None = None) -> None:
        """Store the config and the profile's idle_timeout (passed as ``auto_suspend_timeout``).
        Clients are created lazily, one per event loop. ``language_runtimes`` sets this
        instance's languages and the installer its package ecosystems."""
        super().__init__(config)
        self._idle_timeout = idle_timeout
        self._region = config.region
        self._clients: dict[asyncio.AbstractEventLoop, AsyncBoxd] = {}
        self._installer = PackageInstaller.from_config(config)
        self._runtimes = dict(config.language_runtimes)
        self.capabilities = type(self).capabilities.derive(languages=config.runtime_languages(), package_ecosystems=self._installer.ecosystems)

    def _handle(self, machine_id: str) -> BoxdSandbox:
        """Wrap a machine id in a handle carrying this instance's capabilities, installer, runtimes and env."""
        return BoxdSandbox(
            machine_id, self, capabilities=self.capabilities, installer=self._installer, runtimes=self._runtimes, env=dict(self._config.env)
        )

    def _client(self) -> AsyncBoxd:
        """The client for the running event loop, keyed by the secret ``api_key_env`` names.

        The SDK's channel belongs to the loop it was opened on, so each loop gets its own client.
        Clients of loops that have closed are dropped here: a broker that runs one loop per
        request (``asyncio.run``) keeps one client, not one per request."""
        loop = asyncio.get_running_loop()
        client = self._clients.get(loop)
        if client is None:
            api_key = SecretManager.current().get(self._config.api_key_env, default=None)
            if not api_key:
                raise SandboxConfigError(
                    f"boxd provider requires {self._config.api_key_env}: set {SecretManager.current().describe(self._config.api_key_env)}"
                )
            for closed in [known for known in self._clients if known.is_closed()]:
                del self._clients[closed]
            client = AsyncBoxd(api_key=api_key, region=self._region)
            self._clients[loop] = client
        return client

    async def create(self, *, principal: SandboxPrincipal, policy: SandboxPolicy) -> Sandbox:
        """Create an isolated machine with the policy in its spec and wait until it runs.
        A machine that fails to come up, or whose create call fails or is cancelled after
        boxd may have made it, is deleted before the error is raised."""
        kwargs = self._create_kwargs(policy)
        client = self._client()
        try:
            machine = await client.machines.create(**kwargs)
        except BaseException as exc:  # includes cancellation: the machine may exist already
            await self._discard_named(kwargs["name"])
            if isinstance(exc, BoxdError):
                if kwargs["spec"].get("egress") and exc.code == "invalid_argument":
                    raise SandboxPolicyError(f"boxd refused the egress policy {kwargs['spec']['egress']}: {exc}") from exc
                raise SandboxProvisionError(f"boxd machine create failed: {exc}") from exc
            raise
        try:
            if kwargs["spec"].get("egress") and not machine.egress_allow:
                raise SandboxPolicyError(f"boxd machine '{machine.id}' came up without the egress policy {kwargs['spec']['egress']}")
            await client.machines.wait_until_ready(machine.id, timeout=self._config.create_timeout, region=self._region)
        except BaseException as exc:  # includes cancellation: a machine nobody holds must not stay behind
            await self._discard(machine.id)
            if isinstance(exc, (BoxdError, TimeoutError)):
                raise SandboxProvisionError(f"boxd machine '{machine.id}' did not become ready: {exc}") from exc
            raise
        return self._handle(machine.id)

    def _create_kwargs(self, policy: SandboxPolicy) -> dict[str, Any]:
        """Map the config and the ``SandboxPolicy`` onto ``machines.create`` arguments. The
        machine spec carries isolation, labels, the egress allowlist and the size."""
        spec: dict[str, Any] = {"isolated": True}  # untrusted code: no private network, no credentials inside
        if self._config.labels:
            spec["labels"] = dict(self._config.labels)
        egress = _egress_entries(policy)
        if egress is not None:
            spec["egress"] = egress
        size = _machine_size(policy)
        if size is not None:
            if self._config.snapshot:
                raise SandboxPolicyError(
                    "boxd: a machine created from a snapshot keeps the snapshot's size, so this profile cannot pin "
                    "cpu/memory together with 'snapshot'; drop one of them"
                )
            spec["size"] = f"{size[0]}x{size[1]}"
        kwargs: dict[str, Any] = {"name": f"{self._config.name_prefix}{uuid.uuid4().hex[:12]}", "spec": spec, "region": self._region}
        if self._config.org:
            kwargs["org"] = self._config.org
        if self._config.snapshot:
            kwargs["from_snapshot"] = self._config.snapshot
        if self._idle_timeout is not None:
            kwargs["auto_suspend_timeout"] = max(1, int(self._idle_timeout))
        return kwargs

    async def _discard(self, machine_id: str) -> None:
        """Delete a machine this provider created and cannot hand out. Best-effort: a failure
        is logged, never raised over the original error."""
        try:
            await self._client().machines.delete(machine_id, region=self._region)
        except NotFoundError:
            pass
        except Exception as exc:  # never mask the original failure
            logger.warning("boxd: could not delete machine %s: %s", machine_id, exc)

    async def _discard_named(self, name: str) -> None:
        """Delete the machine with this provider-generated name, if the failed create made it."""
        try:
            machine = await self._client().machines.get(name, region=self._region)
        except NotFoundError:
            return
        except Exception as exc:  # never mask the create failure
            logger.warning("boxd: could not check for machine %s after a failed create: %s", name, exc)
            return
        if machine.name == name:
            await self._discard(machine.id)

    async def _start_if_stopped(self, machine_id: str) -> bool:
        """Start the machine and wait until it runs when it is stopped; True when it was.
        Standby and hibernated machines need nothing: an exec wakes them."""
        client = self._client()
        machine = await client.machines.get(machine_id, region=self._region)
        if machine.status != "stopped":
            return False
        logger.info("boxd: starting stopped machine %s", machine_id)
        deadline = time.monotonic() + self._config.create_timeout
        try:
            await client.machines.start(machine_id, region=self._region)
            # The readiness wait treats "stopped" as final, so first wait for the start to show.
            while machine.status == "stopped":
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"machine {machine_id} is still stopped after start")
                await asyncio.sleep(_START_POLL_SECONDS)
                machine = await client.machines.get(machine_id, region=self._region)
            await client.machines.wait_until_ready(machine_id, timeout=max(deadline - time.monotonic(), 1.0), region=self._region)
        except (BoxdError, TimeoutError) as exc:
            raise SandboxError(f"boxd machine '{machine_id}' did not start: {exc}") from exc
        return True

    async def attach(self, sandbox_id: str, *, principal: SandboxPrincipal, policy: SandboxPolicy) -> Sandbox:
        """Reattach to a machine by id, starting it when it is stopped; a missing or
        destroyed machine raises ``SandboxGoneError``. A failed machine is deleted first,
        since the worker replaces it with a new one."""
        client = self._client()
        try:
            machine = await client.machines.get(sandbox_id, region=self._region)
        except NotFoundError as exc:
            raise SandboxGoneError(f"boxd machine '{sandbox_id}' no longer exists") from exc
        except BoxdError as exc:
            raise SandboxProvisionError(f"boxd could not look up machine '{sandbox_id}': {exc}") from exc
        if machine.status in _GONE_STATUSES:
            if machine.status == "failed":
                await self._discard(machine.id)
            raise SandboxGoneError(f"boxd machine '{sandbox_id}' is {machine.status}")
        if machine.status == "stopped":
            await self._start_if_stopped(machine.id)
        return self._handle(machine.id)

    async def destroy(self, sandbox_id: str) -> None:
        """Delete the machine. Idempotent; an already-gone machine is a no-op."""
        try:
            await self._client().machines.delete(sandbox_id, region=self._region)
        except NotFoundError:
            pass
        except BoxdError as exc:
            raise SandboxError(f"boxd could not delete machine '{sandbox_id}': {exc}") from exc


def _remaining(timeout: float | None, started: float) -> float | None:
    """What is left of ``timeout`` since ``started`` (at least one second), or None."""
    return None if timeout is None else max(timeout - (time.monotonic() - started), 1.0)


def _egress_entries(policy: SandboxPolicy) -> list[str] | None:
    """The machine egress allowlist for the policy; None leaves egress unrestricted."""
    if policy.network_egress == "deny":
        return [_EGRESS_NONE]
    if policy.network_egress == "allowlist":
        return list(policy.network_allow) or [_EGRESS_NONE]
    return None


def _machine_size(policy: SandboxPolicy) -> tuple[int, int] | None:
    """The smallest machine size (vcpu, GiB) covering the policy's cpu and memory; None when
    the policy sets neither (the account's default size). Beyond the largest size is a policy error."""
    if policy.cpu is None and policy.memory_mb is None:
        return None
    cpu = math.ceil(policy.cpu) if policy.cpu is not None else 0
    memory_mb = policy.memory_mb or 0
    for vcpu, memory_gib in _MACHINE_SIZES:
        if vcpu >= cpu and memory_gib * 1024 >= memory_mb:
            return vcpu, memory_gib
    vcpu, memory_gib = _MACHINE_SIZES[-1]
    raise SandboxPolicyError(f"boxd: cpu={policy.cpu} memory_mb={policy.memory_mb} exceeds the largest machine size ({vcpu} vCPU, {memory_gib} GiB)")
