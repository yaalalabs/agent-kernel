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
uses goes to standby and uses no compute, and twice that as its ``auto_destroy_timeout``,
so boxd deletes a machine left idle that long (for example after the process that created
it exited). A stopped machine is started again on ``attach`` or exec; for an exec, the start
counts against the exec's timeout.

Policy mapping: ``deny`` egress becomes the egress allowlist ``["none"]``; an ``allowlist``
becomes that machine's egress allowlist (hostnames, public IPv4 addresses and CIDRs). A
machine whose egress allowlist differs from the requested one is never handed out: ``create``
deletes it (a snapshot's own allowlist is combined with the requested one) and ``attach``
sets the requested allowlist again and waits until it is in force. cpu/memory pick the
smallest machine size that covers both (1 vCPU/4 GiB, 2/8, 4/16, 8/32); under ``strict`` a
size larger than a set limit is a policy error, on ``create`` and on ``attach``.

The API key is read from the environment variable named by ``api_key_env`` and passed
explicitly to the client.
"""

import asyncio
import logging
import math
import threading
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import TYPE_CHECKING, Any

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

if TYPE_CHECKING:
    from boxd.models import ExecResult

    from ...core.config import _SandboxBoxdConfig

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
# Seconds attach waits after changing a machine's egress allowlist: the SDK documents that a change takes effect within a second.
_EGRESS_SETTLE_SECONDS = 1.0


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
        more, both within the one timeout: when the start uses it up, the exec does not run
        and ``SandboxTimeoutError`` is raised. A machine that no longer exists raises
        ``SandboxGoneError``."""
        started = time.monotonic()
        try:
            try:
                result = await self._run(command, timeout)
            except ConflictError as exc:
                if exc.code != _STOPPED_CODE or not await self._provider._start_if_stopped(self.id, self._remaining(timeout, started)):
                    raise
                remaining = self._remaining(timeout, started)
                if remaining is not None and remaining <= 0:
                    raise SandboxTimeoutError(f"boxd {what} exceeded timeout {timeout}s while its stopped machine started") from exc
                result = await self._run(command, remaining)
        except NotFoundError as exc:
            raise SandboxGoneError(f"boxd machine '{self.id}' no longer exists") from exc
        except BoxdError as exc:
            raise self._exec_error(exc, started, timeout, what) from exc
        return SandboxResult(stdout=self._text(result.stdout), stderr=self._text(result.stderr), exit_code=result.exit_code)

    async def _run(self, command: str | Sequence[str], timeout: float | None) -> "ExecResult":
        """The bare SDK exec call for this machine."""
        client = await self._provider._client()
        return await client.machines.exec(self.id, command, env=self._env or None, timeout=timeout, region=self._provider._region)

    @staticmethod
    def _remaining(timeout: float | None, started: float) -> float | None:
        """What is left of ``timeout`` since ``started`` (zero or less once it has run out), or None."""
        return None if timeout is None else timeout - (time.monotonic() - started)

    @staticmethod
    def _text(output: str | bytes) -> str:
        """Exec output as text; the SDK returns ``str`` unless raw bytes were asked for."""
        return output if isinstance(output, str) else output.decode(errors="replace")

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
        client = await self._provider._client()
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
        client = await self._provider._client()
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

    def __init__(self, config: "_SandboxBoxdConfig", idle_timeout: float | None = None) -> None:
        """Store the config and the profile's idle_timeout (passed as ``auto_suspend_timeout``,
        and twice that as ``auto_destroy_timeout``). Clients are created lazily, one per event
        loop. ``language_runtimes`` sets this instance's languages and the installer its
        package ecosystems."""
        super().__init__(config)
        self._config: _SandboxBoxdConfig = config
        self._idle_timeout = idle_timeout
        self._region = config.region
        # Brokers call one provider from several threads, each with its own loop; the lock guards the map.
        self._clients: dict[asyncio.AbstractEventLoop, AsyncBoxd] = {}
        self._clients_lock = threading.Lock()
        self._client_closers: dict[asyncio.AbstractEventLoop, AsyncIterator[None]] = {}
        self._installer = PackageInstaller.from_config(config)
        self._runtimes = dict(config.language_runtimes)
        self.capabilities = type(self).capabilities.derive(languages=config.runtime_languages(), package_ecosystems=self._installer.ecosystems)

    def _handle(self, machine_id: str) -> BoxdSandbox:
        """Wrap a machine id in a handle carrying this instance's capabilities, installer, runtimes and env."""
        return BoxdSandbox(
            machine_id, self, capabilities=self.capabilities, installer=self._installer, runtimes=self._runtimes, env=dict(self._config.env)
        )

    async def _client(self) -> AsyncBoxd:
        """The client for the running event loop, keyed by the secret ``api_key_env`` names.

        The SDK's channel belongs to the loop it was opened on, so each loop gets its own client,
        reused for every call on that loop. Brokers run loops on several threads at once (the
        queue flavor runs ``asyncio.run`` per message), so the map is changed only under a lock.
        A client is closed on its own loop when that loop shuts down its async generators, as
        ``asyncio.run`` does before it closes the loop, and leaves the map then. Entries of loops
        closed without that step are dropped on the next new client."""
        loop = asyncio.get_running_loop()
        with self._clients_lock:
            client = self._clients.get(loop)
            if client is not None:
                return client
            api_key = SecretManager.current().get(self._config.api_key_env, default=None)
            if not api_key:
                raise SandboxConfigError(
                    f"boxd provider requires {self._config.api_key_env}: set {SecretManager.current().describe(self._config.api_key_env)}"
                )
            for closed in [known for known in self._clients if known.is_closed()]:
                self._clients.pop(closed, None)
                self._client_closers.pop(closed, None)
            client = AsyncBoxd(api_key=api_key, region=self._region)
            closer = self._close_at_loop_shutdown(loop, client)
            self._clients[loop] = client
            self._client_closers[loop] = closer
        await anext(closer)  # registers the generator with this loop, so its shutdown closes the client
        return client

    async def _close_at_loop_shutdown(self, loop: asyncio.AbstractEventLoop, client: AsyncBoxd) -> AsyncIterator[None]:
        """Suspended until the loop finalizes its async generators; then drops the client from
        the map and closes it on that still-running loop."""
        try:
            yield
        finally:
            with self._clients_lock:
                if self._clients.get(loop) is client:
                    del self._clients[loop]
                    self._client_closers.pop(loop, None)
            try:
                await client.close()
            except Exception as exc:  # shutdown must go on
                logger.debug("boxd: closing the client failed: %s", exc)

    async def create(self, *, principal: SandboxPrincipal, policy: SandboxPolicy) -> Sandbox:
        """Create an isolated machine with the policy in its spec and wait until it runs.
        A machine that fails to come up, or whose create call fails or is cancelled after
        boxd may have made it, is deleted before the error is raised."""
        kwargs = self._create_kwargs(policy)
        client = await self._client()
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
            requested = kwargs["spec"].get("egress")
            if requested is not None and self._egress_differs(machine.egress_allow, requested):
                source = f" (snapshot '{self._config.snapshot}' adds its own allowlist)" if self._config.snapshot else ""
                raise SandboxPolicyError(
                    f"boxd machine '{machine.id}' came up with egress {list(machine.egress_allow)} instead of the policy's " f"{requested}{source}"
                )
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
        egress = self._egress_entries(policy)
        if egress is not None:
            spec["egress"] = egress
        size = self._machine_size(policy)
        if size is not None and self._size_exceeds(policy, size[0], size[1] * 1024):
            vcpu, memory_gib = size
            if policy.strict:
                sizes = ", ".join(f"cpu={c} memory_mb={g * 1024}" for c, g in _MACHINE_SIZES)
                raise SandboxPolicyError(
                    f"boxd: cpu={policy.cpu} memory_mb={policy.memory_mb} would run on a {vcpu} vCPU / {memory_gib} GiB machine, "
                    f"more than the policy allows (strict); use a machine size's values ({sizes}) or set strict=false"
                )
            logger.warning(
                "boxd: cpu=%s memory_mb=%s is not a machine size; using %s vCPU / %s GiB because strict=false",
                policy.cpu,
                policy.memory_mb,
                vcpu,
                memory_gib,
            )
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
            # The manager never reattaches after idle_timeout, so boxd deletes a machine idle for twice that.
            kwargs["auto_destroy_timeout"] = 2 * kwargs["auto_suspend_timeout"]
        return kwargs

    async def _discard(self, machine_id: str) -> None:
        """Delete a machine this provider created and cannot hand out. Best-effort: a failure
        is logged, never raised over the original error."""
        try:
            await (await self._client()).machines.delete(machine_id, region=self._region)
        except NotFoundError:
            pass
        except Exception as exc:  # never mask the original failure
            logger.warning("boxd: could not delete machine %s: %s", machine_id, exc)

    async def _discard_named(self, name: str) -> None:
        """Delete the machine with this provider-generated name, if the failed create made it."""
        try:
            machine = await (await self._client()).machines.get(name, region=self._region)
        except NotFoundError:
            return
        except Exception as exc:  # never mask the create failure
            logger.warning("boxd: could not check for machine %s after a failed create: %s", name, exc)
            return
        if machine.name == name:
            await self._discard(machine.id)

    async def _start_if_stopped(self, machine_id: str, timeout: float | None = None) -> bool:
        """Start the machine and wait until it runs when it is stopped; True when it was.
        Standby and hibernated machines need nothing: an exec wakes them. The wait lasts at
        most ``timeout`` seconds (``create_timeout`` when None), the lookup and the start call
        included; running out raises ``SandboxTimeoutError`` when ``timeout`` was given. A machine
        deleted meanwhile raises ``SandboxGoneError``."""
        client = await self._client()
        budget = self._config.create_timeout if timeout is None else min(timeout, self._config.create_timeout)
        try:
            async with asyncio.timeout(max(budget, 0)):  # bounds every call below, the lookup and the start included
                return await self._start_and_wait(client, machine_id, time.monotonic() + budget)
        except NotFoundError as exc:
            raise SandboxGoneError(f"boxd machine '{machine_id}' no longer exists") from exc
        except TimeoutError as exc:
            if timeout is not None and timeout <= self._config.create_timeout:
                raise SandboxTimeoutError(f"boxd machine '{machine_id}' did not start within {budget:.1f}s") from exc
            raise SandboxError(f"boxd machine '{machine_id}' did not start: {exc}") from exc
        except BoxdError as exc:
            raise SandboxError(f"boxd machine '{machine_id}' did not start: {exc}") from exc

    async def _start_and_wait(self, client: AsyncBoxd, machine_id: str, deadline: float) -> bool:
        """The steps of ``_start_if_stopped``: look the machine up, start it when it is stopped,
        and wait until it runs, at most until ``deadline`` (a ``time.monotonic()`` value)."""
        machine = await client.machines.get(machine_id, region=self._region)
        if machine.status != "stopped":
            return False
        logger.info("boxd: starting stopped machine %s", machine_id)
        await client.machines.start(machine_id, region=self._region)
        # The readiness wait treats "stopped" as final, so first wait for the start to show.
        while machine.status == "stopped":
            if time.monotonic() >= deadline:
                raise TimeoutError(f"machine {machine_id} is still stopped after start")
            await asyncio.sleep(_START_POLL_SECONDS)
            machine = await client.machines.get(machine_id, region=self._region)
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"machine {machine_id} did not run in time")
        await client.machines.wait_until_ready(machine_id, timeout=left, region=self._region)
        return True

    async def attach(self, sandbox_id: str, *, principal: SandboxPrincipal, policy: SandboxPolicy) -> Sandbox:
        """Reattach to a machine by id, starting it when it is stopped; a missing or
        destroyed machine raises ``SandboxGoneError``. A failed machine is deleted first,
        since the worker replaces it with a new one. A machine whose egress allowlist is not the
        policy's (``deny`` or ``allowlist``) gets the policy's allowlist before the handle is
        returned, so the workspace stays; when that cannot be confirmed, ``SandboxPolicyError``
        is raised. Under ``strict``, a machine larger than a set ``cpu`` or ``memory_mb`` raises
        ``SandboxPolicyError`` too."""
        client = await self._client()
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
        self._check_attached_size(machine, policy)
        requested = self._egress_entries(policy)
        if requested is not None:
            await self._apply_egress(client, machine, requested)
        if machine.status == "stopped":
            await self._start_if_stopped(machine.id)
        return self._handle(machine.id)

    @classmethod
    def _check_attached_size(cls, machine: Any, policy: SandboxPolicy) -> None:
        """Under ``strict``, refuse a machine whose size gives more than a cpu or memory_mb limit
        the policy sets (it was made under another policy); otherwise log it and go on."""
        vcpu, memory_bytes = machine.resources.vcpu, machine.resources.memory_bytes
        if not cls._size_exceeds(policy, vcpu, memory_bytes // (1024 * 1024)):
            return
        message = (
            f"boxd machine '{machine.id}' has {vcpu} vCPU / {memory_bytes / 2**30:g} GiB, more than the policy's "
            f"cpu={policy.cpu} memory_mb={policy.memory_mb}"
        )
        if policy.strict:
            raise SandboxPolicyError(f"{message} (strict)")
        logger.warning("%s; using it because strict=false", message)

    async def _apply_egress(self, client: AsyncBoxd, machine: Any, requested: list[str]) -> None:
        """Set the machine's egress allowlist to ``requested`` when it differs, and check what
        boxd reports back; anything else raises ``SandboxPolicyError`` before code runs. After a
        change it waits ``_EGRESS_SETTLE_SECONDS``, so the new allowlist is in force before the
        handle is returned; a machine that already has it is returned at once."""
        if not self._egress_differs(machine.egress_allow, requested):
            return
        logger.info("boxd: machine %s has egress %s; setting the policy's %s", machine.id, list(machine.egress_allow), requested)
        try:
            applied = await client.machines.set_egress_allow(machine.id, requested, region=self._region)
        except NotFoundError as exc:
            raise SandboxGoneError(f"boxd machine '{machine.id}' no longer exists") from exc
        except BoxdError as exc:
            raise SandboxPolicyError(f"boxd could not set the egress policy {requested} on machine '{machine.id}': {exc}") from exc
        if self._egress_differs(applied, requested):
            raise SandboxPolicyError(f"boxd machine '{machine.id}' has egress {list(applied)} instead of the policy's {requested}")
        await asyncio.sleep(_EGRESS_SETTLE_SECONDS)

    async def destroy(self, sandbox_id: str) -> None:
        """Delete the machine. Idempotent; an already-gone machine is a no-op."""
        try:
            await (await self._client()).machines.delete(sandbox_id, region=self._region)
        except NotFoundError:
            pass
        except BoxdError as exc:
            raise SandboxError(f"boxd could not delete machine '{sandbox_id}': {exc}") from exc

    @classmethod
    def _egress_differs(cls, actual: Sequence[str], requested: Sequence[str]) -> bool:
        """Whether the machine's egress allowlist is not the requested one (an empty list is
        unrestricted). Compared as sets, case-insensitively and with internationalized hostnames
        in their ASCII form, since boxd may reorder and normalize the entries."""
        return {cls._egress_key(entry) for entry in actual} != {cls._egress_key(entry) for entry in requested}

    @staticmethod
    def _egress_key(entry: str) -> str:
        """An allowlist entry in the form boxd compares: lowercase, IDNA-encoded where it is a hostname."""
        try:
            return entry.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return entry.lower()

    @staticmethod
    def _egress_entries(policy: SandboxPolicy) -> list[str] | None:
        """The machine egress allowlist for the policy; None leaves egress unrestricted."""
        if policy.network_egress == "deny":
            return [_EGRESS_NONE]
        if policy.network_egress == "allowlist":
            return list(policy.network_allow) or [_EGRESS_NONE]
        return None

    @staticmethod
    def _size_exceeds(policy: SandboxPolicy, vcpu: int, memory_mb: int) -> bool:
        """Whether a machine of this size gives more than a cpu or memory_mb limit the policy sets.
        boxd sizes are fixed, so only a size's own values are enforced exactly."""
        return (policy.cpu is not None and vcpu > policy.cpu) or (policy.memory_mb is not None and memory_mb > policy.memory_mb)

    @staticmethod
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
        raise SandboxPolicyError(
            f"boxd: cpu={policy.cpu} memory_mb={policy.memory_mb} exceeds the largest machine size ({vcpu} vCPU, {memory_gib} GiB)"
        )
