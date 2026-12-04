"""First-party sandbox provider tests.

``local_subprocess`` runs real subprocesses (``sys.executable`` / bash) against real temp
directories, including the public ``SandboxProviderContract`` suite. ``docker`` runs
against a mocked Docker SDK (no daemon): call shapes, policy mapping arguments, and
``to_thread`` usage are asserted per spec §Testing.
"""

import asyncio
import base64
import importlib
import io
import itertools
import json
import logging
import shlex
import subprocess
import sys
import tarfile
import threading
import time
import types
from pathlib import Path

import pytest

from agentkernel.core.config import (
    AKConfig,
    _ExecutionBrokerConfig,
    _SandboxConfig,
    _SandboxDockerConfig,
    _SandboxIdentityConfig,
    _SandboxKubernetesConfig,
    _SandboxLocalSubprocessConfig,
    _SandboxProfileConfig,
)
from agentkernel.core.session.in_memory import InMemorySessionStore
from agentkernel.sandbox.broker.base import ExecutionRequest
from agentkernel.sandbox.broker.worker import BrokerWorkerCore
from agentkernel.sandbox.errors import (
    SandboxCapabilityError,
    SandboxError,
    SandboxGoneError,
    SandboxPolicyError,
    SandboxProvisionError,
    SandboxTimeoutError,
)
from agentkernel.sandbox.factory import SandboxProviderFactory
from agentkernel.sandbox.manager import ExecutionManager
from agentkernel.sandbox.model import SandboxPolicy, SandboxPrincipal, SandboxSession
from agentkernel.sandbox.providers.local_subprocess import LocalSubprocessSandboxProvider
from agentkernel.sandbox.providers.process import ProcessKiller
from agentkernel.sandbox.testing import FAIL_MARKER, SandboxProviderContract


@pytest.fixture(autouse=True)
def reset_singletons():
    AKConfig._reset()
    ExecutionManager._reset()
    SandboxProviderFactory._reset()
    yield
    AKConfig._reset()
    ExecutionManager._reset()
    SandboxProviderFactory._reset()


def _principal_policy():
    return SandboxPrincipal(subject="test-agent"), SandboxPolicy()


# --------------------------------------------------------------------------- #
# local_subprocess — real subprocesses, real temp dirs
# --------------------------------------------------------------------------- #


class TestLocalSubprocessContract(SandboxProviderContract):
    """The public provider contract, run against the real local_subprocess backend."""

    @pytest.fixture
    def provider(self):
        return LocalSubprocessSandboxProvider(_SandboxLocalSubprocessConfig())


def test_subprocess_construction_logs_no_isolation_warning(caplog):
    with caplog.at_level("WARNING", logger="ak.sandbox.provider"):
        LocalSubprocessSandboxProvider(_SandboxLocalSubprocessConfig())
    assert "NO isolation" in caplog.text


@pytest.mark.asyncio
async def test_subprocess_python_stdout_stderr_exit_code():
    provider = LocalSubprocessSandboxProvider(_SandboxLocalSubprocessConfig())
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    try:
        result = await sandbox.execute_code("import sys\nprint('out')\nprint('err', file=sys.stderr)")
        assert (result.stdout, result.stderr.strip(), result.exit_code) == ("out\n", "err", 0)
        failing = await sandbox.execute_code("import sys; sys.exit(3)")
        assert failing.exit_code == 3
    finally:
        await provider.destroy(sandbox.id)


@pytest.mark.asyncio
async def test_subprocess_bash_language_and_shell_command():
    provider = LocalSubprocessSandboxProvider(_SandboxLocalSubprocessConfig())
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    try:
        assert (await sandbox.execute_code("echo bash-code", "bash")).stdout == "bash-code\n"
        assert (await sandbox.execute_command("echo shell-cmd")).stdout == "shell-cmd\n"
    finally:
        await provider.destroy(sandbox.id)


@pytest.mark.asyncio
async def test_subprocess_timeout_kills_process_group():
    provider = LocalSubprocessSandboxProvider(_SandboxLocalSubprocessConfig())
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    try:
        started = time.monotonic()
        with pytest.raises(SandboxTimeoutError):
            await sandbox.execute_code("import time\ntime.sleep(30)", timeout=0.3)
        assert time.monotonic() - started < 5  # killed, not waited out
    finally:
        await provider.destroy(sandbox.id)


@pytest.mark.asyncio
async def test_subprocess_files_map_onto_workdir():
    provider = LocalSubprocessSandboxProvider(_SandboxLocalSubprocessConfig())
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    try:
        await sandbox.upload_file("data/notes.txt", b"hello files")
        assert await sandbox.download_file("data/notes.txt") == b"hello files"
        # The file is visible to executions (same working directory).
        result = await sandbox.execute_command("cat data/notes.txt")
        assert result.stdout == "hello files"
    finally:
        await provider.destroy(sandbox.id)


@pytest.mark.asyncio
async def test_subprocess_path_traversal_is_refused():
    provider = LocalSubprocessSandboxProvider(_SandboxLocalSubprocessConfig())
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    try:
        with pytest.raises(SandboxPolicyError):
            await sandbox.upload_file("../escape.txt", b"nope")
    finally:
        await provider.destroy(sandbox.id)


@pytest.mark.asyncio
async def test_subprocess_attach_reconnects_and_destroy_removes(tmp_path):
    provider = LocalSubprocessSandboxProvider(_SandboxLocalSubprocessConfig(workdir=str(tmp_path)))
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    assert Path(sandbox.id).is_relative_to(tmp_path)  # honors the configured base workdir
    await sandbox.upload_file("state.txt", b"persisted")

    reattached = await provider.attach(sandbox.id, principal=principal, policy=policy)
    assert await reattached.download_file("state.txt") == b"persisted"

    await provider.destroy(sandbox.id)
    assert not Path(sandbox.id).exists()
    with pytest.raises(SandboxGoneError):
        await provider.attach(sandbox.id, principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_subprocess_end_to_end_through_manager(monkeypatch):
    """The full path: config -> factory real import -> manager -> embedded broker -> real
    subprocess, with workspace state persisting across manager calls (attach path)."""
    profile = _SandboxProfileConfig(type="local_subprocess", local_subprocess=_SandboxLocalSubprocessConfig())
    cfg = _SandboxConfig(enabled=True, broker=_ExecutionBrokerConfig(flavor="embedded"), profiles={"default": profile})

    class _Cfg:
        sandbox = cfg
        multimodal = None

    monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))
    mgr = ExecutionManager.get()
    session = InMemorySessionStore().new("ak-1")
    async with session:
        result = await mgr.execute(command="echo persisted > state.txt")
        assert result.exit_code == 0
        assert await mgr.download("state.txt") == b"persisted\n"
        assert result.sandbox_session_id == "default:default"


# --------------------------------------------------------------------------- #
# docker — mocked SDK (no daemon)
# --------------------------------------------------------------------------- #


class FakeNotFound(Exception):
    pass


class FakeContainer:
    def __init__(self, container_id="c-1"):
        self.id = container_id
        self.status = "running"
        self.exec_calls = []
        self.exec_envs = []  # the environment= of each exec_run, aligned with exec_calls
        self.exec_threads = []
        self.files: dict[str, bytes] = {}
        self.removed = False
        self.started = False
        self.exec_delay = 0.0

    def exec_run(self, cmd, workdir=None, demux=True, environment=None):
        self.exec_calls.append((list(cmd), workdir))
        self.exec_envs.append(environment)
        self.exec_threads.append(threading.current_thread())
        if self.exec_delay:
            time.sleep(self.exec_delay)
        return types.SimpleNamespace(exit_code=0, output=(b"fake stdout", b""))

    def put_archive(self, path, data):
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for member in tar.getmembers():
                if member.isfile():
                    self.files[f"{path}/{member.name}"] = tar.extractfile(member).read()
        return True

    def get_archive(self, path):
        if path not in self.files:
            raise FakeNotFound(path)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo(name=path.rsplit("/", 1)[-1])
            info.size = len(self.files[path])
            tar.addfile(info, io.BytesIO(self.files[path]))
        return iter([buf.getvalue()]), {}

    def remove(self, force=False):
        self.removed = True

    def start(self):
        self.started = True
        self.status = "running"


class FakeContainersAPI:
    def __init__(self):
        self.run_calls = []
        self.by_id: dict[str, FakeContainer] = {}

    def run(self, image, **kwargs):
        self.run_calls.append((image, kwargs))
        container = FakeContainer(f"c-{len(self.run_calls)}")
        self.by_id[container.id] = container
        return container

    def get(self, container_id):
        if container_id not in self.by_id:
            raise FakeNotFound(container_id)
        return self.by_id[container_id]


@pytest.fixture
def docker_env(monkeypatch):
    """Import the provider module against a fake docker SDK and return (module, client)."""
    client = types.SimpleNamespace(containers=FakeContainersAPI())
    fake_sdk = types.SimpleNamespace(errors=types.SimpleNamespace(NotFound=FakeNotFound), from_env=lambda: client)
    monkeypatch.setitem(sys.modules, "docker", fake_sdk)
    module = importlib.import_module("agentkernel.sandbox.providers.docker")
    monkeypatch.setattr(module, "docker", fake_sdk)  # rebind in case it was imported earlier
    return module, client


def _docker_provider(module, config=None):
    return module.DockerSandboxProvider(config or _SandboxDockerConfig())


@pytest.mark.asyncio
async def test_docker_create_call_shape(docker_env):
    module, client = docker_env
    provider = _docker_provider(module, _SandboxDockerConfig(image="custom:1"))
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    image, kwargs = client.containers.run_calls[0]
    assert image == "custom:1"
    assert kwargs["command"] == ["sleep", "infinity"]
    assert kwargs["detach"] is True
    assert kwargs["working_dir"] == "/workspace"
    assert "network_mode" not in kwargs and "runtime" not in kwargs  # defaults map to nothing
    assert sandbox.id == client.containers.by_id[sandbox.id].id


@pytest.mark.asyncio
async def test_docker_policy_mapping_arguments(docker_env):
    module, client = docker_env
    provider = _docker_provider(module)
    principal = SandboxPrincipal(subject="a")
    policy = SandboxPolicy(network_egress="deny", cpu=1.5, memory_mb=512, fs_allow_write=["/workspace"])
    await provider.create(principal=principal, policy=policy)
    _, kwargs = client.containers.run_calls[0]
    assert kwargs["network_mode"] == "none"
    assert kwargs["nano_cpus"] == 1_500_000_000
    assert kwargs["mem_limit"] == "512m"
    assert kwargs["read_only"] is True
    assert kwargs["tmpfs"] == {"/workspace": ""}


@pytest.mark.asyncio
async def test_docker_allowlist_fails_closed_under_strict(docker_env):
    module, client = docker_env
    provider = _docker_provider(module)
    principal = SandboxPrincipal(subject="a")
    with pytest.raises(SandboxPolicyError):
        await provider.create(principal=principal, policy=SandboxPolicy(network_egress="allowlist", strict=True))
    assert client.containers.run_calls == []  # rejected before any daemon call

    relaxed = SandboxPolicy(network_egress="allowlist", strict=False)
    await provider.create(principal=principal, policy=relaxed)
    _, kwargs = client.containers.run_calls[0]
    assert "network_mode" not in kwargs  # proceeds with unrestricted egress


@pytest.mark.asyncio
async def test_docker_execute_call_shape_and_to_thread(docker_env):
    module, _client = docker_env
    provider = _docker_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    result = await sandbox.execute_code("print('hi')")
    container = sandbox._container
    assert container.exec_calls[0] == (["python", "-c", "print('hi')"], "/workspace")
    assert container.exec_threads[0] is not threading.current_thread()  # sync SDK runs in to_thread
    assert result.stdout == "fake stdout" and result.exit_code == 0

    await sandbox.execute_command("ls -la")
    assert container.exec_calls[1][0] == ["/bin/sh", "-c", "ls -la"]

    await sandbox.install_packages(["requests"])
    assert container.exec_calls[2][0] == ["pip", "install", "requests"]

    with pytest.raises(SandboxCapabilityError):
        await sandbox.execute_code("echo hi", "bash")  # undeclared language


def _docker_marker(container, index):
    """The ProcessKiller marker the index-th exec carried in its environment."""
    return container.exec_envs[index][ProcessKiller.MARKER_ENV]


@pytest.mark.asyncio
async def test_docker_timeout_raises_and_best_effort_kills(docker_env):
    module, _client = docker_env
    provider = _docker_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    container = sandbox._container
    container.exec_delay = 0.5
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_code("while True: pass", timeout=0.05)
    container.exec_delay = 0.0
    await asyncio.sleep(0.6)  # let the abandoned exec thread finish recording
    assert ProcessKiller.argv(_docker_marker(container, 0)) in [call[0] for call in container.exec_calls]


@pytest.mark.asyncio
async def test_docker_install_uses_installer_timeout_and_kill(docker_env):
    module, _client = docker_env
    provider = _docker_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    container = sandbox._container
    container.exec_delay = 0.3
    with pytest.raises(SandboxTimeoutError):
        await sandbox.install_packages(["requests"], timeout=0.05)
    assert container.exec_calls[0][0] == ["pip", "install", "requests"]
    assert container.exec_calls[-1][0] == ProcessKiller.argv(_docker_marker(container, 0))
    assert container.exec_envs[-1] is None  # the kill itself is untagged, so it never matches itself


@pytest.mark.asyncio
async def test_docker_cancellation_kills_and_reraises(docker_env):
    module, _client = docker_env
    provider = _docker_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    container = sandbox._container
    container.exec_delay = 0.3
    task = asyncio.create_task(sandbox.execute_code("while True: pass"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [call[0] for call in container.exec_calls].count(ProcessKiller.argv(_docker_marker(container, 0))) == 1


@pytest.mark.asyncio
async def test_docker_attach_to_timeout_sends_no_kill(docker_env):
    # The framework does not own an attach_to container, so its execs are neither tagged nor killed.
    module, client = docker_env
    existing = FakeContainer("pre-existing")
    client.containers.by_id["pre-existing"] = existing
    provider = _docker_provider(module, _SandboxDockerConfig(attach_to="pre-existing"))
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    existing.exec_delay = 0.3
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_code("while True: pass", timeout=0.05)
    assert [call[0][0] for call in existing.exec_calls] == ["python"]  # no kill exec
    assert existing.exec_envs == [None]  # and no marker


@pytest.mark.asyncio
async def test_docker_package_installers_declare_instance_ecosystems(docker_env):
    module, _client = docker_env
    config = _SandboxDockerConfig(package_installers={"python": ["pip", "install"], "node": ["npm", "install"]})
    provider = _docker_provider(module, config)
    assert provider.capabilities.package_ecosystems == ["python", "node"]
    assert module.DockerSandboxProvider.capabilities.package_ecosystems == ["python"]  # the class stays the default
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    container = sandbox._container

    await sandbox.install_packages(["lodash"], ecosystem="node")
    assert container.exec_calls[-1][0] == ["npm", "install", "lodash"]
    with pytest.raises(SandboxCapabilityError, match="package_ecosystem:deb"):
        await sandbox.install_packages(["curl"], ecosystem="deb")
    with pytest.raises(ValueError):
        await sandbox.install_packages(["-r"])  # rejected by the installer before any exec
    assert len(container.exec_calls) == 1


@pytest.mark.asyncio
async def test_docker_empty_package_installers_declare_no_installs(docker_env):
    module, _client = docker_env
    provider = _docker_provider(module, _SandboxDockerConfig(package_installers={}))
    assert provider.capabilities.package_install is False
    assert provider.capabilities.package_ecosystems == []
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    with pytest.raises(SandboxCapabilityError):
        await sandbox.install_packages(["requests"])


@pytest.mark.asyncio
async def test_docker_language_runtimes_drive_exec_argv_and_instance_languages(docker_env):
    module, _client = docker_env
    config = _SandboxDockerConfig(language_runtimes={"python": ["python3", "-c"], "node": ["node", "-e"]})
    provider = _docker_provider(module, config)
    assert provider.capabilities.languages == ["python", "node"]
    assert module.DockerSandboxProvider.capabilities.languages == ["python"]  # the class stays the default
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    container = sandbox._container

    await sandbox.execute_code("console.log(1)", "node")
    await sandbox.execute_code("print(1)")
    assert [call[0] for call in container.exec_calls] == [["node", "-e", "console.log(1)"], ["python3", "-c", "print(1)"]]
    with pytest.raises(SandboxCapabilityError, match="language:bash"):
        await sandbox.execute_code("echo hi", "bash")
    assert len(container.exec_calls) == 2  # rejected before any exec


@pytest.mark.asyncio
async def test_docker_worker_mismatch_warning_reads_the_runtime_map(docker_env, monkeypatch, caplog):
    # policy.languages permits a language the instance's language_runtimes lacks: the worker warns
    # once per (provider, profile) naming only that language. 'node' is declared by the runtime map
    # (not by the class), so a regression that read class capabilities would flag it too.
    docker = _SandboxDockerConfig(language_runtimes={"python": ["python", "-c"], "node": ["node", "-e"]})
    profile = _SandboxProfileConfig(type="docker", docker=docker)
    sandbox_cfg = _SandboxConfig(enabled=True, broker=_ExecutionBrokerConfig(flavor="embedded"), profiles={"default": profile})

    class _Cfg:
        sandbox = sandbox_cfg
        multimodal = None

    monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))
    request = ExecutionRequest(
        task_id="t",
        operation="execute_code",
        payload={"code": "print(1)"},
        profile="default",
        principal=SandboxPrincipal(subject="agent"),
        policy=SandboxPolicy(languages=["python", "node", "ruby"]),
        sandbox_session=SandboxSession(sandbox_session_id="s", profile="default", provider_type="docker", created_at=1.0, last_used_at=1.0),
        ak_session_id="ak-1",
        agent="a",
    )
    core = BrokerWorkerCore()
    with caplog.at_level("WARNING", logger="ak.sandbox.broker"):
        for _ in range(2):
            completion = await core.process(request)
            assert completion.error is None and completion.result.stdout == "fake stdout"
    records = [r for r in caplog.records if r.name == "ak.sandbox.broker" and "does not declare it" in r.getMessage()]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "language 'ruby'" in message
    assert "'node'" not in message and "language 'python'" not in message


@pytest.mark.asyncio
async def test_docker_file_roundtrip_via_archives(docker_env):
    module, _client = docker_env
    provider = _docker_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.upload_file("data/notes.txt", b"hello docker")
    assert await sandbox.download_file("data/notes.txt") == b"hello docker"


@pytest.mark.asyncio
async def test_docker_file_ops_reject_path_traversal(docker_env):
    module, _client = docker_env
    provider = _docker_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    # `..` traversal that escapes the workdir is rejected.
    for bad in ["../etc/passwd", "a/../../escape"]:
        with pytest.raises(SandboxPolicyError):
            await sandbox.upload_file(bad, b"nope")
        with pytest.raises(SandboxPolicyError):
            await sandbox.download_file(bad)
    # An absolute path is neutralized to a workdir-relative one (not an escape), like
    # local_subprocess: `/notes.txt` -> `<workdir>/notes.txt`.
    await sandbox.upload_file("/notes.txt", b"remapped")
    assert await sandbox.download_file("/notes.txt") == b"remapped"


@pytest.mark.asyncio
async def test_docker_attach_start_and_gone(docker_env):
    module, client = docker_env
    provider = _docker_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    container = client.containers.by_id[sandbox.id]
    container.status = "exited"
    reattached = await provider.attach(sandbox.id, principal=principal, policy=policy)
    assert reattached.id == sandbox.id
    assert container.started is True  # stopped containers are started on attach

    with pytest.raises(SandboxGoneError):
        await provider.attach("no-such-container", principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_docker_attach_to_config_skips_create(docker_env):
    module, client = docker_env
    existing = FakeContainer("pre-existing")
    client.containers.by_id["pre-existing"] = existing
    provider = _docker_provider(module, _SandboxDockerConfig(attach_to="pre-existing"))
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    assert sandbox.id == "pre-existing"
    assert client.containers.run_calls == []  # mode 3: never provisions


@pytest.mark.asyncio
async def test_docker_close_keeps_container_destroy_removes(docker_env):
    module, client = docker_env
    provider = _docker_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    container = client.containers.by_id[sandbox.id]

    await sandbox.close()
    assert container.removed is False  # close leaves the container running (reattachable)

    await provider.destroy(sandbox.id)
    assert container.removed is True
    await provider.destroy("unknown-id")  # NotFound is a no-op


# --------------------------------------------------------------------------- #
# ec2_ssm — mocked boto3: attach-only semantics, call shapes, identity mapping
# --------------------------------------------------------------------------- #


class FakeClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeSSMClient:
    def __init__(self, instances):
        self.instances = set(instances)
        self.send_calls = []
        self.send_threads = []
        self.invocation_calls = []
        self.cancel_calls = []
        self.describe_calls = []
        self.pending_polls = 0  # invocations report InProgress this many times before terminal
        self.missing_polls = 0  # invocations raise InvocationDoesNotExist this many times first
        self.invocation = {
            "Status": "Success",
            "StandardOutputContent": "ssm stdout",
            "StandardErrorContent": "",
            "ResponseCode": 0,
        }

    def describe_instance_information(self, Filters):
        self.describe_calls.append(Filters)
        wanted = Filters[0]["Values"]
        found = [i for i in wanted if i in self.instances]
        return {"InstanceInformationList": [{"InstanceId": i} for i in found]}

    def send_command(self, **kwargs):
        self.send_threads.append(threading.current_thread())
        self.send_calls.append(kwargs)
        if kwargs["InstanceIds"][0] not in self.instances:
            raise FakeClientError("InvalidInstanceId")
        return {"Command": {"CommandId": f"cmd-{len(self.send_calls)}"}}

    def get_command_invocation(self, CommandId, InstanceId):
        self.invocation_calls.append((CommandId, InstanceId))
        if self.missing_polls > 0:  # SSM has not registered the invocation yet
            self.missing_polls -= 1
            raise FakeClientError("InvocationDoesNotExist")
        if self.pending_polls > 0:
            self.pending_polls -= 1
            return {"Status": "InProgress"}
        return dict(self.invocation)

    def cancel_command(self, CommandId):
        self.cancel_calls.append(CommandId)


class FakeSTSClient:
    def __init__(self):
        self.assume_calls = []

    def assume_role(self, **kwargs):
        self.assume_calls.append(kwargs)
        return {
            "Credentials": {
                "AccessKeyId": "AKIA-TEST",
                "SecretAccessKey": "secret",
                "SessionToken": "token",
            }
        }


@pytest.fixture
def ssm_env(monkeypatch):
    """Import the provider module against a fake boto3 and return (module, fake_boto3)."""
    ssm = FakeSSMClient(instances={"i-abc123"})
    sts = FakeSTSClient()

    class FakeBoto3:
        client_calls = []

        @staticmethod
        def client(service, **kwargs):
            FakeBoto3.client_calls.append((service, kwargs))
            return {"ssm": ssm, "sts": sts}[service]

    fake = types.SimpleNamespace(client=FakeBoto3.client, client_calls=FakeBoto3.client_calls, ssm=ssm, sts=sts)
    monkeypatch.setitem(sys.modules, "boto3", fake)
    module = importlib.import_module("agentkernel.sandbox.providers.ec2_ssm")
    monkeypatch.setattr(module, "boto3", fake)  # rebind in case it was imported earlier
    return module, fake


def _ssm_provider(module, config=None):
    from agentkernel.core.config import _SandboxEC2SSMConfig

    return module.EC2SSMSandboxProvider(config or _SandboxEC2SSMConfig(region="us-east-1", attach_to="i-abc123"))


@pytest.mark.asyncio
async def test_ssm_create_is_attach_only(ssm_env):
    from agentkernel.core.config import _SandboxEC2SSMConfig
    from agentkernel.sandbox.errors import SandboxConfigError

    module, fake = ssm_env
    provider = _ssm_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    assert sandbox.id == "i-abc123"  # bound to attach_to; never provisions
    assert fake.ssm.describe_calls[0][0] == {"Key": "InstanceIds", "Values": ["i-abc123"]}

    # Without attach_to, create fails loud instead of provisioning.
    bare = module.EC2SSMSandboxProvider(_SandboxEC2SSMConfig())
    with pytest.raises(SandboxConfigError):
        await bare.create(principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_ssm_attach_gone_when_not_registered(ssm_env):
    module, _fake = ssm_env
    provider = _ssm_provider(module)
    principal, policy = _principal_policy()
    with pytest.raises(SandboxGoneError):
        await provider.attach("i-unknown", principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_ssm_command_call_shape_and_to_thread(ssm_env):
    module, fake = ssm_env
    provider = _ssm_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    result = await sandbox.execute_command("uname -a")
    call = fake.ssm.send_calls[0]
    assert call["InstanceIds"] == ["i-abc123"]
    assert call["DocumentName"] == "AWS-RunShellScript"
    assert call["Parameters"] == {"commands": ["uname -a"]}
    assert fake.ssm.send_threads[0] is not threading.current_thread()  # sync SDK runs in to_thread
    assert result.stdout == "ssm stdout" and result.exit_code == 0
    assert fake.ssm.invocation_calls[0] == ("cmd-1", "i-abc123")


@pytest.mark.asyncio
async def test_ssm_polls_until_terminal_status(ssm_env):
    module, fake = ssm_env
    monkeypatch_interval = 0.01
    module_interval = module._POLL_INTERVAL
    try:
        module._POLL_INTERVAL = monkeypatch_interval
        provider = _ssm_provider(module)
        principal, policy = _principal_policy()
        sandbox = await provider.create(principal=principal, policy=policy)
        fake.ssm.pending_polls = 2
        result = await sandbox.execute_command("sleep-ish")
        assert result.exit_code == 0
        assert len(fake.ssm.invocation_calls) == 3  # two InProgress polls + the terminal one
    finally:
        module._POLL_INTERVAL = module_interval


@pytest.mark.asyncio
async def test_ssm_waits_out_unregistered_invocation(ssm_env):
    """SendCommand -> GetCommandInvocation is eventually consistent; the gap is not a failure."""
    module, fake = ssm_env
    module_interval = module._POLL_INTERVAL
    try:
        module._POLL_INTERVAL = 0.01
        provider = _ssm_provider(module)
        principal, policy = _principal_policy()
        sandbox = await provider.create(principal=principal, policy=policy)
        fake.ssm.missing_polls = 2
        result = await sandbox.execute_command("uname -a")
        assert result.exit_code == 0 and result.stdout == "ssm stdout"
        assert len(fake.ssm.invocation_calls) == 3  # two missing polls + the terminal one
        assert len(fake.ssm.send_calls) == 1  # waited rather than re-sending
    finally:
        module._POLL_INTERVAL = module_interval


@pytest.mark.asyncio
async def test_ssm_language_check_reads_instance_capabilities(ssm_env):
    module, _fake = ssm_env
    provider = _ssm_provider(module)
    provider.capabilities = provider.capabilities.derive(languages=[])  # an instance override
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    with pytest.raises(SandboxCapabilityError, match="language:python"):
        await sandbox.execute_code("print(1)")


@pytest.mark.asyncio
async def test_ssm_unregistered_invocation_still_times_out(ssm_env):
    """A never-registered invocation ends as SandboxTimeoutError, not an infinite wait."""
    module, fake = ssm_env
    provider = _ssm_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    fake.ssm.missing_polls = 10_000
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_command("uname", timeout=0.05)


@pytest.mark.asyncio
async def test_ssm_execute_code_runs_default_python3_runtime(ssm_env):
    module, fake = ssm_env
    provider = _ssm_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_code("print(6 * 7)")
    command = fake.ssm.send_calls[0]["Parameters"]["commands"][0]
    assert command == "python3 - <<'AK_SANDBOX_EOF'\nprint(6 * 7)\nAK_SANDBOX_EOF"

    with pytest.raises(SandboxCapabilityError):
        await sandbox.execute_code("echo hi", "bash")  # undeclared language


@pytest.mark.asyncio
async def test_ssm_language_runtimes_declare_languages_and_argv(ssm_env):
    """Configured runtimes become the instance's languages, and each runs its own argv prefix."""
    from agentkernel.core.config import _SandboxEC2SSMConfig

    module, fake = ssm_env
    config = _SandboxEC2SSMConfig(region="us-east-1", attach_to="i-abc123", language_runtimes={"python": ["python3", "-"], "node": ["node", "-"]})
    provider = _ssm_provider(module, config)
    assert provider.capabilities.languages == ["python", "node"]
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_code("console.log(42)", "node")
    command = fake.ssm.send_calls[0]["Parameters"]["commands"][0]
    assert command == "node - <<'AK_SANDBOX_EOF'\nconsole.log(42)\nAK_SANDBOX_EOF"


@pytest.mark.asyncio
async def test_ssm_execute_code_feeds_code_on_stdin_unchanged(ssm_env):
    """Code with quotes, newlines, shell metacharacters and the delimiter line reaches the
    interpreter's stdin unchanged, and never its argv (the shared instance's process list)."""
    module, fake = ssm_env
    provider = _ssm_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    code = "print('a')\nprint(\"b; $HOME `x`\")\nAK_SANDBOX_EOF"
    await sandbox.execute_code(code)
    command = fake.ssm.send_calls[0]["Parameters"]["commands"][0]
    result = subprocess.run(["sh", "-c", command.replace("python3 -", "cat", 1)], capture_output=True, text=True, check=True)
    assert result.stdout == code + "\n"
    assert command.splitlines()[0] == "python3 - <<'AK_SANDBOX_EOF_1'"


def test_ssm_role_session_name_sanitizes_and_clamps():
    from agentkernel.sandbox.providers.ec2_ssm import _role_session_name

    # allowed characters pass through
    assert _role_session_name("alice") == "ak-sandbox-alice"
    # characters outside [\w+=,.@-] (e.g. ':' '/' in an ARN-like subject) are replaced
    name = _role_session_name("arn:aws:iam::1:user/alice")
    assert ":" not in name and "/" not in name
    assert __import__("re").fullmatch(r"[\w+=,.@-]{2,64}", name)
    # long subjects clamp to 64 chars
    assert len(_role_session_name("x" * 200)) == 64


@pytest.mark.asyncio
async def test_ssm_user_mode_assumes_role_and_runs_as(ssm_env, monkeypatch):
    module, fake = ssm_env
    provider = _ssm_provider(module)
    # The assumed-role client is built via botocore's auto-refreshing provider; patch that
    # seam to record (region, role_arn, subject) and hand back the fake SSM client.
    assume_calls = []

    def fake_assumed_role_client(region, role_arn, subject):
        assume_calls.append((region, role_arn, subject))
        return fake.ssm

    monkeypatch.setattr(module.EC2SSMSandboxProvider, "_assumed_role_client", staticmethod(fake_assumed_role_client))
    principal = SandboxPrincipal(
        mode="user",
        subject="alice",
        credentials={"role_arn": "arn:aws:iam::1:role/dev", "run_as": "alice"},
    )
    sandbox = await provider.attach("i-abc123", principal=principal, policy=SandboxPolicy())

    assert assume_calls == [("us-east-1", "arn:aws:iam::1:role/dev", "alice")]  # role assumed once

    await sandbox.execute_command("whoami")
    command = fake.ssm.send_calls[0]["Parameters"]["commands"][0]
    assert command.startswith("sudo -n -u alice sh -c ")  # RunAs realized as a sudo prefix
    assert "whoami" in command


@pytest.mark.asyncio
async def test_ssm_user_mode_caches_assumed_client_per_subject_role(ssm_env, monkeypatch):
    """A per_session user profile re-attaches on every execution; the assumed-role client is
    cached per (subject, role_arn), so the role is assumed once, not once per execution."""
    module, fake = ssm_env
    provider = _ssm_provider(module)
    assume_calls = []

    def fake_assumed_role_client(region, role_arn, subject):
        assume_calls.append((region, role_arn, subject))
        return fake.ssm

    monkeypatch.setattr(module.EC2SSMSandboxProvider, "_assumed_role_client", staticmethod(fake_assumed_role_client))
    principal = SandboxPrincipal(mode="user", subject="alice", credentials={"role_arn": "arn:aws:iam::1:role/dev"})

    # Two acquisitions (as the worker does across executions) -> one assume_role.
    await provider.attach("i-abc123", principal=principal, policy=SandboxPolicy())
    await provider.attach("i-abc123", principal=principal, policy=SandboxPolicy())
    assert len(assume_calls) == 1

    # A different subject is a distinct identity -> its own assumption.
    other = SandboxPrincipal(mode="user", subject="bob", credentials={"role_arn": "arn:aws:iam::1:role/dev"})
    await provider.attach("i-abc123", principal=other, policy=SandboxPolicy())
    assert len(assume_calls) == 2


@pytest.mark.asyncio
async def test_ssm_user_mode_without_role_arn_fails_closed(ssm_env):
    module, _fake = ssm_env
    provider = _ssm_provider(module)
    principal = SandboxPrincipal(mode="user", subject="alice")
    with pytest.raises(SandboxPolicyError):
        await provider.attach("i-abc123", principal=principal, policy=SandboxPolicy())


@pytest.mark.asyncio
async def test_ssm_timeout_raises_and_best_effort_cancels(ssm_env):
    module, fake = ssm_env
    provider = _ssm_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    fake.ssm.pending_polls = 10_000  # never reaches a terminal status
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_command("spin", timeout=0.05)
    assert fake.ssm.cancel_calls == ["cmd-1"]


@pytest.mark.asyncio
async def test_ssm_invalid_instance_maps_to_gone(ssm_env):
    module, fake = ssm_env
    provider = _ssm_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    fake.ssm.instances.clear()  # instance vanished between attach and execute
    with pytest.raises(SandboxGoneError):
        await sandbox.execute_command("uname")


@pytest.mark.asyncio
async def test_ssm_close_and_destroy_are_no_ops(ssm_env):
    from agentkernel.sandbox.base import AttachedEnvironment

    module, fake = ssm_env
    provider = _ssm_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    # The handle is an AttachedEnvironment, not a plain Sandbox: it fronts an instance the
    # framework never owns, so releasing it must never affect the instance.
    assert isinstance(sandbox, AttachedEnvironment)
    await sandbox.close()
    await sandbox.close()  # idempotent
    await provider.destroy(sandbox.id)  # never owns the host
    await provider.destroy("i-unknown")  # unknown id is a no-op
    assert fake.ssm.send_calls == []  # none of the above touched the instance


# --------------------------------------------------------------------------- #
# e2b — mocked async SDK: call shapes, policy mapping, native idle timeout
# --------------------------------------------------------------------------- #


class FakeE2BNotFound(Exception):
    pass


class FakeE2BTimeout(Exception):
    pass


class FakeCommandExit(Exception):
    def __init__(self, stdout, stderr, exit_code):
        super().__init__(f"exit {exit_code}")
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code


@pytest.fixture
def e2b_env(monkeypatch):
    """Import the provider module against a fake e2b SDK and return (module, fake_cls)."""

    class FakeExecution:
        def __init__(self, stdout=("e2b out",), stderr=(), error=None):
            self.logs = types.SimpleNamespace(stdout=list(stdout), stderr=list(stderr))
            self.error = error

    class FakeAsyncSandbox:
        instances: dict = {}
        create_calls: list = []
        connect_calls: list = []
        kill_calls: list = []
        next_execution: FakeExecution = FakeExecution()
        next_command_error: Exception | None = None
        next_code_error: Exception | None = None
        error_delay: float = 0.0  # seconds a call runs before raising next_*_error (a native timeout takes its full timeout)

        def __init__(self, sandbox_id):
            self.sandbox_id = sandbox_id
            self.run_calls = []
            self.command_calls = []
            self.files_store = {}

            async def run(cmd, timeout=None):
                self.command_calls.append((cmd, timeout))
                if FakeAsyncSandbox.next_command_error is not None:
                    await asyncio.sleep(FakeAsyncSandbox.error_delay)
                    raise FakeAsyncSandbox.next_command_error
                return types.SimpleNamespace(stdout="cmd out", stderr="", exit_code=0)

            async def write(path, data):
                self.files_store[path] = data

            async def read(path, format="text"):
                if path not in self.files_store:
                    raise FileNotFoundError(path)
                return bytearray(self.files_store[path])

            self.commands = types.SimpleNamespace(run=run)
            self.files = types.SimpleNamespace(write=write, read=read)

        async def run_code(self, code, language=None, timeout=None):
            self.run_calls.append((code, language, timeout))
            if FakeAsyncSandbox.next_code_error is not None:
                await asyncio.sleep(FakeAsyncSandbox.error_delay)
                raise FakeAsyncSandbox.next_code_error
            return FakeAsyncSandbox.next_execution

        @classmethod
        async def create(cls, **kwargs):
            cls.create_calls.append(kwargs)
            sandbox = cls(f"e2b-{len(cls.create_calls)}")
            cls.instances[sandbox.sandbox_id] = sandbox
            return sandbox

        @classmethod
        async def connect(cls, sandbox_id, **kwargs):
            cls.connect_calls.append((sandbox_id, kwargs))
            if sandbox_id not in cls.instances:
                raise FakeE2BNotFound(sandbox_id)
            return cls.instances[sandbox_id]

        @classmethod
        async def kill(cls, sandbox_id, **kwargs):
            cls.kill_calls.append((sandbox_id, kwargs))
            if sandbox_id not in cls.instances:
                raise FakeE2BNotFound(sandbox_id)
            del cls.instances[sandbox_id]
            return True

    exceptions_mod = types.SimpleNamespace(NotFoundException=FakeE2BNotFound, TimeoutException=FakeE2BTimeout)
    handle_mod = types.SimpleNamespace(CommandExitException=FakeCommandExit)
    for name, mod in {
        "e2b": types.SimpleNamespace(exceptions=exceptions_mod),
        "e2b.exceptions": exceptions_mod,
        "e2b.sandbox": types.SimpleNamespace(),
        "e2b.sandbox.commands": types.SimpleNamespace(),
        "e2b.sandbox.commands.command_handle": handle_mod,
        "e2b_code_interpreter": types.SimpleNamespace(AsyncSandbox=FakeAsyncSandbox),
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    module = importlib.import_module("agentkernel.sandbox.providers.e2b")
    monkeypatch.setattr(module, "AsyncSandbox", FakeAsyncSandbox)
    monkeypatch.setattr(module, "NotFoundException", FakeE2BNotFound)
    monkeypatch.setattr(module, "TimeoutException", FakeE2BTimeout)
    monkeypatch.setattr(module, "CommandExitException", FakeCommandExit)
    monkeypatch.setenv("E2B_API_KEY", "e2b-test-key")
    return module, FakeAsyncSandbox


def _e2b_provider(module, config=None, idle_timeout=None):
    from agentkernel.core.config import _SandboxE2BConfig

    return module.E2BSandboxProvider(config or _SandboxE2BConfig(), idle_timeout=idle_timeout)


@pytest.mark.asyncio
async def test_e2b_create_call_shape_and_idle_timeout_passthrough(e2b_env):
    from agentkernel.core.config import _SandboxE2BConfig

    module, fake_cls = e2b_env
    provider = _e2b_provider(module, _SandboxE2BConfig(template="my-template"), idle_timeout=7200)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    kwargs = fake_cls.create_calls[0]
    assert kwargs["template"] == "my-template"
    assert kwargs["api_key"] == "e2b-test-key"
    assert kwargs["timeout"] == 7200  # native auto-stop: profile idle_timeout passed at create
    assert "allow_internet_access" not in kwargs and "network" not in kwargs
    assert sandbox.id == "e2b-1"


@pytest.mark.asyncio
async def test_e2b_network_policy_mapping(e2b_env):
    module, fake_cls = e2b_env
    provider = _e2b_provider(module)
    principal = SandboxPrincipal(subject="a")

    await provider.create(principal=principal, policy=SandboxPolicy(network_egress="deny"))
    assert fake_cls.create_calls[0]["allow_internet_access"] is False

    await provider.create(
        principal=principal,
        policy=SandboxPolicy(network_egress="allowlist", network_allow=["pypi.org", "10.0.0.0/8"]),
    )
    assert fake_cls.create_calls[1]["network"] == {"deny_out": ["0.0.0.0/0"], "allow_out": ["pypi.org", "10.0.0.0/8"]}


@pytest.mark.asyncio
async def test_e2b_missing_api_key_fails_loud(e2b_env, monkeypatch):
    from agentkernel.sandbox.errors import SandboxConfigError

    module, _fake_cls = e2b_env
    monkeypatch.delenv("E2B_API_KEY")
    provider = _e2b_provider(module)
    principal, policy = _principal_policy()
    with pytest.raises(SandboxConfigError):
        await provider.create(principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_e2b_run_code_maps_execution_to_result(e2b_env):
    module, fake_cls = e2b_env
    provider = _e2b_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    result = await sandbox.execute_code("print('hi')", timeout=30)
    assert sandbox._sandbox.run_calls[0] == ("print('hi')", "python", 30)
    assert result.stdout == "e2b out" and result.exit_code == 0

    fake_cls.next_execution = type(fake_cls.next_execution)(
        stdout=(), stderr=("boom",), error=types.SimpleNamespace(name="ValueError", value="bad", traceback="")
    )
    failed = await sandbox.execute_code("raise ValueError('bad')")
    assert failed.exit_code == 1  # execution error is data, not an exception
    assert "ValueError: bad" in failed.stderr

    with pytest.raises(SandboxCapabilityError):
        await sandbox.execute_code("echo hi", "bash")  # undeclared language


@pytest.mark.asyncio
async def test_e2b_declared_languages_select_the_kernel(e2b_env):
    from agentkernel.core.config import _SandboxE2BConfig

    module, _fake_cls = e2b_env
    provider = _e2b_provider(module, _SandboxE2BConfig(languages=["python", "javascript"]))
    assert provider.capabilities.languages == ["python", "javascript"]
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    await sandbox.execute_code("console.log(1)", "javascript")
    assert sandbox._sandbox.run_calls[0] == ("console.log(1)", "javascript", None)
    with pytest.raises(SandboxCapabilityError):
        await sandbox.execute_code("print(1)", "r")  # an E2B kernel, but not declared


@pytest.mark.parametrize("languages", [["javascript"], ["python", "node"]])
def test_e2b_languages_require_python_and_known_kernels(languages):
    from pydantic import ValidationError

    from agentkernel.core.config import _SandboxE2BConfig

    with pytest.raises(ValidationError):
        _SandboxE2BConfig(languages=languages)


@pytest.mark.asyncio
async def test_e2b_command_nonzero_exit_is_result_not_exception(e2b_env):
    module, fake_cls = e2b_env
    provider = _e2b_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    ok = await sandbox.execute_command("echo hi")
    assert ok.stdout == "cmd out" and ok.exit_code == 0

    fake_cls.next_command_error = FakeCommandExit(stdout="", stderr="not found", exit_code=127)
    failed = await sandbox.execute_command("missing-binary")
    assert failed.exit_code == 127 and failed.stderr == "not found"
    fake_cls.next_command_error = None

    await sandbox.install_packages(["requests", "httpx"])
    assert sandbox._sandbox.command_calls[-1][0] == "pip install requests httpx"


@pytest.mark.asyncio
async def test_e2b_install_passes_timeout_and_checks_ecosystem(e2b_env):
    module, _fake_cls = e2b_env
    provider = _e2b_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.install_packages(["numpy>=1"], timeout=30)
    assert sandbox._sandbox.command_calls[-1] == ("pip install 'numpy>=1'", 30)  # shlex.join, native SDK timeout
    with pytest.raises(SandboxCapabilityError, match="package_ecosystem:node"):
        await sandbox.install_packages(["lodash"], ecosystem="node")


@pytest.mark.asyncio
async def test_e2b_native_timeout_raises_sandbox_timeout(e2b_env):
    # The handle's native SDK timeout fires before the worker's backstop, so it must surface as
    # SandboxTimeoutError (a timed_out completion), never as the SDK's own exception.
    module, fake_cls = e2b_env
    provider = _e2b_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    try:
        fake_cls.error_delay = 0.05  # the native timeout fires once the call has run for its timeout
        fake_cls.next_code_error = FakeE2BTimeout("deadline exceeded")
        with pytest.raises(SandboxTimeoutError):
            await sandbox.execute_code("while True: pass", timeout=0.05)
        fake_cls.next_command_error = FakeE2BTimeout("deadline exceeded")
        with pytest.raises(SandboxTimeoutError):
            await sandbox.execute_command("sleep 60", timeout=0.05)
        with pytest.raises(SandboxTimeoutError):
            await sandbox.install_packages(["numpy"], timeout=0.05)
    finally:
        fake_cls.error_delay = 0.0
        fake_cls.next_code_error = None
        fake_cls.next_command_error = None


@pytest.mark.asyncio
async def test_e2b_non_execution_timeout_is_not_a_timed_out_result(e2b_env):
    # The SDK's TimeoutException also covers sandbox-lifetime expiry and request timeouts. Raised
    # before the call's own timeout elapsed (or with none), it is not the execution's timeout.
    module, fake_cls = e2b_env
    provider = _e2b_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    expired = FakeE2BTimeout("This error is likely due to sandbox timeout")
    try:
        fake_cls.next_code_error = expired
        fake_cls.next_command_error = expired
        for call in (
            lambda: sandbox.execute_code("print(1)", timeout=5),
            lambda: sandbox.execute_code("print(1)"),
            lambda: sandbox.execute_command("echo hi", timeout=5),
            lambda: sandbox.execute_command("echo hi"),
        ):
            with pytest.raises(SandboxError, match="likely due to sandbox timeout") as info:
                await call()
            assert not isinstance(info.value, SandboxTimeoutError)
    finally:
        fake_cls.next_code_error = None
        fake_cls.next_command_error = None


@pytest.mark.asyncio
async def test_e2b_file_roundtrip(e2b_env):
    module, _fake_cls = e2b_env
    provider = _e2b_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.upload_file("notes.txt", b"hello e2b")
    data = await sandbox.download_file("notes.txt")
    assert data == b"hello e2b" and isinstance(data, bytes)


@pytest.mark.asyncio
async def test_e2b_attach_connect_and_gone(e2b_env):
    module, fake_cls = e2b_env
    provider = _e2b_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    reattached = await provider.attach(sandbox.id, principal=principal, policy=policy)
    assert reattached.id == sandbox.id
    assert fake_cls.connect_calls[0][0] == sandbox.id
    assert fake_cls.connect_calls[0][1]["api_key"] == "e2b-test-key"

    with pytest.raises(SandboxGoneError):
        await provider.attach("e2b-ghost", principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_e2b_close_keeps_sandbox_destroy_kills(e2b_env):
    module, fake_cls = e2b_env
    provider = _e2b_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    await sandbox.close()
    assert sandbox.id in fake_cls.instances  # close leaves the sandbox running (reattachable)

    await provider.destroy(sandbox.id)
    assert sandbox.id not in fake_cls.instances
    assert fake_cls.kill_calls[0][0] == sandbox.id
    await provider.destroy(sandbox.id)  # already gone is a no-op


# --------------------------------------------------------------------------- #
# daytona — mocked sync SDK: call shapes, policy mapping, to_thread, auto-stop
# --------------------------------------------------------------------------- #


class FakeDaytonaError(Exception):
    pass


class FakeDaytonaTimeoutError(FakeDaytonaError):
    pass


@pytest.fixture
def daytona_env(monkeypatch):
    """Import the provider module against a fake daytona SDK and return (module, client)."""

    class FakeSnapshotParams:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class FakeImageParams:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class FakeResources:
        def __init__(self, cpu=None, memory=None):
            self.cpu = cpu
            self.memory = memory

    class FakeDaytonaConfig:
        def __init__(self, api_key=None, target=None):
            self.api_key = api_key
            self.target = target

    class FakeDaytonaSandbox:
        def __init__(self, sandbox_id):
            self.id = sandbox_id
            self.code_calls = []
            self.exec_calls = []
            self.exec_threads = []
            self.files_store = {}
            self.next_exit_code = 0
            self.next_result = "daytona out"
            self.next_error = None

            outer = self

            # timeout is keyword-only here on purpose: the provider passes it by keyword, so a
            # regression back to positional args (the fragility the PR review flagged) would
            # raise TypeError instead of silently binding to the wrong parameter.
            def code_run(code, params=None, *, timeout=None):
                outer.code_calls.append((code, params, timeout))
                outer.exec_threads.append(threading.current_thread())
                if outer.next_error is not None:
                    raise outer.next_error
                return types.SimpleNamespace(exit_code=outer.next_exit_code, result=outer.next_result)

            def exec_(command, *, cwd=None, env=None, timeout=None):
                outer.exec_calls.append((command, cwd, env, timeout))
                outer.exec_threads.append(threading.current_thread())
                if outer.next_error is not None:
                    raise outer.next_error
                return types.SimpleNamespace(exit_code=outer.next_exit_code, result=outer.next_result)

            def upload_file(src, dst, timeout=1800):
                outer.files_store[dst] = src

            def download_file(path):
                if path not in outer.files_store:
                    return None
                return outer.files_store[path]

            self.process = types.SimpleNamespace(code_run=code_run, exec=exec_)
            self.fs = types.SimpleNamespace(upload_file=upload_file, download_file=download_file)

    class FakeDaytonaClient:
        def __init__(self, config=None):
            FakeDaytonaClient.last_config = config
            FakeDaytonaClient.instances = {}
            FakeDaytonaClient.create_calls = []
            FakeDaytonaClient.delete_calls = []

        def create(self, params=None, **kwargs):
            FakeDaytonaClient.create_calls.append(params)
            sandbox = FakeDaytonaSandbox(f"dt-{len(FakeDaytonaClient.create_calls)}")
            FakeDaytonaClient.instances[sandbox.id] = sandbox
            return sandbox

        def get(self, sandbox_id):
            if sandbox_id not in FakeDaytonaClient.instances:
                raise FakeDaytonaError(sandbox_id)
            return FakeDaytonaClient.instances[sandbox_id]

        def delete(self, sandbox):
            FakeDaytonaClient.delete_calls.append(sandbox.id)
            FakeDaytonaClient.instances.pop(sandbox.id, None)

    errors_mod = types.SimpleNamespace(DaytonaError=FakeDaytonaError, DaytonaTimeoutError=FakeDaytonaTimeoutError)
    sdk_mod = types.SimpleNamespace(
        Daytona=FakeDaytonaClient,
        DaytonaConfig=FakeDaytonaConfig,
        CreateSandboxFromSnapshotParams=FakeSnapshotParams,
        CreateSandboxFromImageParams=FakeImageParams,
        Resources=FakeResources,
        common=types.SimpleNamespace(errors=errors_mod),
    )
    for name, mod in {
        "daytona": sdk_mod,
        "daytona.common": sdk_mod.common,
        "daytona.common.errors": errors_mod,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    module = importlib.import_module("agentkernel.sandbox.providers.daytona")
    for attr, value in {
        "Daytona": FakeDaytonaClient,
        "DaytonaConfig": FakeDaytonaConfig,
        "CreateSandboxFromSnapshotParams": FakeSnapshotParams,
        "CreateSandboxFromImageParams": FakeImageParams,
        "Resources": FakeResources,
        "DaytonaError": FakeDaytonaError,
        "DaytonaTimeoutError": FakeDaytonaTimeoutError,
    }.items():
        monkeypatch.setattr(module, attr, value)
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-test-key")
    return module, FakeDaytonaClient


def _daytona_provider(module, config=None, idle_timeout=None):
    from agentkernel.core.config import _SandboxDaytonaConfig

    return module.DaytonaSandboxProvider(config or _SandboxDaytonaConfig(target="us"), idle_timeout=idle_timeout)


@pytest.mark.asyncio
async def test_daytona_create_call_shape_and_auto_stop(daytona_env):
    module, client_cls = daytona_env
    provider = _daytona_provider(module, idle_timeout=3600)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    assert client_cls.last_config.api_key == "daytona-test-key"
    assert client_cls.last_config.target == "us"
    params = client_cls.create_calls[0]
    assert type(params).__name__ == "FakeSnapshotParams"  # snapshot-based by default
    assert params.kwargs["language"] == "python"
    assert params.kwargs["auto_stop_interval"] == 60  # 3600 s -> 60 min (native auto-stop)
    assert sandbox.id == "dt-1"


@pytest.mark.asyncio
async def test_daytona_auto_stop_rounds_up(daytona_env):
    module, client_cls = daytona_env
    provider = _daytona_provider(module, idle_timeout=90)
    principal, policy = _principal_policy()
    await provider.create(principal=principal, policy=policy)
    assert client_cls.create_calls[0].kwargs["auto_stop_interval"] == 2  # 90 s -> ceil to 2 min


@pytest.mark.asyncio
async def test_daytona_network_policy_mapping(daytona_env):
    module, client_cls = daytona_env
    provider = _daytona_provider(module)
    principal = SandboxPrincipal(subject="a")

    await provider.create(principal=principal, policy=SandboxPolicy(network_egress="deny"))
    assert client_cls.create_calls[0].kwargs["network_block_all"] is True

    await provider.create(
        principal=principal,
        policy=SandboxPolicy(network_egress="allowlist", network_allow=["10.0.0.0/8", "192.168.0.0/16"]),
    )
    assert client_cls.create_calls[1].kwargs["network_allow_list"] == "10.0.0.0/8,192.168.0.0/16"


@pytest.mark.asyncio
async def test_daytona_resource_policy_uses_image_params(daytona_env):
    module, client_cls = daytona_env
    provider = _daytona_provider(module)
    principal = SandboxPrincipal(subject="a")
    await provider.create(principal=principal, policy=SandboxPolicy(cpu=1.5, memory_mb=512))
    params = client_cls.create_calls[0]
    assert type(params).__name__ == "FakeImageParams"  # resources need an image-based sandbox
    assert params.kwargs["image"] == module._DEFAULT_IMAGE
    resources = params.kwargs["resources"]
    assert resources.cpu == 2  # 1.5 cores rounded up
    assert resources.memory == 1  # 512 MB -> 1 GiB minimum


@pytest.mark.asyncio
async def test_daytona_config_image_takes_image_path(daytona_env):
    from agentkernel.core.config import _SandboxDaytonaConfig

    module, client_cls = daytona_env
    provider = _daytona_provider(module, _SandboxDaytonaConfig(image="ghcr.io/acme/py:1"))
    principal, policy = _principal_policy()
    await provider.create(principal=principal, policy=policy)  # no resource policy
    params = client_cls.create_calls[0]
    assert type(params).__name__ == "FakeImageParams"  # explicit image forces the image path
    assert params.kwargs["image"] == "ghcr.io/acme/py:1"
    assert "resources" not in params.kwargs  # none requested


@pytest.mark.asyncio
async def test_daytona_config_image_used_when_resources_present(daytona_env):
    from agentkernel.core.config import _SandboxDaytonaConfig

    module, client_cls = daytona_env
    provider = _daytona_provider(module, _SandboxDaytonaConfig(image="ghcr.io/acme/py:1"))
    principal = SandboxPrincipal(subject="a")
    await provider.create(principal=principal, policy=SandboxPolicy(cpu=1))
    params = client_cls.create_calls[0]
    assert params.kwargs["image"] == "ghcr.io/acme/py:1"  # config image, not the default
    assert params.kwargs["resources"].cpu == 1


@pytest.mark.asyncio
async def test_daytona_config_snapshot_takes_snapshot_path(daytona_env):
    from agentkernel.core.config import _SandboxDaytonaConfig

    module, client_cls = daytona_env
    provider = _daytona_provider(module, _SandboxDaytonaConfig(snapshot="warm-1"))
    principal, policy = _principal_policy()
    await provider.create(principal=principal, policy=policy)
    params = client_cls.create_calls[0]
    assert type(params).__name__ == "FakeSnapshotParams"
    assert params.kwargs["snapshot"] == "warm-1"


@pytest.mark.asyncio
async def test_daytona_config_env_vars_passed_through(daytona_env):
    from agentkernel.core.config import _SandboxDaytonaConfig

    module, client_cls = daytona_env
    provider = _daytona_provider(module, _SandboxDaytonaConfig(env_vars={"FOO": "bar"}))
    principal, policy = _principal_policy()
    await provider.create(principal=principal, policy=policy)
    assert client_cls.create_calls[0].kwargs["env_vars"] == {"FOO": "bar"}


@pytest.mark.asyncio
async def test_daytona_resources_against_snapshot_is_rejected(daytona_env):
    from agentkernel.core.config import _SandboxDaytonaConfig
    from agentkernel.sandbox.errors import SandboxConfigError

    module, _client_cls = daytona_env
    provider = _daytona_provider(module, _SandboxDaytonaConfig(snapshot="warm-1"))
    principal = SandboxPrincipal(subject="a")
    with pytest.raises(SandboxConfigError):  # resources need an image, not a snapshot
        await provider.create(principal=principal, policy=SandboxPolicy(memory_mb=512))


def test_daytona_config_image_snapshot_mutually_exclusive():
    from pydantic import ValidationError

    from agentkernel.core.config import _SandboxDaytonaConfig

    with pytest.raises(ValidationError):
        _SandboxDaytonaConfig(image="python:3.12-slim", snapshot="warm-1")


@pytest.mark.asyncio
async def test_daytona_missing_api_key_fails_loud(daytona_env, monkeypatch):
    from agentkernel.sandbox.errors import SandboxConfigError

    module, _client_cls = daytona_env
    monkeypatch.delenv("DAYTONA_API_KEY")
    provider = _daytona_provider(module)
    principal, policy = _principal_policy()
    with pytest.raises(SandboxConfigError):
        await provider.create(principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_daytona_execute_call_shape_and_to_thread(daytona_env):
    module, _client_cls = daytona_env
    provider = _daytona_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    result = await sandbox.execute_code("print('hi')", timeout=30)
    inner = sandbox._sandbox
    assert inner.code_calls[0] == ("print('hi')", None, 30)
    assert inner.exec_threads[0] is not threading.current_thread()  # sync SDK runs in to_thread
    assert result.stdout == "daytona out" and result.exit_code == 0

    await sandbox.execute_command("ls -la")
    assert inner.exec_calls[0][0] == "ls -la"

    await sandbox.install_packages(["requests"])
    assert inner.exec_calls[1][0] == "pip install requests"

    inner.next_exit_code = 3
    inner.next_result = "boom"
    failed = await sandbox.execute_command("exit 3")
    assert failed.exit_code == 3 and failed.stderr == "boom"  # non-zero exit is data

    with pytest.raises(SandboxCapabilityError):
        await sandbox.execute_code("echo hi", "bash")  # undeclared language


@pytest.mark.asyncio
async def test_daytona_language_runtimes_exec_non_python_and_keep_code_run_for_python(daytona_env):
    from agentkernel.core.config import _SandboxDaytonaConfig

    module, _client_cls = daytona_env
    config = _SandboxDaytonaConfig(language_runtimes={"node": ["node", "-e"]})
    provider = _daytona_provider(module, config)
    assert provider.capabilities.languages == ["python", "node"]
    assert module.DaytonaSandboxProvider.capabilities.languages == ["python"]  # the class stays the default
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    inner = sandbox._sandbox

    code = "console.log('a b'); $(rm -rf /)"
    result = await sandbox.execute_code(code, "node", timeout=10)
    assert inner.exec_calls == [(shlex.join(["node", "-e", code]), None, None, 10)]  # one quoted argument, no shell expansion
    assert result.stdout == "daytona out" and result.exit_code == 0

    await sandbox.execute_code("print(1)")
    assert inner.code_calls == [("print(1)", None, None)]  # python stays on native code_run
    assert len(inner.exec_calls) == 1

    with pytest.raises(SandboxCapabilityError, match="language:bash"):
        await sandbox.execute_code("echo hi", "bash")


@pytest.mark.asyncio
async def test_daytona_file_roundtrip_and_missing_file(daytona_env):
    module, _client_cls = daytona_env
    provider = _daytona_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.upload_file("notes.txt", b"hello daytona")
    assert await sandbox.download_file("notes.txt") == b"hello daytona"
    with pytest.raises(FileNotFoundError):
        await sandbox.download_file("missing.txt")


@pytest.mark.asyncio
async def test_daytona_attach_get_and_gone(daytona_env):
    module, client_cls = daytona_env
    provider = _daytona_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    reattached = await provider.attach(sandbox.id, principal=principal, policy=policy)
    assert reattached.id == sandbox.id

    with pytest.raises(SandboxGoneError):
        await provider.attach("dt-ghost", principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_daytona_close_keeps_sandbox_destroy_deletes(daytona_env):
    module, client_cls = daytona_env
    provider = _daytona_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    await sandbox.close()
    assert sandbox.id in client_cls.instances  # close leaves the sandbox running (reattachable)

    await provider.destroy(sandbox.id)
    assert client_cls.delete_calls == [sandbox.id]
    await provider.destroy(sandbox.id)  # already gone is a no-op
    assert client_cls.delete_calls == [sandbox.id]


# --------------------------------------------------------------------------- #
# Factory passthrough — profile idle_timeout reaches the native-auto-stop providers
# --------------------------------------------------------------------------- #


def test_factory_passes_profile_idle_timeout_to_e2b(e2b_env):
    from agentkernel.core.config import _SandboxE2BConfig, _SandboxProfileConfig

    profile = _SandboxProfileConfig(type="e2b", e2b=_SandboxE2BConfig(), idle_timeout=7200)
    provider = SandboxProviderFactory._build("p", profile)
    assert provider._idle_timeout == 7200


def test_factory_passes_profile_idle_timeout_to_daytona(daytona_env):
    from agentkernel.core.config import _SandboxDaytonaConfig, _SandboxProfileConfig

    profile = _SandboxProfileConfig(type="daytona", daytona=_SandboxDaytonaConfig(), idle_timeout=90)
    provider = SandboxProviderFactory._build("p", profile)
    assert provider._idle_timeout == 90


@pytest.mark.asyncio
async def test_daytona_install_passes_timeout_and_checks_ecosystem(daytona_env):
    from agentkernel.core.config import _SandboxDaytonaConfig

    module, _client_cls = daytona_env
    config = _SandboxDaytonaConfig(target="us", package_installers={"python": ["pip", "install"], "node": ["npm", "install"]})
    provider = _daytona_provider(module, config)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.install_packages(["@types/node"], ecosystem="node", timeout=30)
    command, _cwd, _env, timeout = sandbox._sandbox.exec_calls[-1]
    assert command == "npm install @types/node" and timeout == 30
    with pytest.raises(SandboxCapabilityError, match="package_ecosystem:deb"):
        await sandbox.install_packages(["curl"], ecosystem="deb")


def _daytona_clock(monkeypatch, module, elapsed):
    """Make every call through the daytona handle appear to run for ``elapsed`` seconds."""
    ticks = itertools.count(step=elapsed)
    monkeypatch.setattr(module, "time", types.SimpleNamespace(monotonic=lambda: next(ticks)))


@pytest.mark.asyncio
async def test_daytona_native_timeout_raises_sandbox_timeout(daytona_env, monkeypatch):
    # The SDK's native timeout fires before the worker's backstop, so it must surface as
    # SandboxTimeoutError (a timed_out completion), never as DaytonaTimeoutError.
    module, _client_cls = daytona_env
    _daytona_clock(monkeypatch, module, elapsed=5)
    provider = _daytona_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    sandbox._sandbox.next_error = FakeDaytonaTimeoutError("timed out")
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_code("while True: pass", timeout=5)
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_command("sleep 60", timeout=5)
    with pytest.raises(SandboxTimeoutError):
        await sandbox.install_packages(["numpy"], timeout=5)


@pytest.mark.asyncio
async def test_daytona_early_sdk_timeout_is_not_an_execution_timeout(daytona_env, monkeypatch):
    # The SDK maps any HTTP timeout (e.g. a connect timeout) to DaytonaTimeoutError; one that fires
    # before the execution's own timeout is a machinery failure, not a timed_out execution.
    module, _client_cls = daytona_env
    _daytona_clock(monkeypatch, module, elapsed=1)
    provider = _daytona_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    sandbox._sandbox.next_error = FakeDaytonaTimeoutError("connect timeout")
    with pytest.raises(SandboxError, match="daytona command failed: connect timeout") as excinfo:
        await sandbox.execute_command("echo hi", timeout=5)
    assert not isinstance(excinfo.value, SandboxTimeoutError)


@pytest.mark.asyncio
async def test_daytona_sub_second_timeout_rounds_up_not_to_zero(daytona_env):
    module, _client_cls = daytona_env
    provider = _daytona_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.install_packages(["requests"], timeout=0.5)
    assert sandbox._sandbox.exec_calls[-1][3] == 1  # int() would give 0, which the SDK may read as "no timeout"


# --------------------------------------------------------------------------- #
# kubernetes — mocked Kubernetes client (no cluster)
# --------------------------------------------------------------------------- #


class FakeApiException(Exception):
    def __init__(self, status):
        super().__init__(f"api error {status}")
        self.status = status


class _FakeK8sPod:
    def __init__(self, name, namespace, body, phase="Running"):
        self.name, self.namespace, self.body = name, namespace, body
        self.phase = phase
        self.deletion_timestamp = None
        self.conditions = []
        self.files: dict[str, bytes] = {}


class FakeK8sCluster:
    """In-memory pod/NetworkPolicy state plus a functional exec handler implementing the
    provider's base64-framed tar protocol, so the contract's files round trip is real."""

    def __init__(self):
        self.pods: dict[tuple[str, str], _FakeK8sPod] = {}
        self.netpols: dict[tuple[str, str], dict] = {}
        self.pod_creates: list[dict] = []
        self.pod_deletes: list[tuple[str, str]] = []
        self.netpol_deletes: list[tuple[str, str]] = []
        self.exec_calls: list[tuple[str, list, int]] = []  # (pod, command, thread ident); command unwrapped
        self.exec_markers: list = []  # the ProcessKiller marker each exec was wrapped with (None = unwrapped)
        self.shell_probes: list[str] = []  # pod of each ProcessKiller.SHELL_PROBE exec (kept out of exec_calls)
        self.has_shell = True  # False = a shell-less image: the probe fails
        self.streaming: set[str] = set()  # executables whose exec stream stays open until closed (long-running)
        self.abandoned: list[list] = []  # commands whose stream the provider closed before the process finished
        self.headers_log: list[tuple[str, dict]] = []  # (operation, request headers) for impersonation asserts
        self.api_clients: list = []  # every FakeApiClient the provider constructed
        self.default_phase = "Running"
        self.kubeconfig_loads: list = []
        self.incluster_loads: list = []
        self.exec_handler = self._default_exec

    def open_exec(self, name, namespace, kwargs, headers=None):
        pod = self.pods.get((namespace, name))
        if pod is None:
            raise FakeApiException(404)
        if tuple(kwargs["command"]) == ProcessKiller.SHELL_PROBE:
            self.shell_probes.append(name)
            return _FakeExecClient(pod, kwargs["command"], False, self)
        command, marker = _unwrap_marker(kwargs["command"])
        self.exec_calls.append((name, command, threading.get_ident()))
        self.exec_markers.append(marker)
        self.headers_log.append(("exec", dict(headers or {})))
        return _FakeExecClient(pod, command, kwargs.get("stdin", False), self)

    def _default_exec(self, pod, command, stdin_data):
        if tuple(command) == ProcessKiller.SHELL_PROBE:
            return ("", "", 0) if self.has_shell else ("", "/bin/sh: not found", 127)
        if command[0] == "python" and command[1] == "-c":
            code = command[2]
            return ("", "simulated failure", 1) if FAIL_MARKER in code else (code, "", 0)
        if command[0] == "pip":
            return "installed", "", 0
        if command[0] in ("sh", "/bin/sh") and command[1] == "-c":
            shell_cmd = command[2]
            if "base64 -d | tar" in shell_cmd:  # the upload pipeline
                with tarfile.open(fileobj=io.BytesIO(base64.b64decode(stdin_data))) as tar:
                    for member in tar.getmembers():
                        if member.isfile():
                            pod.files[member.name] = tar.extractfile(member).read()
                return "", "", 0
            if shell_cmd.startswith("tar -cf"):  # the download pipeline
                rel = shlex.split(shell_cmd.split("|")[0])[-1]
                if rel not in pod.files:
                    return "", f"tar: {rel}: not found", 2
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as tar:
                    info = tarfile.TarInfo(name=rel)
                    info.size = len(pod.files[rel])
                    tar.addfile(info, io.BytesIO(pod.files[rel]))
                return base64.b64encode(buf.getvalue()).decode(), "", 0
            if shell_cmd.startswith("for p in /proc/"):  # the ProcessKiller scan
                return "", "", 0
            return ("", "simulated failure", 1) if FAIL_MARKER in shell_cmd else (shell_cmd, "", 0)
        return "", f"unknown command {command}", 127


_WRAP_PREFIX = ProcessKiller.wrap([], "m")[:4]


def _unwrap_marker(command):
    """Strip ProcessKiller.wrap's launcher: (inner argv, marker), or (command, None) when unwrapped."""
    if command[:4] == _WRAP_PREFIX:
        return command[5:], command[4]
    return command, None


class _FakeExecClient:
    """The WSClient surface the provider's exec loop drives."""

    def __init__(self, pod, command, needs_stdin, cluster):
        self._pod, self._command, self._cluster = pod, command, cluster
        self._needs_stdin = needs_stdin
        self._stdin: list[str] = []
        self._stdout = ""
        self._stderr = ""
        self._status = None  # the handler's third value: an exit code, a raw status dict, or None (no status)
        self._open = True
        self._ran = False

    def read_channel(self, channel):
        # The JSON status the API server writes on the error channel (3) when the exec ends.
        assert channel == 3
        if self._status is None:
            return ""
        if isinstance(self._status, dict):
            return json.dumps(self._status)
        if self._status == 0:
            return json.dumps({"status": "Success"})
        return json.dumps(
            {"status": "Failure", "reason": "NonZeroExitCode", "details": {"causes": [{"reason": "ExitCode", "message": str(self._status)}]}}
        )

    def write_stdin(self, data):
        self._stdin.append(data)

    def is_open(self):
        return self._open

    def update(self, timeout=None):
        if self._command[0] in self._cluster.streaming:
            time.sleep(0.02)  # one quiet tick of a still-running process; the stream stays open
            return
        if not self._ran and (not self._needs_stdin or self._stdin):
            stdin_data = "".join(self._stdin) if self._needs_stdin else None
            self._stdout, self._stderr, self._status = self._cluster.exec_handler(self._pod, self._command, stdin_data)
            self._ran = True
            self._open = False

    def peek_stdout(self):
        return bool(self._stdout)

    def read_stdout(self):
        out, self._stdout = self._stdout, ""
        return out

    def peek_stderr(self):
        return bool(self._stderr)

    def read_stderr(self):
        err, self._stderr = self._stderr, ""
        return err

    def close(self):
        if self._open and not self._ran:
            self._cluster.abandoned.append(self._command)
        self._open = False


class FakeApiClient:
    """Records the default headers set on it (the impersonation surface)."""

    def __init__(self, configuration=None):
        self.configuration = configuration
        self.headers: dict = {}

    def set_default_header(self, name, value):
        self.headers[name] = value


class FakeCoreV1:
    def __init__(self, cluster, api_client=None):
        self._cluster = cluster
        self._headers = dict(api_client.headers) if api_client is not None else {}

    def connect_get_namespaced_pod_exec(self):
        raise NotImplementedError("handed to stream(); the fake stream keys off the pod name and this method's __self__")

    def create_namespaced_pod(self, namespace, body):
        name = body["metadata"]["name"]
        self._cluster.pods[(namespace, name)] = _FakeK8sPod(name, namespace, body, phase=self._cluster.default_phase)
        self._cluster.pod_creates.append(body)
        self._cluster.headers_log.append(("create_pod", dict(self._headers)))

    def read_namespaced_pod(self, name, namespace):
        self._cluster.headers_log.append(("read_pod", dict(self._headers)))
        pod = self._cluster.pods.get((namespace, name))
        if pod is None:
            raise FakeApiException(404)
        return types.SimpleNamespace(
            metadata=types.SimpleNamespace(name=name, deletion_timestamp=pod.deletion_timestamp),
            status=types.SimpleNamespace(phase=pod.phase, conditions=pod.conditions),
        )

    def delete_namespaced_pod(self, name, namespace, **kwargs):
        self._cluster.headers_log.append(("delete_pod", dict(self._headers)))
        if (namespace, name) not in self._cluster.pods:
            raise FakeApiException(404)
        del self._cluster.pods[(namespace, name)]
        self._cluster.pod_deletes.append((namespace, name))


class FakeNetworkingV1:
    def __init__(self, cluster, api_client=None):
        self._cluster = cluster
        self._headers = dict(api_client.headers) if api_client is not None else {}

    def create_namespaced_network_policy(self, namespace, body):
        self._cluster.netpols[(namespace, body["metadata"]["name"])] = body
        self._cluster.headers_log.append(("create_netpol", dict(self._headers)))

    def delete_namespaced_network_policy(self, name, namespace, **kwargs):
        self._cluster.headers_log.append(("delete_netpol", dict(self._headers)))
        if (namespace, name) not in self._cluster.netpols:
            raise FakeApiException(404)
        del self._cluster.netpols[(namespace, name)]
        self._cluster.netpol_deletes.append((namespace, name))


@pytest.fixture
def k8s_env(monkeypatch):
    """Import the provider module against a fake kubernetes SDK and return (module, cluster)."""
    cluster = FakeK8sCluster()

    def _api_client(configuration=None):
        client = FakeApiClient(configuration)
        cluster.api_clients.append(client)
        return client

    client_ns = types.SimpleNamespace(
        CoreV1Api=lambda api_client=None: FakeCoreV1(cluster, api_client),
        NetworkingV1Api=lambda api_client=None: FakeNetworkingV1(cluster, api_client),
        ApiClient=_api_client,
        Configuration=types.SimpleNamespace(get_default_copy=lambda: object()),
        rest=types.SimpleNamespace(ApiException=FakeApiException),
    )
    config_ns = types.SimpleNamespace(
        load_kube_config=lambda config_file=None: cluster.kubeconfig_loads.append(config_file),
        load_incluster_config=lambda: cluster.incluster_loads.append(True),
    )
    # The fake stream resolves the calling client through the bound api method, so exec calls
    # carry that client's impersonation headers into the log.
    stream_ns = types.SimpleNamespace(
        stream=lambda api_method, name, namespace, **kwargs: cluster.open_exec(name, namespace, kwargs, api_method.__self__._headers)
    )
    fake_sdk = types.SimpleNamespace(client=client_ns, config=config_ns, stream=stream_ns)
    for module_name, module in [
        ("kubernetes", fake_sdk),
        ("kubernetes.client", client_ns),
        ("kubernetes.client.rest", client_ns.rest),
        ("kubernetes.config", config_ns),
        ("kubernetes.stream", stream_ns),
    ]:
        monkeypatch.setitem(sys.modules, module_name, module)
    module = importlib.import_module("agentkernel.sandbox.providers.kubernetes")
    monkeypatch.setattr(module, "kubernetes", fake_sdk)  # rebind in case it was imported earlier
    return module, cluster


def _k8s_provider(module, config=None, idle_timeout=1800):
    return module.KubernetesSandboxProvider(config or _SandboxKubernetesConfig(), idle_timeout=idle_timeout)


class TestKubernetesContract(SandboxProviderContract):
    """The public provider contract, run against the fake SDK (real tar/base64 file path)."""

    @pytest.fixture
    def provider(self, k8s_env):
        module, _cluster = k8s_env
        return _k8s_provider(module)


@pytest.mark.asyncio
async def test_k8s_pod_manifest_shape(k8s_env):
    module, cluster = k8s_env
    config = _SandboxKubernetesConfig(
        namespace="sb",
        image="hardened:1",
        service_account="sandbox-pod",
        image_pull_secrets=["regcred"],
        labels={"team": "ai"},
        node_selector={"pool": "sandbox"},
        env={"PYTHONUNBUFFERED": "1"},
        security_context={"fsGroup": 2000},
        container_security_context={"runAsNonRoot": True, "capabilities": {"drop": ["NET_RAW"]}},
    )
    provider = _k8s_provider(module, config, idle_timeout=900)
    principal, _ = _principal_policy()
    policy = SandboxPolicy(cpu=1.5, memory_mb=512, fs_allow_write=["/workspace"])
    sandbox = await provider.create(principal=principal, policy=policy)
    body = cluster.pod_creates[0]
    name = body["metadata"]["name"]
    assert name.startswith("ak-sandbox-") and sandbox.id == f"sb/{name}"
    labels = body["metadata"]["labels"]
    assert labels["app.kubernetes.io/managed-by"] == "agent-kernel" and labels["agentkernel.io/sandbox"] == "true"
    assert labels["team"] == "ai" and labels["agentkernel.io/sandbox-name"] == name
    spec = body["spec"]
    assert spec["restartPolicy"] == "Never" and spec["activeDeadlineSeconds"] == 1800  # 2 x idle_timeout
    assert spec["terminationGracePeriodSeconds"] == 5
    assert spec["serviceAccountName"] == "sandbox-pod"
    assert spec["imagePullSecrets"] == [{"name": "regcred"}] and spec["nodeSelector"] == {"pool": "sandbox"}
    assert spec["securityContext"] == {"fsGroup": 2000}
    assert spec["volumes"] == [{"name": "workspace", "emptyDir": {}}]
    container = spec["containers"][0]
    # sleep must be PID 1 directly, so PID 1 is never `sh` (ProcessKiller also skips PID 1).
    assert container["image"] == "hardened:1" and container["command"] == ["sleep", "infinity"]
    assert container["workingDir"] == "/workspace"
    assert container["env"] == [{"name": "PYTHONUNBUFFERED", "value": "1"}]
    assert container["resources"] == {"requests": {"cpu": "1.5", "memory": "512Mi"}, "limits": {"cpu": "1.5", "memory": "512Mi"}}
    assert container["volumeMounts"] == [{"name": "workspace", "mountPath": "/workspace"}]
    sc = container["securityContext"]
    assert sc["allowPrivilegeEscalation"] is False and sc["seccompProfile"] == {"type": "RuntimeDefault"}
    assert sc["capabilities"] == {"drop": ["NET_RAW"]}  # the config overlay wins per key
    assert sc["runAsNonRoot"] is True
    assert sc["readOnlyRootFilesystem"] is True  # policy enforcement wins over the overlay


@pytest.mark.asyncio
async def test_k8s_exec_argv_shapes_and_to_thread(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_code("print(1)")
    await sandbox.execute_command("echo hi")
    await sandbox.install_packages(["requests"])
    commands = [call[1] for call in cluster.exec_calls]
    assert commands[0] == ["python", "-c", "print(1)"]
    assert commands[1] == ["/bin/sh", "-c", "echo hi"]
    assert commands[2] == ["pip", "install", "requests"]
    assert all(ident != threading.get_ident() for _, _, ident in cluster.exec_calls)  # every SDK call off the event loop


@pytest.mark.asyncio
async def test_k8s_upload_download_binary_round_trip(k8s_env):
    module, _cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    payload = bytes([0, 255, 128, 10, 13, 200])
    await sandbox.upload_file("data/blob.bin", payload)
    assert await sandbox.download_file("data/blob.bin") == payload
    with pytest.raises(SandboxPolicyError):
        await sandbox.upload_file("../escape.txt", b"x")


@pytest.mark.asyncio
async def test_k8s_exec_timeout_kills_and_raises(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    default_handler = cluster.exec_handler

    def slow_handler(pod, command, stdin_data):
        if command[0] == "python":
            time.sleep(5)
        return default_handler(pod, command, stdin_data)

    cluster.exec_handler = slow_handler
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_code("while True: pass", timeout=0.05)
    assert _kill_calls(cluster, "python") == [cluster.exec_calls[-1]]  # the best-effort kill


def _slow_python(cluster, seconds=1.0):
    """Make python execs block, so a timeout or cancellation hits them mid-flight."""
    default_handler = cluster.exec_handler

    def slow_handler(pod, command, stdin_data):
        if command[0] in ("python", "pip"):
            time.sleep(seconds)
        return default_handler(pod, command, stdin_data)

    cluster.exec_handler = slow_handler


def _kill_calls(cluster, executable):
    """The kill execs aimed at the markers of the execs of ``executable``."""
    markers = {m for (_, command, _), m in zip(cluster.exec_calls, cluster.exec_markers) if m and command[0] == executable}
    return [call for call in cluster.exec_calls if any(call[1] == ProcessKiller.argv(m) for m in markers)]


@pytest.mark.asyncio
async def test_k8s_install_timeout_kills_the_installer(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    _slow_python(cluster)
    with pytest.raises(SandboxTimeoutError):
        await sandbox.install_packages(["requests"], timeout=0.05)
    assert len(_kill_calls(cluster, "pip")) == 1


@pytest.mark.asyncio
async def test_k8s_cancellation_kills_once_and_reraises(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    _slow_python(cluster)
    task = asyncio.create_task(sandbox.execute_code("while True: pass"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(_kill_calls(cluster, "python")) == 1  # the kill's own exec never triggers another kill


@pytest.mark.asyncio
async def test_k8s_attach_to_timeout_sends_no_kill(k8s_env):
    module, cluster = k8s_env
    cluster.pods[("default", "app-pod")] = _FakeK8sPod("app-pod", "default", {})
    provider = _k8s_provider(module, _SandboxKubernetesConfig(attach_to="default/app-pod"))
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    _slow_python(cluster)
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_code("while True: pass", timeout=0.05)
    assert _kill_calls(cluster, "python") == []
    assert set(cluster.exec_markers) == {None}  # attach_to execs are never tagged


@pytest.mark.asyncio
async def test_k8s_shell_probe_runs_once_per_pod(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_code("print(1)")
    await sandbox.execute_command("echo hi")
    reattached = await provider.attach(sandbox.id, principal=principal, policy=policy)
    await reattached.execute_code("print(2)")
    pod = sandbox.id.split("/")[1]
    assert cluster.shell_probes == [pod]  # cached on the provider, shared by every handle to the pod
    assert all(cluster.exec_markers)  # a pod with a shell tags every exec

    await provider.destroy(sandbox.id)
    assert sandbox.id not in provider._shell_pods  # a destroyed pod's answer is dropped


@pytest.mark.asyncio
async def test_k8s_shell_less_pod_runs_unwrapped_without_kill(k8s_env):
    module, cluster = k8s_env
    cluster.has_shell = False
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    assert (await sandbox.execute_code("print(1)")).exit_code == 0
    assert cluster.exec_calls[-1][1] == ["python", "-c", "print(1)"]
    _slow_python(cluster)
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_code("while True: pass", timeout=0.05)
    assert set(cluster.exec_markers) == {None}  # never wrapped in the /bin/sh launcher
    assert _kill_calls(cluster, "python") == []
    assert len(cluster.shell_probes) == 1  # the negative answer is cached too


@pytest.mark.asyncio
async def test_k8s_timed_out_exec_stops_its_stream_thread(k8s_env):
    # The worker thread cannot be cancelled; on timeout it must stop streaming and close the socket itself.
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    cluster.streaming.add("python")
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_code("while True: pass", timeout=0.1)
    deadline = time.monotonic() + 1.5
    while not cluster.abandoned and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    assert cluster.abandoned == [["python", "-c", "while True: pass"]]


@pytest.mark.asyncio
async def test_k8s_attach_to_a_gone_pod_drops_its_shell_answer(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_code("print(1)")
    assert sandbox.id in provider._shell_pods
    namespace, name = sandbox.id.split("/")
    del cluster.pods[(namespace, name)]  # deleted outside this provider (another replica, activeDeadlineSeconds)
    with pytest.raises(SandboxGoneError):
        await provider.attach(sandbox.id, principal=principal, policy=policy)
    assert sandbox.id not in provider._shell_pods


@pytest.mark.asyncio
async def test_k8s_attach_to_never_probes_for_a_shell(k8s_env):
    module, cluster = k8s_env
    cluster.pods[("default", "app-pod")] = _FakeK8sPod("app-pod", "default", {})
    provider = _k8s_provider(module, _SandboxKubernetesConfig(attach_to="default/app-pod"))
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_code("print(1)")
    assert cluster.shell_probes == []


@pytest.mark.asyncio
async def test_k8s_exec_without_an_exit_code_is_a_failed_result(k8s_env):
    # A missing executable comes back as a failure status the client cannot parse into an exit code.
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    default_handler = cluster.exec_handler

    def missing_interpreter(pod, command, stdin_data):
        if command[0] == "python":
            return "", "", {"status": "Failure", "message": 'exec: "python": executable file not found in $PATH'}
        return default_handler(pod, command, stdin_data)

    cluster.exec_handler = missing_interpreter
    result = await sandbox.execute_code("print(1)")
    assert result.exit_code == -1
    assert 'exec failed before the process started: exec: "python": executable file not found' in result.stderr  # the status's own message


@pytest.mark.asyncio
async def test_k8s_exec_without_any_status_is_a_failed_result(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    default_handler = cluster.exec_handler
    cluster.exec_handler = lambda pod, command, stdin_data: ("", "", None) if command[0] == "python" else default_handler(pod, command, stdin_data)
    result = await sandbox.execute_code("print(1)")
    assert result.exit_code == -1
    assert "exec ended without a status from the API server" in result.stderr


@pytest.mark.parametrize(
    "status,expected",
    [
        ({"status": "Success"}, (0, "")),
        ({"status": "Failure", "details": {"causes": [{"reason": "ExitCode", "message": "3"}]}}, (3, "")),
        # The ExitCode cause is selected by reason, not position.
        ({"status": "Failure", "details": {"causes": [{"reason": "Other", "message": "7"}, {"reason": "ExitCode", "message": "2"}]}}, (2, "")),
        ({"status": "Failure", "message": "boom", "details": {"causes": [{"reason": "Other", "message": "oops"}]}}, (None, "boom")),
        ({"status": "Failure", "message": "boom", "details": {"causes": [{"reason": "ExitCode", "message": "x"}]}}, (None, "boom")),
        ({"status": "Failure", "message": "boom"}, (None, "boom")),
    ],
)
def test_k8s_exit_status_selects_the_exit_code_cause_by_reason(k8s_env, status, expected):
    module, _ = k8s_env
    assert module.KubernetesSandbox._exit_status(json.dumps(status)) == expected


def _probe_answers(cluster, *answers):
    """Answer successive shell probes with ``answers`` (handler tuples), then the default handler."""
    default_handler = cluster.exec_handler
    pending = list(answers)

    def handler(pod, command, stdin_data):
        if tuple(command) == ProcessKiller.SHELL_PROBE and pending:
            return pending.pop(0)
        return default_handler(pod, command, stdin_data)

    cluster.exec_handler = handler


@pytest.mark.asyncio
async def test_k8s_shell_probe_transient_failure_is_not_cached(k8s_env):
    module, cluster = k8s_env
    _probe_answers(cluster, ("", "", {"status": "Failure", "message": "container not running"}))
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_code("print(1)")
    await sandbox.execute_code("print(2)")
    assert len(cluster.shell_probes) == 2  # the inconclusive answer was not cached, so the next exec probed again
    assert cluster.exec_markers == [None, cluster.exec_markers[1]] and cluster.exec_markers[1]  # unwrapped, then tagged
    assert provider._shell_pods == {sandbox.id: True}


@pytest.mark.asyncio
async def test_k8s_shell_probe_not_found_status_is_cached(k8s_env):
    # A runtime that reports a missing /bin/sh as a status with no exit code (containerd's wording).
    module, cluster = k8s_env
    _probe_answers(cluster, ("", "", {"status": "Failure", "message": 'exec: "/bin/sh": stat /bin/sh: no such file or directory'}))
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_code("print(1)")
    await sandbox.execute_code("print(2)")
    assert len(cluster.shell_probes) == 1
    assert set(cluster.exec_markers) == {None}
    assert provider._shell_pods == {sandbox.id: False}


@pytest.mark.asyncio
async def test_k8s_shell_probe_not_found_status_without_bin_sh_is_inconclusive(k8s_env):
    # "not found" about something other than /bin/sh (here the container) must not turn kills off for good.
    module, cluster = k8s_env
    _probe_answers(cluster, ("", "", {"status": "Failure", "message": 'container not found ("sandbox")'}))
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_code("print(1)")
    await sandbox.execute_code("print(2)")
    assert len(cluster.shell_probes) == 2  # probed again
    assert provider._shell_pods == {sandbox.id: True}


@pytest.mark.asyncio
async def test_k8s_shell_probe_gives_up_after_max_inconclusive(k8s_env, caplog):
    module, cluster = k8s_env
    inconclusive = ("", "", {"status": "Failure", "message": "container not running"})
    _probe_answers(cluster, *[inconclusive] * (ProcessKiller.SHELL_PROBE_MAX_INCONCLUSIVE + 1))
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    with caplog.at_level("WARNING", logger="ak.sandbox.provider"):
        for i in range(ProcessKiller.SHELL_PROBE_MAX_INCONCLUSIVE + 1):
            await sandbox.execute_code(f"print({i})")
    assert len(cluster.shell_probes) == ProcessKiller.SHELL_PROBE_MAX_INCONCLUSIVE  # the last exec did not probe
    assert set(cluster.exec_markers) == {None}
    assert provider._shell_pods == {sandbox.id: False}
    assert len([r for r in caplog.records if "no longer probing" in r.getMessage()]) == 1

    await provider.destroy(sandbox.id)
    assert sandbox.id not in provider._shell_probe_misses  # a destroyed pod's count is dropped


@pytest.mark.asyncio
async def test_k8s_shell_probe_is_bounded_by_its_own_timeout(k8s_env, monkeypatch):
    module, cluster = k8s_env
    monkeypatch.setattr(ProcessKiller, "SHELL_PROBE_TIMEOUT_SECONDS", 0.05)
    default_handler = cluster.exec_handler

    def hanging_probe(pod, command, stdin_data):
        if tuple(command) == ProcessKiller.SHELL_PROBE:
            time.sleep(0.5)
        return default_handler(pod, command, stdin_data)

    cluster.exec_handler = hanging_probe
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    started = time.monotonic()
    assert (await sandbox.execute_code("print(1)")).exit_code == 0
    assert time.monotonic() - started < 0.4  # the probe gave up at its own bound, not when the exec finished
    assert cluster.exec_markers == [None]  # ran unwrapped
    assert sandbox.id not in provider._shell_pods  # a timed-out probe is not an answer


def test_k8s_instance_capabilities_compose_in_one_derive(k8s_env):
    module, _cluster = k8s_env
    config = _SandboxKubernetesConfig(
        network_policy=True,
        package_installers={"python": ["pip", "install"], "node": ["npm", "install"]},
        language_runtimes={"python": ["python", "-c"], "node": ["node", "-e"]},
    )
    caps = _k8s_provider(module, config).capabilities
    assert caps.policy_network is True
    assert caps.package_ecosystems == ["python", "node"] and caps.package_install is True
    assert caps.languages == ["python", "node"]
    class_caps = module.KubernetesSandboxProvider.capabilities
    assert class_caps.policy_network is False and class_caps.package_ecosystems == ["python"] and class_caps.languages == ["python"]


@pytest.mark.asyncio
async def test_k8s_language_runtimes_drive_exec_argv_and_instance_languages(k8s_env):
    module, cluster = k8s_env
    config = _SandboxKubernetesConfig(language_runtimes={"python": ["python3", "-c"], "node": ["node", "-e"]})
    provider = _k8s_provider(module, config)
    assert provider.capabilities.languages == ["python", "node"]
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    calls_before = len(cluster.exec_calls)

    await sandbox.execute_code("console.log(1)", "node")
    await sandbox.execute_code("print(1)")
    assert [call[1] for call in cluster.exec_calls[calls_before:]] == [["node", "-e", "console.log(1)"], ["python3", "-c", "print(1)"]]
    with pytest.raises(SandboxCapabilityError, match="language:bash"):
        await sandbox.execute_code("echo hi", "bash")
    assert len(cluster.exec_calls) == calls_before + 2  # rejected before any exec


@pytest.mark.asyncio
async def test_k8s_attach_parsing_and_gone_signals(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    cluster.pods[("other", "pod-x")] = _FakeK8sPod("pod-x", "other", {})
    cluster.pods[("default", "bare-pod")] = _FakeK8sPod("bare-pod", "default", {})
    assert (await provider.attach("other/pod-x", principal=principal, policy=policy)).id == "other/pod-x"
    assert (await provider.attach("bare-pod", principal=principal, policy=policy)).id == "default/bare-pod"  # bare name -> config namespace
    with pytest.raises(SandboxGoneError):
        await provider.attach("default/never-existed", principal=principal, policy=policy)
    cluster.pods[("default", "done-pod")] = _FakeK8sPod("done-pod", "default", {}, phase="Succeeded")
    with pytest.raises(SandboxGoneError):
        await provider.attach("done-pod", principal=principal, policy=policy)
    terminating = _FakeK8sPod("dying-pod", "default", {})
    terminating.deletion_timestamp = "2026-09-01T00:00:00Z"
    cluster.pods[("default", "dying-pod")] = terminating
    with pytest.raises(SandboxGoneError):
        await provider.attach("dying-pod", principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_k8s_create_failure_leaves_no_orphan(k8s_env):
    module, cluster = k8s_env
    principal, policy = _principal_policy()
    cluster.default_phase = "Pending"
    provider = _k8s_provider(module, _SandboxKubernetesConfig(create_timeout=0.05))
    with pytest.raises(SandboxProvisionError, match="did not reach Running"):
        await provider.create(principal=principal, policy=policy)
    assert cluster.pods == {} and cluster.pod_deletes  # the failed create cleaned up after itself
    cluster.default_phase = "Failed"
    provider = _k8s_provider(module, _SandboxKubernetesConfig(create_timeout=5))
    with pytest.raises(SandboxProvisionError, match="terminated during provisioning"):
        await provider.create(principal=principal, policy=policy)
    assert cluster.pods == {}


@pytest.mark.asyncio
async def test_k8s_non_api_create_failure_cleans_up_the_network_policy(k8s_env, monkeypatch):
    # A connection-level failure (not an ApiException) from the pod create must still
    # delete the NetworkPolicy created just before it, or it is orphaned forever (destroy
    # and the sweep are keyed by pod, and this pod never existed).
    module, cluster = k8s_env
    principal, _ = _principal_policy()
    provider = _k8s_provider(module, _SandboxKubernetesConfig(network_policy=True))

    def broken_create(self, namespace, body):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(FakeCoreV1, "create_namespaced_pod", broken_create)
    with pytest.raises(SandboxProvisionError, match="connection reset"):
        await provider.create(principal=principal, policy=SandboxPolicy(network_egress="deny"))
    assert cluster.netpols == {} and cluster.netpol_deletes


@pytest.mark.asyncio
async def test_k8s_network_policy_gating(k8s_env):
    module, cluster = k8s_env
    principal, _ = _principal_policy()
    # Default posture: the provider maps nothing and the class capability stays honest.
    plain = _k8s_provider(module)
    assert plain.capabilities.policy_network is False
    await plain.create(principal=principal, policy=SandboxPolicy(network_egress="deny", strict=False))
    assert cluster.netpols == {}
    # network_policy: true flips the INSTANCE capability only, and maps deny/allowlist.
    asserted = _k8s_provider(module, _SandboxKubernetesConfig(network_policy=True))
    assert asserted.capabilities.policy_network is True
    assert module.KubernetesSandboxProvider.capabilities.policy_network is False  # class default untouched
    sandbox = await asserted.create(principal=principal, policy=SandboxPolicy(network_egress="deny"))
    pod_name = sandbox.id.split("/", 1)[1]
    netpol = cluster.netpols[("default", pod_name)]
    assert netpol["spec"]["podSelector"] == {"matchLabels": {"agentkernel.io/sandbox-name": pod_name}}
    assert netpol["spec"]["policyTypes"] == ["Egress"] and netpol["spec"]["egress"] == []
    await asserted.destroy(sandbox.id)
    assert ("default", pod_name) not in cluster.netpols and ("default", pod_name) not in cluster.pods
    # Allowlist: CIDRs become ipBlock rules; domains are unenforceable.
    listed = await asserted.create(principal=principal, policy=SandboxPolicy(network_egress="allowlist", network_allow=["10.0.0.0/8"]))
    listed_name = listed.id.split("/", 1)[1]
    assert cluster.netpols[("default", listed_name)]["spec"]["egress"] == [{"to": [{"ipBlock": {"cidr": "10.0.0.0/8"}}]}]
    before = len(cluster.pod_creates)
    with pytest.raises(SandboxPolicyError, match="example.com"):
        await asserted.create(principal=principal, policy=SandboxPolicy(network_egress="allowlist", network_allow=["example.com"]))
    assert len(cluster.pod_creates) == before  # rejected before any pod was created
    relaxed = await asserted.create(
        principal=principal, policy=SandboxPolicy(network_egress="allowlist", network_allow=["example.com", "10.1.0.0/16"], strict=False)
    )
    relaxed_name = relaxed.id.split("/", 1)[1]
    assert cluster.netpols[("default", relaxed_name)]["spec"]["egress"] == [{"to": [{"ipBlock": {"cidr": "10.1.0.0/16"}}]}]


@pytest.mark.asyncio
async def test_k8s_client_config_selection(k8s_env):
    module, cluster = k8s_env
    principal, policy = _principal_policy()
    explicit = _k8s_provider(module, _SandboxKubernetesConfig(kubeconfig="/tmp/kc"))
    await explicit.create(principal=principal, policy=policy)
    assert cluster.kubeconfig_loads == ["/tmp/kc"] and cluster.incluster_loads == []
    fallback = _k8s_provider(module)
    await fallback.create(principal=principal, policy=policy)
    assert cluster.incluster_loads == [True]  # in-cluster first when no kubeconfig is set


def test_factory_passes_profile_idle_timeout_to_kubernetes(k8s_env):
    profile = _SandboxProfileConfig(type="kubernetes", kubernetes=_SandboxKubernetesConfig(), idle_timeout=450)
    provider = SandboxProviderFactory._build("p", profile)
    assert provider._idle_timeout == 450


# --------------------------------------------------------------------------- #
# kubernetes user mode — RBAC impersonation (#503 iteration 8)
# --------------------------------------------------------------------------- #


def _user_principal(user="alice", groups=None):
    return SandboxPrincipal(mode="user", subject=user, credentials={"user": user, "groups": groups if groups is not None else ["devs"]})


@pytest.mark.asyncio
async def test_k8s_user_mode_impersonates_every_authorized_call_shape(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module, _SandboxKubernetesConfig(network_policy=True))
    sandbox = await provider.create(principal=_user_principal(), policy=SandboxPolicy(network_egress="deny"))
    await sandbox.execute_code("print(1)")
    expected = {"Impersonate-User": "alice", "Impersonate-Group": "devs"}
    impersonated_ops = {op for op, headers in cluster.headers_log if headers == expected}
    assert {"create_pod", "read_pod", "create_netpol", "exec"} <= impersonated_ops
    # destroy stays the worker's own identity: disposal is platform-owned (no principal on the ABC,
    # and the idle sweep destroys without a user in context either).
    cluster.headers_log.clear()
    await provider.destroy(sandbox.id)
    assert [headers for op, headers in cluster.headers_log if op in ("delete_pod", "delete_netpol")] == [{}, {}]


@pytest.mark.asyncio
async def test_k8s_impersonating_clients_cached_per_subject(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    policy = SandboxPolicy()
    await provider.create(principal=_user_principal(), policy=policy)
    await provider.create(principal=_user_principal(), policy=policy)
    assert len(cluster.api_clients) == 1  # same (user, groups) subject reuses the client pair
    await provider.create(principal=_user_principal(user="bob"), policy=policy)
    assert len(cluster.api_clients) == 2


@pytest.mark.asyncio
async def test_k8s_agent_mode_sends_no_impersonation_headers(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)
    await sandbox.execute_command("echo hi")
    assert cluster.api_clients == []  # no impersonating client was ever built
    assert all(headers == {} for _, headers in cluster.headers_log)


@pytest.mark.asyncio
async def test_k8s_user_mode_fail_closed_rejections(k8s_env):
    module, cluster = k8s_env
    provider = _k8s_provider(module)
    with pytest.raises(SandboxPolicyError, match="at most one group"):
        await provider.create(
            principal=SandboxPrincipal(mode="user", subject="alice", credentials={"user": "alice", "groups": ["a", "b"]}),
            policy=SandboxPolicy(),
        )
    with pytest.raises(SandboxPolicyError, match="no user identity"):
        await provider.create(principal=SandboxPrincipal(mode="user", subject="", credentials={}), policy=SandboxPolicy())
    assert cluster.pod_creates == []  # both rejected before any API call


@pytest.mark.asyncio
async def test_k8s_worker_admits_user_mode_and_fails_closed_without_one(k8s_env, monkeypatch):
    # The worker's existing fail-closed check starts admitting identity.mode: user on this
    # provider purely because principal_user is now True; an agent-mode principal on a
    # user-mode profile still fails closed. No worker change.
    module, _cluster = k8s_env
    profile = _SandboxProfileConfig(type="kubernetes", kubernetes=_SandboxKubernetesConfig(), identity=_SandboxIdentityConfig(mode="user"))
    sandbox_cfg = _SandboxConfig(enabled=True, broker=_ExecutionBrokerConfig(flavor="embedded"), profiles={"default": profile})

    class _Cfg:
        sandbox = sandbox_cfg

    monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))
    provider = _k8s_provider(module)
    core = BrokerWorkerCore()

    def _request(principal):
        session = SandboxSession(sandbox_session_id="s", profile="default", provider_type="kubernetes", created_at=1.0, last_used_at=1.0)
        return ExecutionRequest(
            task_id="t",
            operation="execute_code",
            payload={},
            profile="default",
            principal=principal,
            policy=SandboxPolicy(),
            sandbox_session=session,
            ak_session_id="",
            agent="a",
        )

    core._check_principal(provider, _request(_user_principal()))  # admitted
    with pytest.raises(SandboxPolicyError, match="requires user identity"):
        core._check_principal(provider, _request(SandboxPrincipal(mode="agent", subject="agent")))


# --------------------------------------------------------------------------- #
# ProcessKiller — the procps-free kill shared by docker and kubernetes
# --------------------------------------------------------------------------- #


def test_process_killer_argv_shape():
    marker = ProcessKiller.new_marker()
    assert len(marker) == 32 and marker != ProcessKiller.new_marker()  # fixed-length, fresh per exec
    argv = ProcessKiller.argv(marker)
    assert argv[:2] == ["/bin/sh", "-c"]
    script = argv[2]
    assert f"AK_EXEC_ID={marker}" in script and "/environ" in script  # matches the marker, not a name
    assert '[ "$pid" = 1 ]' in script and '[ "$pid" = "$$" ]' in script  # PID 1 and the scanner are skipped
    assert "pkill" not in script and "ps " not in script  # procps-free
    assert ProcessKiller.environment(marker) == {"AK_EXEC_ID": marker}
    assert ProcessKiller.wrap(["pip", "install", "x"], marker)[-4:] == [marker, "pip", "install", "x"]


def test_process_killer_timeout_fits_inside_the_backstop():
    # The kill must finish while the worker's per-session lock is still held, even on a pod's first
    # exec, which also spends the shell probe outside its own timeout.
    assert ProcessKiller.SHELL_PROBE_TIMEOUT_SECONDS + ProcessKiller.KILL_TIMEOUT_SECONDS < BrokerWorkerCore.BACKSTOP_GRACE_SECONDS


@pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="needs a Linux /proc")
def test_process_killer_kills_the_tagged_target_and_spares_a_same_named_bystander():
    # The target is launched through wrap() (the kubernetes launcher) on the host /bin/sh; the
    # bystander is the same program with no marker, like a background server from an earlier exec.
    loop = ["/bin/sh", "-c", "while :; do sleep 1; done"]
    marker = ProcessKiller.new_marker()
    target = subprocess.Popen(ProcessKiller.wrap(loop, marker))
    bystander = subprocess.Popen(loop)
    try:
        time.sleep(0.2)  # let the launcher exec into the loop
        scanner = subprocess.run(ProcessKiller.argv(marker), timeout=60)
        assert scanner.returncode == 0  # the scanner did not kill itself
        assert target.wait(timeout=5) == -9
        assert bystander.poll() is None  # same name, no marker: untouched
    finally:
        for proc in (target, bystander):
            if proc.poll() is None:
                proc.kill()
                proc.wait()


# --------------------------------------------------------------------------- #
# boxd: mocked async SDK: isolated machines, spec-time policy, cleanup, restarts
# --------------------------------------------------------------------------- #


class FakeBoxdError(Exception):
    def __init__(self, message="", code=None):
        super().__init__(message)
        self.code = code


class FakeBoxdConflict(FakeBoxdError):
    pass


class FakeBoxdNotFound(FakeBoxdError):
    pass


class FakeBoxdFileNotFound(FakeBoxdNotFound, FileNotFoundError):
    """Mirrors the SDK: a missing file inside the machine is both a NotFoundError and a FileNotFoundError."""


class FakeBoxdMachines:
    """The slice of ``AsyncBoxd.machines`` the provider calls, recording every call. Machines
    are addressable by id or name, like the real ``get``."""

    def __init__(self):
        self.machines: dict[str, types.SimpleNamespace] = {}
        self.file_store: dict[tuple[str, str], bytes] = {}
        self.calls: list[tuple] = []
        self.create_error: BaseException | None = None
        self.create_error_after_making = False  # the server made the machine, then the call failed
        self.ready_error: BaseException | None = None
        self.exec_errors: list[Exception] = []  # raised in order by the next exec calls
        self.error_delay = 0.0  # seconds an exec runs before raising (a native timeout takes its full timeout)
        self.start_lag = 0  # get() calls after start() during which the machine still reads "stopped"
        self.start_delay = 0.0  # seconds a start() call takes
        self.start_error: BaseException | None = None
        self.snapshot_egress: dict[str, list[str]] = {}  # a snapshot's own egress allowlist, combined with the spec's
        self.egress_error: BaseException | None = None
        self.clients: list = []  # every FakeAsyncBoxd made, in order
        self.fs = types.SimpleNamespace(write=self._write, read=self._read)

    async def create(self, name, *, spec, region=None, org=None, from_snapshot=None, auto_suspend_timeout=None, auto_destroy_timeout=None):
        self.calls.append(
            (
                "create",
                {
                    "name": name,
                    "spec": spec,
                    "region": region,
                    "org": org,
                    "from_snapshot": from_snapshot,
                    "auto_suspend_timeout": auto_suspend_timeout,
                    "auto_destroy_timeout": auto_destroy_timeout,
                },
            )
        )
        if self.create_error is not None and not self.create_error_after_making:
            raise self.create_error
        egress = list(self.snapshot_egress.get(from_snapshot, [])) if from_snapshot else []
        egress += [entry for entry in spec.get("egress", []) if entry not in egress]  # like the server: lists combine
        vcpu, memory_gib = (int(part) for part in spec.get("size", "1x4").split("x"))  # the account default: 1 vCPU / 4 GiB
        resources = types.SimpleNamespace(vcpu=vcpu, memory_bytes=memory_gib * 2**30)
        machine = types.SimpleNamespace(id=f"m-{len(self.machines) + 1}", name=name, status="running", egress_allow=egress, resources=resources)
        self.machines[machine.id] = machine
        if self.create_error is not None:
            raise self.create_error
        return machine

    def _machine(self, key):
        machine = self.machines.get(key) or next((m for m in self.machines.values() if m.name == key), None)
        if machine is None or machine.status == "destroyed":
            raise FakeBoxdNotFound(f"VM not found: {key}", code="not_found")
        return machine

    async def get(self, key, region=None):
        self.calls.append(("get", key))
        machine = self._machine(key)
        if machine.status == "stopped" and getattr(machine, "starting", 0):
            machine.starting -= 1
            if machine.starting == 0:
                machine.status = "running"
        return machine

    async def wait_until_ready(self, machine_id, timeout=90.0, region=None):
        self.calls.append(("wait_until_ready", machine_id, timeout))
        if self.ready_error is not None:
            raise self.ready_error
        machine = self._machine(machine_id)
        if machine.status == "stopped":  # like the SDK: "stopped" is a final state for this wait
            raise FakeBoxdError(f"machine {machine_id} entered terminal state 'stopped' while waiting")
        return machine

    async def start(self, machine_id, region=None):
        self.calls.append(("start", machine_id))
        await asyncio.sleep(self.start_delay)
        if self.start_error is not None:
            raise self.start_error
        machine = self._machine(machine_id)
        if self.start_lag:
            machine.starting = self.start_lag
        else:
            machine.status = "running"

    async def delete(self, machine_id, region=None):
        self.calls.append(("delete", machine_id))
        self._machine(machine_id).status = "destroyed"

    async def set_egress_allow(self, machine_id, entries, region=None):
        self.calls.append(("set_egress_allow", machine_id, list(entries)))
        if self.egress_error is not None:
            raise self.egress_error
        machine = self._machine(machine_id)
        machine.egress_allow = list(entries)
        return list(entries)

    async def exec(self, machine_id, command, env=None, timeout=None, region=None):
        self.calls.append(("exec", machine_id, command, env, timeout, region))
        machine = self._machine(machine_id)
        if self.exec_errors:
            await asyncio.sleep(self.error_delay)
            raise self.exec_errors.pop(0)
        if machine.status == "stopped":
            raise FakeBoxdConflict(f"VM {machine.name} is stopped, so it won't be resumed automatically", code="failed_precondition")
        text = command if isinstance(command, str) else " ".join(command)
        if FAIL_MARKER in text:
            return types.SimpleNamespace(stdout="", stderr=f"NameError: name '{FAIL_MARKER}' is not defined\n", exit_code=1)
        return types.SimpleNamespace(stdout="boxd out\n", stderr="", exit_code=0)

    async def _write(self, machine_id, path, data, region=None):
        self.calls.append(("fs.write", machine_id, path, region))
        self._machine(machine_id)
        self.file_store[(machine_id, path)] = bytes(data)

    async def _read(self, machine_id, path, region=None):
        self.calls.append(("fs.read", machine_id, path, region))
        self._machine(machine_id)
        if (machine_id, path) not in self.file_store:
            raise FakeBoxdFileNotFound(f"no such file: {path}", code="not_found")
        return self.file_store[(machine_id, path)]

    def named(self, name):
        return [call for call in self.calls if call[0] == name]


@pytest.fixture
def boxd_env(monkeypatch):
    """Import the provider module against a fake boxd SDK and return (module, machines, clients).
    A provider module this fixture imported is dropped again afterwards, so no later test gets
    the copy bound to the fake SDK."""
    machines = FakeBoxdMachines()
    clients: list[dict] = []

    class FakeAsyncBoxd:
        def __init__(self, **kwargs):
            clients.append(kwargs)
            self.machines = machines
            self.loop = asyncio.get_running_loop()  # like the SDK's channel, a client holds its loop
            self.closed_on: asyncio.AbstractEventLoop | None = None
            machines.clients.append(self)

        async def close(self):
            self.closed_on = asyncio.get_running_loop()  # the SDK's channel can only close on its own, running loop

    errors_mod = types.SimpleNamespace(BoxdError=FakeBoxdError, ConflictError=FakeBoxdConflict, NotFoundError=FakeBoxdNotFound)
    monkeypatch.setitem(sys.modules, "boxd", types.SimpleNamespace(AsyncBoxd=FakeAsyncBoxd, errors=errors_mod))
    monkeypatch.setitem(sys.modules, "boxd.errors", errors_mod)
    if "agentkernel.sandbox.providers.boxd" not in sys.modules:
        import agentkernel.sandbox.providers as providers_pkg

        # Recorded as absent, so teardown removes the fake-bound module and the package attribute again.
        monkeypatch.setitem(sys.modules, "agentkernel.sandbox.providers.boxd", None)
        del sys.modules["agentkernel.sandbox.providers.boxd"]
        monkeypatch.setattr(providers_pkg, "boxd", None, raising=False)
        delattr(providers_pkg, "boxd")
    module = importlib.import_module("agentkernel.sandbox.providers.boxd")
    monkeypatch.setattr(module, "AsyncBoxd", FakeAsyncBoxd)
    monkeypatch.setattr(module, "BoxdError", FakeBoxdError)
    monkeypatch.setattr(module, "ConflictError", FakeBoxdConflict)
    monkeypatch.setattr(module, "NotFoundError", FakeBoxdNotFound)
    monkeypatch.setattr(module, "_START_POLL_SECONDS", 0)
    monkeypatch.setattr(module, "_EGRESS_SETTLE_SECONDS", 0)
    monkeypatch.setenv("BOXD_API_KEY", "boxd-test-key")
    return module, machines, clients


def _boxd_provider(module, config=None, idle_timeout=None):
    from agentkernel.core.config import _SandboxBoxdConfig

    return module.BoxdSandboxProvider(config or _SandboxBoxdConfig(), idle_timeout=idle_timeout)


async def _boxd_sandbox(module, machines, config=None, policy=None):
    provider = _boxd_provider(module, config)
    principal, default_policy = _principal_policy()
    return provider, await provider.create(principal=principal, policy=policy or default_policy)


class TestBoxdContract(SandboxProviderContract):
    """The public provider contract, run against the fake SDK."""

    @pytest.fixture
    def provider(self, boxd_env):
        module, _machines, _clients = boxd_env
        return _boxd_provider(module)


@pytest.mark.asyncio
async def test_boxd_create_call_shape_and_idle_timeout_passthrough(boxd_env):
    from agentkernel.core.config import _SandboxBoxdConfig

    module, machines, clients = boxd_env
    config = _SandboxBoxdConfig(org="acme", region="fra", snapshot="py-tools", name_prefix="agents-", labels={"team": "ai"}, create_timeout=45)
    provider = _boxd_provider(module, config, idle_timeout=900)
    principal, policy = _principal_policy()
    sandbox = await provider.create(principal=principal, policy=policy)

    assert clients == [{"api_key": "boxd-test-key", "region": "fra"}]
    [(_, kwargs)] = machines.named("create")
    assert kwargs["name"].startswith("agents-") and len(kwargs["name"]) == len("agents-") + 12
    assert kwargs["org"] == "acme" and kwargs["region"] == "fra"
    assert kwargs["from_snapshot"] == "py-tools"
    assert kwargs["spec"] == {"isolated": True, "labels": {"team": "ai"}}  # egress "allow" and no size: neither is set
    assert kwargs["auto_suspend_timeout"] == 900  # the profile's idle_timeout -> native standby
    assert kwargs["auto_destroy_timeout"] == 1800  # twice idle_timeout: boxd deletes a machine nobody reattaches to
    assert machines.named("wait_until_ready") == [("wait_until_ready", sandbox.id, 45)]
    assert sandbox.id == "m-1"


@pytest.mark.asyncio
async def test_boxd_machines_are_always_isolated(boxd_env):
    # Agent code is untrusted: every machine is created isolated (no private network, no credentials in it).
    module, machines, _clients = boxd_env
    provider = _boxd_provider(module)
    principal, _policy = _principal_policy()
    for policy in (SandboxPolicy(), SandboxPolicy(network_egress="deny"), SandboxPolicy(cpu=4)):
        await provider.create(principal=principal, policy=policy)
    assert [kwargs["spec"]["isolated"] for _, kwargs in machines.named("create")] == [True, True, True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("policy", "entries"),
    [
        (SandboxPolicy(network_egress="deny"), ["none"]),
        (SandboxPolicy(network_egress="allowlist", network_allow=["pypi.org", "203.0.113.0/24"]), ["pypi.org", "203.0.113.0/24"]),
        (SandboxPolicy(network_egress="allowlist", network_allow=[]), ["none"]),  # an empty allowlist admits nothing
    ],
)
async def test_boxd_egress_policy_is_in_the_create_spec(boxd_env, policy, entries):
    # The allowlist is part of the create call, so it holds from the machine's first boot.
    module, machines, _clients = boxd_env
    await _boxd_sandbox(module, machines, policy=policy)
    [(_, kwargs)] = machines.named("create")
    assert kwargs["spec"]["egress"] == entries


@pytest.mark.asyncio
async def test_boxd_machine_without_its_egress_policy_is_deleted(boxd_env, monkeypatch):
    module, machines, _clients = boxd_env
    real_create = machines.create

    async def create_dropping_egress(name, **kwargs):
        machine = await real_create(name, **kwargs)
        machine.egress_allow = []
        return machine

    monkeypatch.setattr(machines, "create", create_dropping_egress)
    with pytest.raises(SandboxPolicyError, match="instead of the policy's"):
        await _boxd_sandbox(module, machines, policy=SandboxPolicy(network_egress="deny"))
    assert machines.named("delete") == [("delete", "m-1")] and machines.named("wait_until_ready") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy",
    [SandboxPolicy(network_egress="deny"), SandboxPolicy(network_egress="allowlist", network_allow=["files.pythonhosted.org"])],
)
async def test_boxd_snapshot_allowlist_combined_with_the_policy_is_refused(boxd_env, policy):
    # A snapshot's own egress allowlist is combined with the requested one, so the machine could
    # reach the snapshot's hosts: it is deleted before anything runs in it.
    from agentkernel.core.config import _SandboxBoxdConfig

    module, machines, _clients = boxd_env
    machines.snapshot_egress["py-tools"] = ["pypi.org"]
    with pytest.raises(SandboxPolicyError, match="snapshot 'py-tools'"):
        await _boxd_sandbox(module, machines, _SandboxBoxdConfig(snapshot="py-tools"), policy)
    assert machines.named("delete") == [("delete", "m-1")]
    assert machines.named("wait_until_ready") == [] and machines.named("exec") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy",
    [SandboxPolicy(), SandboxPolicy(network_egress="allowlist", network_allow=["PyPI.org"])],
)
async def test_boxd_snapshot_allowlist_matching_the_policy_is_used(boxd_env, policy):
    # The same allowlist (compared case-insensitively), or no egress policy at all, keeps the machine.
    from agentkernel.core.config import _SandboxBoxdConfig

    module, machines, _clients = boxd_env
    machines.snapshot_egress["py-tools"] = ["pypi.org"]
    _provider, sandbox = await _boxd_sandbox(module, machines, _SandboxBoxdConfig(snapshot="py-tools"), policy)
    assert sandbox.id == "m-1" and machines.named("delete") == []


@pytest.mark.asyncio
async def test_boxd_refused_egress_policy_is_a_policy_error(boxd_env):
    module, machines, _clients = boxd_env
    machines.create_error = FakeBoxdError("'10.0.0.0/8' overlaps the reserved range 10.0.0.0/8", code="invalid_argument")
    with pytest.raises(SandboxPolicyError, match="egress policy"):
        await _boxd_sandbox(module, machines, policy=SandboxPolicy(network_egress="allowlist", network_allow=["10.0.0.0/8"]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cpu", "memory_mb", "size"),
    [(1, None, "1x4"), (None, 8192, "2x8"), (2, 8192, "2x8"), (4, 16384, "4x16"), (8, 32768, "8x32")],
)
async def test_boxd_strict_resource_policy_accepts_a_machine_size(boxd_env, cpu, memory_mb, size):
    module, machines, _clients = boxd_env
    await _boxd_sandbox(module, machines, policy=SandboxPolicy(cpu=cpu, memory_mb=memory_mb))
    [(_, kwargs)] = machines.named("create")
    assert kwargs["spec"]["size"] == size


@pytest.mark.asyncio
@pytest.mark.parametrize(("cpu", "memory_mb"), [(1.5, None), (None, 10000), (2, 4096), (0.5, None), (None, 2048)])
async def test_boxd_strict_resource_policy_below_the_machine_size_creates_nothing(boxd_env, cpu, memory_mb):
    # Sizes are fixed, so a limit between sizes would run with more than the policy allows.
    module, machines, _clients = boxd_env
    with pytest.raises(SandboxPolicyError, match="strict"):
        await _boxd_sandbox(module, machines, policy=SandboxPolicy(cpu=cpu, memory_mb=memory_mb))
    assert machines.named("create") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cpu", "memory_mb", "size"),
    [(1.5, None, "2x8"), (None, 10000, "4x16"), (2, 4096, "2x8"), (0.5, 2048, "1x4")],
)
async def test_boxd_non_strict_resource_policy_rounds_up_with_a_warning(boxd_env, caplog, cpu, memory_mb, size):
    module, machines, _clients = boxd_env
    with caplog.at_level("WARNING", logger="ak.sandbox.provider"):
        await _boxd_sandbox(module, machines, policy=SandboxPolicy(cpu=cpu, memory_mb=memory_mb, strict=False))
    [(_, kwargs)] = machines.named("create")
    assert kwargs["spec"]["size"] == size
    assert "strict=false" in caplog.text


@pytest.mark.asyncio
async def test_boxd_resource_policy_beyond_the_largest_size_creates_nothing(boxd_env):
    module, machines, _clients = boxd_env
    with pytest.raises(SandboxPolicyError, match="largest machine size"):
        await _boxd_sandbox(module, machines, policy=SandboxPolicy(cpu=16, strict=False))
    assert machines.named("create") == []


@pytest.mark.asyncio
async def test_boxd_resource_policy_with_a_snapshot_is_rejected(boxd_env):
    # A machine restored from a snapshot keeps the snapshot's size, so the limit could not be honoured.
    from agentkernel.core.config import _SandboxBoxdConfig

    module, machines, _clients = boxd_env
    with pytest.raises(SandboxPolicyError, match="snapshot"):
        await _boxd_sandbox(module, machines, _SandboxBoxdConfig(snapshot="py-tools"), SandboxPolicy(memory_mb=4096))
    assert machines.named("create") == []


@pytest.mark.asyncio
async def test_boxd_failed_readiness_deletes_the_new_machine(boxd_env):
    module, machines, _clients = boxd_env
    machines.ready_error = TimeoutError("machine m-1 did not reach 'running' within 120s")
    with pytest.raises(SandboxProvisionError, match="did not become ready"):
        await _boxd_sandbox(module, machines)
    assert machines.named("delete") == [("delete", "m-1")]  # nobody holds it, so it must not stay behind


@pytest.mark.asyncio
async def test_boxd_cancelled_readiness_wait_deletes_the_new_machine(boxd_env):
    module, machines, _clients = boxd_env
    machines.ready_error = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await _boxd_sandbox(module, machines)
    assert machines.named("delete") == [("delete", "m-1")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "raised"),
    [(FakeBoxdConflict("name taken", code="already_exists"), SandboxProvisionError), (asyncio.CancelledError(), asyncio.CancelledError)],
)
async def test_boxd_create_that_fails_after_making_the_machine_deletes_it_by_name(boxd_env, error, raised):
    # A retried or cancelled create can leave a machine behind that the call never returned: find it by its unique name.
    # Cancellation is re-raised as itself, never turned into a provisioning error.
    module, machines, _clients = boxd_env
    machines.create_error, machines.create_error_after_making = error, True
    with pytest.raises(raised) as exc_info:
        await _boxd_sandbox(module, machines)
    assert type(exc_info.value) is raised
    [(_, kwargs)] = machines.named("create")
    assert ("get", kwargs["name"]) in machines.calls
    assert machines.named("delete") == [("delete", "m-1")]


@pytest.mark.asyncio
async def test_boxd_create_failure_without_a_machine_deletes_nothing(boxd_env):
    module, machines, _clients = boxd_env
    machines.create_error = FakeBoxdError("quota reached", code="resource_exhausted")
    with pytest.raises(SandboxProvisionError, match="quota reached"):
        await _boxd_sandbox(module, machines)
    assert machines.named("delete") == []


@pytest.mark.asyncio
async def test_boxd_missing_api_key_fails_loud(boxd_env, monkeypatch):
    from agentkernel.sandbox.errors import SandboxConfigError

    module, machines, clients = boxd_env
    monkeypatch.delenv("BOXD_API_KEY")
    with pytest.raises(SandboxConfigError, match="BOXD_API_KEY"):
        await _boxd_sandbox(module, machines)
    assert clients == [] and machines.calls == []  # never falls back to another credential


@pytest.mark.asyncio
async def test_boxd_execute_code_runs_the_runtime_argv_with_env_and_region(boxd_env):
    from agentkernel.core.config import _SandboxBoxdConfig

    module, machines, _clients = boxd_env
    config = _SandboxBoxdConfig(region="nyc", env={"MODE": "test"}, language_runtimes={"python": ["python3", "-c"], "node": ["node", "-e"]})
    provider, sandbox = await _boxd_sandbox(module, machines, config)
    assert provider.capabilities.languages == ["python", "node"]

    result = await sandbox.execute_code("print(1)", timeout=30)
    assert (result.stdout, result.exit_code) == ("boxd out\n", 0)
    await sandbox.execute_code("console.log(1)", "node")
    await sandbox.execute_command("ls -la")
    assert machines.named("exec")[-3:] == [
        ("exec", "m-1", ["python3", "-c", "print(1)"], {"MODE": "test"}, 30, "nyc"),
        ("exec", "m-1", ["node", "-e", "console.log(1)"], {"MODE": "test"}, None, "nyc"),
        ("exec", "m-1", "ls -la", {"MODE": "test"}, None, "nyc"),
    ]
    with pytest.raises(SandboxCapabilityError):
        await sandbox.execute_code("puts 1", "ruby")


@pytest.mark.parametrize("name", ["1ABC", "MY-VAR", "has space"])
def test_boxd_env_names_must_be_shell_names(name):
    from pydantic import ValidationError

    from agentkernel.core.config import _SandboxBoxdConfig

    with pytest.raises(ValidationError, match="shell variable"):
        _SandboxBoxdConfig(env={name: "x"})


@pytest.mark.asyncio
async def test_boxd_default_installer_installs_into_the_user_site(boxd_env):
    # Ubuntu's system Python refuses a plain `pip install` (PEP 668); the default installs per user.
    module, machines, _clients = boxd_env
    _provider, sandbox = await _boxd_sandbox(module, machines)
    await sandbox.install_packages(["requests==2.32.3"], timeout=120)
    assert machines.named("exec")[-1][2:5] == (["pip", "install", "--user", "--break-system-packages", "requests==2.32.3"], None, 120)
    with pytest.raises(SandboxCapabilityError):
        await sandbox.install_packages(["left-pad"], ecosystem="node")


@pytest.mark.asyncio
async def test_boxd_exec_on_a_stopped_machine_starts_it_and_runs_once_more(boxd_env):
    module, machines, _clients = boxd_env
    _provider, sandbox = await _boxd_sandbox(module, machines)
    machines.machines["m-1"].status = "stopped"
    machines.start_lag = 2  # the status still reads "stopped" for a moment after start returns

    result = await sandbox.execute_command("echo hi", timeout=60)
    assert result.exit_code == 0
    assert machines.named("start") == [("start", "m-1")]
    assert len(machines.named("exec")) == 2  # the refused exec, then the real one


@pytest.mark.asyncio
async def test_boxd_exec_does_not_run_after_the_start_used_up_its_timeout(boxd_env):
    # The start and the exec share the one timeout: once it is spent, the command must not run late.
    module, machines, _clients = boxd_env
    _provider, sandbox = await _boxd_sandbox(module, machines)
    machines.machines["m-1"].status = "stopped"
    machines.start_delay = 0.3
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_command("echo hi", timeout=0.2)
    assert len(machines.named("exec")) == 1  # only the refused exec


@pytest.mark.asyncio
async def test_boxd_exec_after_a_start_gets_only_the_time_left(boxd_env, monkeypatch):
    # A fake clock that only the start moves, so the expected budget is exact and host scheduling cannot change it.
    module, machines, _clients = boxd_env
    _provider, sandbox = await _boxd_sandbox(module, machines)
    clock = [1000.0]
    monkeypatch.setattr(module, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    machine = machines.machines["m-1"]
    machine.status = "stopped"

    async def start_taking_1_25s(machine_id, region=None):
        machines.calls.append(("start", machine_id))
        clock[0] += 1.25
        machine.status = "running"

    machines.start = start_taking_1_25s
    await sandbox.execute_command("echo hi", timeout=5)
    first, second = machines.named("exec")
    assert first[4] == 5 and second[4] == pytest.approx(3.75)


@pytest.mark.asyncio
async def test_boxd_slow_start_of_a_stopped_machine_ends_at_the_timeout(boxd_env):
    # The lookup and the start call count against the exec's timeout too, not only the readiness wait.
    module, machines, _clients = boxd_env
    _provider, sandbox = await _boxd_sandbox(module, machines)
    machines.machines["m-1"].status = "stopped"
    machines.start_delay = 2.0
    started = time.monotonic()
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_command("echo hi", timeout=0.2)
    assert time.monotonic() - started < 1.0
    assert len(machines.named("exec")) == 1  # only the refused exec


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["start", "lookup"])
async def test_boxd_machine_deleted_while_it_starts_is_gone(boxd_env, where):
    # The worker recreates a sandbox only on SandboxGoneError, so a machine deleted mid-start must raise it.
    module, machines, _clients = boxd_env
    provider, sandbox = await _boxd_sandbox(module, machines)
    principal, policy = _principal_policy()
    machine = machines.machines["m-1"]
    machine.status = "stopped"
    if where == "start":
        machines.start_error = FakeBoxdNotFound("VM not found", code="not_found")
    else:
        machines.start_lag = 2

        async def start_then_vanish(machine_id, region=None):
            machines.calls.append(("start", machine_id))
            machine.status = "destroyed"

        machines.start = start_then_vanish
    with pytest.raises(SandboxGoneError):
        await provider.attach(sandbox.id, principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_boxd_other_conflicts_are_not_retried(boxd_env):
    # Only the "stopped" refusal is known to run nothing; any other conflict could have run the command.
    module, machines, _clients = boxd_env
    _provider, sandbox = await _boxd_sandbox(module, machines)
    machines.machines["m-1"].status = "stopped"
    machines.exec_errors = [FakeBoxdConflict("aborted mid-stream", code="aborted")]
    with pytest.raises(SandboxError, match="aborted"):
        await sandbox.execute_command("echo hi")
    assert machines.named("start") == [] and len(machines.named("exec")) == 1


@pytest.mark.asyncio
async def test_boxd_native_timeout_raises_sandbox_timeout(boxd_env):
    module, machines, _clients = boxd_env
    _provider, sandbox = await _boxd_sandbox(module, machines)
    machines.error_delay = 0.05
    machines.exec_errors = [FakeBoxdError("exec timed out after 0.05s")]
    with pytest.raises(SandboxTimeoutError):
        await sandbox.execute_code("while True: pass", timeout=0.05)


@pytest.mark.asyncio
async def test_boxd_early_exec_failure_is_not_a_timeout(boxd_env):
    module, machines, _clients = boxd_env
    _provider, sandbox = await _boxd_sandbox(module, machines)
    machines.exec_errors = [FakeBoxdError("connection reset", code="unavailable")]
    with pytest.raises(SandboxError, match="connection reset") as exc_info:
        await sandbox.execute_command("echo hi", timeout=60)
    assert not isinstance(exc_info.value, SandboxTimeoutError)


@pytest.mark.asyncio
async def test_boxd_operations_on_a_deleted_machine_raise_gone(boxd_env):
    module, machines, _clients = boxd_env
    provider, sandbox = await _boxd_sandbox(module, machines)
    await provider.destroy(sandbox.id)
    with pytest.raises(SandboxGoneError):
        await sandbox.execute_command("echo hi")
    with pytest.raises(SandboxGoneError):
        await sandbox.upload_file("/home/boxd/a.txt", b"x")
    with pytest.raises(SandboxGoneError):  # the machine is gone, not the file
        await sandbox.download_file("/home/boxd/a.txt")


@pytest.mark.asyncio
async def test_boxd_file_roundtrip_and_missing_file(boxd_env):
    module, machines, _clients = boxd_env
    _provider, sandbox = await _boxd_sandbox(module, machines)
    await sandbox.upload_file("data/in.bin", b"\x00\x01binary")
    assert await sandbox.download_file("data/in.bin") == b"\x00\x01binary"
    assert machines.named("fs.write") == [("fs.write", "m-1", "data/in.bin", None)]
    with pytest.raises(FileNotFoundError):
        await sandbox.download_file("/home/boxd/missing.txt")


@pytest.mark.asyncio
async def test_boxd_attach_starts_a_stopped_machine_and_reports_gone(boxd_env):
    module, machines, _clients = boxd_env
    provider, sandbox = await _boxd_sandbox(module, machines)
    principal, policy = _principal_policy()

    again = await provider.attach(sandbox.id, principal=principal, policy=policy)
    assert again.id == sandbox.id and machines.named("start") == []

    machines.machines["m-1"].status = "stopped"
    machines.start_lag = 1
    await provider.attach(sandbox.id, principal=principal, policy=policy)
    assert machines.named("start") == [("start", "m-1")]

    with pytest.raises(SandboxGoneError):
        await provider.attach("m-404", principal=principal, policy=policy)


@pytest.mark.asyncio
async def test_boxd_attach_sets_the_policy_egress_on_a_machine_without_it(boxd_env):
    # A session's machine made under another policy keeps its workspace but gets this policy's allowlist first.
    module, machines, _clients = boxd_env
    provider, sandbox = await _boxd_sandbox(module, machines)  # created with unrestricted egress
    principal, _policy = _principal_policy()
    again = await provider.attach(sandbox.id, principal=principal, policy=SandboxPolicy(network_egress="deny"))
    assert again.id == sandbox.id
    assert machines.named("set_egress_allow") == [("set_egress_allow", "m-1", ["none"])]
    assert machines.machines["m-1"].egress_allow == ["none"]

    await provider.attach(sandbox.id, principal=principal, policy=SandboxPolicy(network_egress="deny"))
    await provider.attach(sandbox.id, principal=principal, policy=SandboxPolicy())  # "allow" never widens a machine
    assert len(machines.named("set_egress_allow")) == 1


@pytest.mark.asyncio
async def test_boxd_attach_waits_for_a_changed_egress_allowlist_before_returning(boxd_env, monkeypatch):
    # A changed allowlist takes effect within a second, so no code may run on the handle before that.
    module, machines, _clients = boxd_env
    provider, sandbox = await _boxd_sandbox(module, machines)  # created with unrestricted egress
    principal, _policy = _principal_policy()
    monkeypatch.setattr(module, "_EGRESS_SETTLE_SECONDS", 0.3)
    started = time.monotonic()
    await provider.attach(sandbox.id, principal=principal, policy=SandboxPolicy(network_egress="deny"))
    assert time.monotonic() - started >= 0.3
    started = time.monotonic()
    await provider.attach(sandbox.id, principal=principal, policy=SandboxPolicy(network_egress="deny"))  # already in force
    assert time.monotonic() - started < 0.2


@pytest.mark.asyncio
async def test_boxd_attach_fails_closed_when_the_egress_cannot_be_set(boxd_env):
    module, machines, _clients = boxd_env
    provider, sandbox = await _boxd_sandbox(module, machines)
    principal, _policy = _principal_policy()
    machines.egress_error = FakeBoxdError("permission denied", code="permission_denied")
    with pytest.raises(SandboxPolicyError, match="could not set the egress policy"):
        await provider.attach(sandbox.id, principal=principal, policy=SandboxPolicy(network_egress="deny"))


@pytest.mark.asyncio
async def test_boxd_strict_attach_to_a_larger_machine_is_refused(boxd_env, caplog):
    # A session's machine made under a bigger policy must not be handed out under a strict smaller one.
    module, machines, _clients = boxd_env
    provider, sandbox = await _boxd_sandbox(module, machines)  # the default size: 1 vCPU / 4 GiB
    principal, _policy = _principal_policy()
    with pytest.raises(SandboxPolicyError, match="1 vCPU / 4 GiB"):
        await provider.attach(sandbox.id, principal=principal, policy=SandboxPolicy(cpu=1, memory_mb=2048, strict=True))
    with caplog.at_level(logging.WARNING, logger="ak.sandbox.provider"):
        again = await provider.attach(sandbox.id, principal=principal, policy=SandboxPolicy(cpu=1, memory_mb=2048, strict=False))
    assert again.id == sandbox.id and "strict=false" in caplog.text
    fits = await provider.attach(sandbox.id, principal=principal, policy=SandboxPolicy(cpu=1, memory_mb=4096, strict=True))
    assert fits.id == sandbox.id


@pytest.mark.asyncio
async def test_boxd_attach_deletes_a_failed_machine(boxd_env):
    # The worker replaces a gone sandbox with a new one, so a failed machine would otherwise stay behind.
    module, machines, _clients = boxd_env
    provider, sandbox = await _boxd_sandbox(module, machines)
    principal, policy = _principal_policy()
    machines.machines["m-1"].status = "failed"
    with pytest.raises(SandboxGoneError):
        await provider.attach(sandbox.id, principal=principal, policy=policy)
    assert machines.named("delete") == [("delete", "m-1")]


@pytest.mark.asyncio
async def test_boxd_close_keeps_the_machine_destroy_deletes(boxd_env):
    module, machines, _clients = boxd_env
    provider, sandbox = await _boxd_sandbox(module, machines)
    await sandbox.close()
    assert machines.named("delete") == [] and machines.machines["m-1"].status == "running"
    await provider.destroy(sandbox.id)
    await provider.destroy(sandbox.id)  # already gone: no-op
    assert machines.machines["m-1"].status == "destroyed"


def test_boxd_keeps_one_client_per_live_event_loop_and_closes_it_on_that_loop(boxd_env):
    # The SDK's channel belongs to its loop. A broker that runs a loop per request must not keep a
    # client (and through it the closed loop) per request, and each client is closed on its own loop.
    module, machines, clients = boxd_env
    provider = _boxd_provider(module)

    async def use():
        first = await provider._client()
        assert await provider._client() is first  # cached within a loop
        return first, asyncio.get_running_loop(), len(provider._clients)

    runs = [asyncio.run(use()) for _ in range(5)]
    assert len(clients) == 5  # one client per loop
    assert [size for _, _, size in runs] == [1, 1, 1, 1, 1]
    assert all(client.closed_on is loop for client, loop, _ in runs)  # closed while its loop still ran
    assert provider._clients == {} and provider._client_closers == {}


def test_boxd_client_cache_is_safe_across_threads(boxd_env):
    # The queue and pipeline flavors run asyncio.run() per message on several threads at once.
    module, machines, _clients = boxd_env
    provider = _boxd_provider(module)
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    async def use():
        for _ in range(20):
            client = await provider._client()
            assert client.loop is asyncio.get_running_loop()
            await asyncio.sleep(0)

    def worker():
        barrier.wait()
        for _ in range(10):
            try:
                asyncio.run(use())
            except BaseException as exc:  # noqa: BLE001 - collected and asserted below
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(machines.clients) == 80 and all(client.closed_on is client.loop for client in machines.clients)
    assert provider._clients == {}


def test_boxd_client_of_a_loop_closed_without_shutdown_is_dropped(boxd_env):
    module, machines, _clients = boxd_env
    provider = _boxd_provider(module)
    loop = asyncio.new_event_loop()
    loop.run_until_complete(provider._client())
    loop.close()  # no shutdown_asyncgens: the client cannot be closed any more
    asyncio.run(provider._client())
    assert loop not in provider._clients and loop not in provider._client_closers


@pytest.mark.parametrize("name", ["boxd-key", "boxd_api_key", "1BOXD", ""])
def test_boxd_api_key_env_must_be_a_secret_name(name):
    from pydantic import ValidationError

    from agentkernel.core.config import _SandboxBoxdConfig

    with pytest.raises(ValidationError):
        _SandboxBoxdConfig(api_key_env=name)
    assert _SandboxBoxdConfig(api_key_env="MY_BOXD_KEY").api_key_env == "MY_BOXD_KEY"


@pytest.mark.parametrize("prefix", ["", "Upper-", "-lead", "has space", "x" * 41])
def test_boxd_name_prefix_is_validated(prefix):
    from pydantic import ValidationError

    from agentkernel.core.config import _SandboxBoxdConfig

    with pytest.raises(ValidationError):
        _SandboxBoxdConfig(name_prefix=prefix)
