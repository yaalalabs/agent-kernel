import os
import signal
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import APIRouter

from agentkernel.api.handler import RESTRequestHandler
from agentkernel.core.config import AKConfig, _ExecutionConfig, _ResponseStoreConfig
from agentkernel.core.model import ExecutionMode
from agentkernel.core.util.factory import AKConfigError
from agentkernel.pipeline.io_handler import IOHandler
from agentkernel.pipeline.request_handler import RequestHandler
from agentkernel.pipeline.thread_runner import ThreadRunner


@pytest.fixture(autouse=True)
def _restore_signals_and_shutdown_state():
    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    yield
    for sig, handler in previous.items():
        signal.signal(sig, handler)
    ThreadRunner.shutdown_event.clear()
    ThreadRunner.shutdown_exit_code = 1
    AKConfig._reset()


def _cfg(mode=None, response_store_type=None, push_auth_token=None, message_type=None, a2a=False, mcp=False, expose_agents=False, identity=None):
    class _WebSocketAPI:
        pass

    _WebSocketAPI.push_auth_token = push_auth_token

    class _Cfg:
        websocket_api = _WebSocketAPI
        execution = _ExecutionConfig(
            mode=mode,
            message_type=message_type,
            response_store=_ResponseStoreConfig(type=response_store_type) if response_store_type is not None else None,
        )

        class api:
            host = "127.0.0.1"
            port = 8000
            max_file_size = 10 * 1024 * 1024

    _Cfg.a2a = SimpleNamespace(enabled=a2a)
    _Cfg.mcp = SimpleNamespace(enabled=mcp, expose_agents=expose_agents)
    _Cfg.identity = identity
    return _Cfg


def _identity_config_file(monkeypatch) -> None:
    """Point the real AKConfig at a static identity block and seed its one credential in the environment."""
    import tempfile
    from pathlib import Path

    from agentkernel.identity import IdentityProviderFactory
    from agentkernel.secret import SecretManager

    cfg_path = Path(tempfile.mkdtemp()) / "config.yaml"
    cfg_path.write_text("identity:\n  provider:\n    type: static\n    static:\n      principals:\n        ALICE_TOKEN:\n          subject: alice\n")
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))
    monkeypatch.setenv("ALICE_TOKEN", "alice-secret")
    IdentityProviderFactory.reset()
    SecretManager.reset()


def _store(chunk_capable: bool) -> MagicMock:
    store = MagicMock()
    store.supports_chunk_streaming.return_value = chunk_capable
    return store


class TestTopologyValidation:
    def test_async_on_in_memory_without_an_identity_block_rejected(self):
        with pytest.raises(AKConfigError, match="identity block"):
            IOHandler._validate_topology("in_memory", _cfg(ExecutionMode.ASYNC))

    def test_async_delta_on_in_memory_without_an_identity_block_rejected(self):
        with pytest.raises(AKConfigError, match="identity block"):
            IOHandler._validate_topology("in_memory", _cfg(ExecutionMode.ASYNC, message_type="delta"))

    def test_async_on_in_memory_with_an_identity_block_passes(self):
        IOHandler._validate_topology("in_memory", _cfg(ExecutionMode.ASYNC, identity=True))

    def test_websocket_modes_over_broker_need_no_identity_block_here(self):
        # Broker topologies authenticate at the standalone gateway, not in this process.
        IOHandler._validate_topology("kafka", _cfg(ExecutionMode.ASYNC, response_store_type="redis", push_auth_token="s3cret"))
        IOHandler._validate_topology("nats", _cfg(ExecutionMode.ASYNC, response_store_type="redis", push_auth_token="s3cret", message_type="delta"))

    def test_websocket_modes_over_broker_without_push_token_rejected(self):
        with pytest.raises(AKConfigError, match="push_auth_token"):
            IOHandler._validate_topology("kafka", _cfg(ExecutionMode.ASYNC, response_store_type="redis"))

    def test_broker_without_shared_response_store_rejected(self):
        with pytest.raises(AKConfigError, match="shared response store"):
            IOHandler._validate_topology("sqs", _cfg(ExecutionMode.REST_SYNC))

    def test_broker_default_mode_without_shared_response_store_rejected(self):
        # An unset mode runs as REST_SYNC through the pipeline, so it needs the shared store too.
        with pytest.raises(AKConfigError, match="shared response store"):
            IOHandler._validate_topology("sqs", _cfg())

    def test_broker_with_shared_response_store_passes(self):
        IOHandler._validate_topology("sqs", _cfg(ExecutionMode.REST_SYNC, response_store_type="redis"))

    def test_websocket_modes_over_broker_need_no_response_store(self):
        # WebSocket modes push replies to the gateway pods; the response store is never touched.
        IOHandler._validate_topology("kafka", _cfg(ExecutionMode.ASYNC, push_auth_token="s3cret"))
        IOHandler._validate_topology(
            "nats", _cfg(ExecutionMode.ASYNC, response_store_type="in_memory", push_auth_token="s3cret", message_type="delta")
        )

    def test_in_memory_topology_passes(self):
        IOHandler._validate_topology("in_memory", _cfg(ExecutionMode.REST_SYNC, message_type="delta"))

    def test_sse_over_broker_with_a_store_that_cannot_stream_chunks_rejected(self, monkeypatch):
        monkeypatch.setattr("agentkernel.pipeline.io_handler.ResponseStoreFactory.create", lambda: _store(chunk_capable=False))
        with pytest.raises(AKConfigError, match="rest_sync with message_type delta"):
            IOHandler._validate_topology("nats", _cfg(ExecutionMode.REST_SYNC, response_store_type="redis", message_type="delta"))

    def test_sse_over_broker_with_a_chunk_streaming_store_passes(self, monkeypatch):
        monkeypatch.setattr("agentkernel.pipeline.io_handler.ResponseStoreFactory.create", lambda: _store(chunk_capable=True))
        IOHandler._validate_topology("nats", _cfg(ExecutionMode.REST_SYNC, response_store_type="redis", message_type="delta"))

    def test_sse_over_broker_with_an_in_memory_store_keeps_the_shared_store_error(self):
        with pytest.raises(AKConfigError, match="shared response store"):
            IOHandler._validate_topology("nats", _cfg(ExecutionMode.REST_SYNC, response_store_type="in_memory", message_type="delta"))


class TestProtocolResponseStore:
    """A2A and MCP callers wait in the response store whatever the mode is (#780), so on a broker the
    store must be shared in every mode, not only the REST ones."""

    # The push token satisfies the WebSocket modes' own check, so only the store check can fire.
    MODES = [
        pytest.param(ExecutionMode.REST_SYNC, None, id="rest_sync"),
        pytest.param(ExecutionMode.ASYNC, None, id="async"),
        pytest.param(ExecutionMode.ASYNC, "delta", id="async-delta"),
        pytest.param(ExecutionMode.REALTIME, None, id="realtime"),
    ]
    NON_REST_MODES = MODES[1:]

    @pytest.mark.parametrize("mode, message_type", MODES)
    @pytest.mark.parametrize("store", [None, "in_memory"])
    def test_a2a_on_a_broker_without_a_shared_store_is_refused_in_every_mode(self, mode, message_type, store):
        with pytest.raises(AKConfigError, match="shared response store"):
            IOHandler._validate_topology(
                "kafka", _cfg(mode, response_store_type=store, push_auth_token="s3cret", message_type=message_type, a2a=True)
            )

    @pytest.mark.parametrize("mode, message_type", NON_REST_MODES)
    def test_the_message_names_the_surfaces(self, mode, message_type):
        with pytest.raises(AKConfigError, match="A2A and MCP over a broker transport"):
            IOHandler._validate_topology(
                "nats", _cfg(mode, push_auth_token="s3cret", message_type=message_type, a2a=True, mcp=True, expose_agents=True)
            )

    @pytest.mark.parametrize("mode, message_type", MODES)
    def test_a_shared_store_passes_in_every_mode(self, mode, message_type):
        IOHandler._validate_topology("sqs", _cfg(mode, response_store_type="redis", push_auth_token="s3cret", message_type=message_type, a2a=True))

    @pytest.mark.parametrize("store", ["redis", "valkey", "dynamodb", "byo_pkg.MyStore"])
    def test_any_non_in_memory_store_counts_as_shared(self, store):
        IOHandler._validate_topology("sqs", _cfg(ExecutionMode.ASYNC, response_store_type=store, push_auth_token="s3cret", a2a=True))

    def test_the_in_memory_transport_needs_no_shared_store(self):
        IOHandler._validate_topology("in_memory", _cfg(ExecutionMode.REST_SYNC, message_type="delta", a2a=True, mcp=True, expose_agents=True))

    def test_mcp_without_agent_tools_needs_no_shared_store(self):
        IOHandler._validate_topology("kafka", _cfg(ExecutionMode.ASYNC, push_auth_token="s3cret", mcp=True))

    def test_agent_mcp_alone_is_enough_to_need_one(self):
        with pytest.raises(AKConfigError, match="MCP over a broker transport"):
            IOHandler._validate_topology("kafka", _cfg(ExecutionMode.ASYNC, push_auth_token="s3cret", mcp=True, expose_agents=True))


class TestCheckDeployment:
    """The public entry the Lambda protocol host shares with ``run``: topology fail-fasts, then the no-agents warning."""

    def test_it_runs_the_topology_checks_and_the_warning_with_the_callers_arguments(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            IOHandler,
            "_validate_topology",
            classmethod(lambda cls, transport, config, pod_push=True: calls.append(("topology", transport, pod_push))),
        )
        monkeypatch.setattr(IOHandler, "_warn_if_no_agents", classmethod(lambda cls, config: calls.append(("warn",))))

        IOHandler.check_deployment("sqs", _cfg(), pod_push=False)

        assert calls == [("topology", "sqs", False), ("warn",)]

    def test_an_unusable_topology_is_refused(self):
        with pytest.raises(AKConfigError, match="need a shared response store"):
            IOHandler.check_deployment("sqs", _cfg(ExecutionMode.REST_SYNC))


class TestNoAgentsWarning:
    """Cards and tools are built from the registry's descriptors: an IO process whose registry knows no
    agent serves empty catalogs, so it says so (decision 4: a warning, not an error)."""

    @pytest.fixture
    def registry(self, monkeypatch):
        """Sets what the current runtime's registry knows, and separately the agents this process hosts."""
        from agentkernel.core.model import AgentDescriptor
        from agentkernel.core.runtime import Runtime

        def _set(known: list[str], hosted: dict | None = None):
            descriptors = [AgentDescriptor(id=id, name=id) for id in known]
            monkeypatch.setattr(Runtime.current().registry, "descriptors", lambda: descriptors)
            monkeypatch.setattr(Runtime.current().registry, "agents", lambda: hosted or {})

        return _set

    def test_a_registry_that_knows_no_agent_warns_with_both_fixes(self, registry, caplog):
        registry([])

        with caplog.at_level("WARNING"):
            IOHandler._warn_if_no_agents(_cfg(a2a=True, mcp=True, expose_agents=True))

        assert "A2A and MCP enabled but the agent registry knows no agents" in caplog.text
        assert "Import the same agent modules here as in the agent runner" in caplog.text
        assert "registry.type" in caplog.text  # or share the registry the agent runner registers into

    def test_agents_known_through_a_shared_registry_are_enough_without_hosting_any(self, registry, caplog):
        registry(["triage"], hosted={})

        with caplog.at_level("WARNING"):
            IOHandler._warn_if_no_agents(_cfg(a2a=True, mcp=True, expose_agents=True))

        assert [record.getMessage() for record in caplog.records] == []

    @pytest.mark.parametrize(
        "known, config",
        [
            (["triage"], _cfg(a2a=True)),
            ([], _cfg(mcp=True)),
            ([], _cfg()),
        ],
        ids=["agents-known", "mcp-without-agent-tools", "nothing-enabled"],
    )
    def test_nothing_is_logged_otherwise(self, registry, caplog, known, config):
        registry(known)

        with caplog.at_level("WARNING"):
            IOHandler._warn_if_no_agents(config)

        assert [record.getMessage() for record in caplog.records] == []

    def test_a_registry_that_cannot_be_read_does_not_stop_the_check(self, monkeypatch, caplog):
        """This is a diagnostic. With the store down, mounting the surface raises the store's own error next; the
        check must not be the thing that ends the process, with a traceback that reads as if a warning failed."""
        from agentkernel.core.runtime import Runtime

        def _unreachable():
            raise ConnectionError("the registry store is unreachable")

        monkeypatch.setattr(Runtime.current().registry, "is_empty", _unreachable)

        with caplog.at_level("WARNING"):
            IOHandler._warn_if_no_agents(_cfg(a2a=True, mcp=True, expose_agents=True))

        [message] = [record.getMessage() for record in caplog.records]
        assert "could not read the agent registry" in message and "the registry store is unreachable" in message

    def test_the_check_asks_whether_any_agent_is_known_without_listing_them(self, monkeypatch, caplog):
        from agentkernel.core.runtime import Runtime

        def _listed():
            raise AssertionError("every descriptor was read to learn whether one exists")

        monkeypatch.setattr(Runtime.current().registry, "descriptors", _listed)
        monkeypatch.setattr(Runtime.current().registry, "is_empty", lambda: False)

        with caplog.at_level("WARNING"):
            IOHandler._warn_if_no_agents(_cfg(a2a=True, mcp=True, expose_agents=True))

        assert [record.getMessage() for record in caplog.records] == []

    def test_run_warns_and_carries_on(self, monkeypatch, registry, caplog):
        registry([])
        started = {}
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_A2A__ENABLED", "true")
        AKConfig._reset()
        monkeypatch.setattr("agentkernel.api.http.RESTAPI.build_app", classmethod(lambda cls, handlers=None: MagicMock()))
        monkeypatch.setattr("agentkernel.pipeline.io_handler.uvicorn.Server", MagicMock())
        monkeypatch.setattr(IOHandler, "_install_signal_handlers", classmethod(lambda cls, server: None))
        monkeypatch.setattr(ThreadRunner, "run", staticmethod(lambda tasks, max_workers=None, exit_on_shutdown=True: started.update(tasks=tasks)))

        with caplog.at_level("WARNING"):
            IOHandler.run()

        assert "the agent registry knows no agents" in caplog.text
        assert "agent-runner" in [task.thread_name for task in started["tasks"]]


class TestRequestHandlerValidation:
    """request_handler replaces the pipeline's queue producer, so it has to be one."""

    def test_a_direct_execution_handler_is_refused(self):
        """Mounting one here would answer every chat request in-process while the runner idles."""

        class DirectHandler(RESTRequestHandler):
            def get_router(self):  # pragma: no cover: never reached, the mount is refused first
                return APIRouter()

        with pytest.raises(AKConfigError, match="DirectHandler is not a pipeline RequestHandler"):
            IOHandler._validate_request_handler(DirectHandler())

    def test_a_request_handler_and_none_are_accepted(self):
        """None keeps the pipeline's own producer; a RequestHandler subclass substitutes for it."""
        IOHandler._validate_request_handler(None)
        IOHandler._validate_request_handler(MagicMock(spec=RequestHandler))


class TestSignalHandlers:
    def test_handlers_installed_and_trigger_graceful_shutdown(self):
        server = MagicMock()
        server.should_exit = False
        IOHandler._install_signal_handlers(server)

        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        assert signal.getsignal(signal.SIGINT) is handler

        handler(signal.SIGTERM, None)
        assert ThreadRunner.shutdown_event.is_set()
        assert ThreadRunner.shutdown_exit_code == 0
        assert server.should_exit is True

    def test_installation_is_skipped_off_the_main_thread(self):
        before = signal.getsignal(signal.SIGTERM)
        thread = threading.Thread(target=lambda: IOHandler._install_signal_handlers(MagicMock()))
        thread.start()
        thread.join()
        assert signal.getsignal(signal.SIGTERM) is before


class TestGracefulDrainExitCode:
    def test_drain_exit_uses_shutdown_exit_code(self, monkeypatch):
        exit_codes = []
        exit_called = threading.Event()

        def fake_exit(code):
            exit_codes.append(code)
            exit_called.set()

        monkeypatch.setattr("agentkernel.pipeline.thread_runner.os._exit", fake_exit)

        # A signal-initiated stop: exit code set to 0 and the event set before the drain ends.
        ThreadRunner.shutdown_exit_code = 0
        ThreadRunner.shutdown_event.set()
        ThreadRunner.run(tasks=[ThreadRunner.Task(execution_function=lambda: None, thread_name="noop")])

        assert exit_called.wait(timeout=5)
        assert exit_codes == [0]


_SIGTERM_SCRIPT = "from agentkernel.pipeline.io_handler import IOHandler; IOHandler.run()"


class TestSigtermEndToEnd:
    def test_sigterm_stops_the_single_process_pipeline_with_exit_zero(self):
        """The container regression test: SIGTERM must terminate the whole pipeline process
        promptly and cleanly (exit code 0), the way uvicorn-on-main-thread used to."""
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        env = {
            **os.environ,
            "AK_CONFIG_PATH_OVERRIDE": "/nonexistent/config.yaml",
            "AK_API__PORT": str(port),
        }
        proc = subprocess.Popen([sys.executable, "-c", _SIGTERM_SCRIPT], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail(f"pipeline process died during startup:\n{proc.stdout.read()}")
                try:
                    if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.25)
            else:
                pytest.fail("pipeline REST API never became healthy")

            proc.send_signal(signal.SIGTERM)
            return_code = proc.wait(timeout=15)
            assert return_code == 0, f"expected clean exit 0 on SIGTERM, got {return_code}:\n{proc.stdout.read()}"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


class TestPollerCoHosting:
    """Where an integration poller runs, per transport (spec #524 §7)."""

    @staticmethod
    def _capture_tasks(monkeypatch, transport_type):
        """Run IOHandler.run far enough to see the task list, without serving anything."""
        captured = {}

        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        if transport_type != "in_memory":
            # A real broker topology: its own queues block and a shared response store.
            monkeypatch.setenv("AK_EXECUTION__QUEUES__TYPE", transport_type)
            monkeypatch.setenv("AK_EXECUTION__QUEUES__INPUT__URL", "https://sqs.local/input")
            monkeypatch.setenv("AK_EXECUTION__QUEUES__OUTPUT__URL", "https://sqs.local/output")
            monkeypatch.setenv("AK_EXECUTION__RESPONSE_STORE__TYPE", "redis")
        AKConfig._reset()

        monkeypatch.setattr("agentkernel.api.http.RESTAPI.build_app", classmethod(lambda cls, handlers=None: MagicMock()))
        monkeypatch.setattr("agentkernel.pipeline.io_handler.uvicorn.Server", MagicMock())
        monkeypatch.setattr(IOHandler, "_install_signal_handlers", classmethod(lambda cls, server: None))
        monkeypatch.setattr(ThreadRunner, "run", staticmethod(lambda tasks, max_workers=None, exit_on_shutdown=True: captured.update(tasks=tasks)))
        return captured

    def _poller(self):
        poller = MagicMock()
        poller.adapter.name = "gmail"
        return poller

    def test_a_poller_is_co_hosted_on_the_in_memory_transport(self, monkeypatch):
        captured = self._capture_tasks(monkeypatch, "in_memory")
        poller = self._poller()

        IOHandler.run(pollers=[poller])

        names = [task.thread_name for task in captured["tasks"]]
        assert "poller-gmail" in names
        [task] = [task for task in captured["tasks"] if task.thread_name == "poller-gmail"]
        task.execution_function()
        # exit_on_shutdown=False: the outer runner owns the process exit, as for every peer loop.
        poller.start.assert_called_once_with(exit_on_shutdown=False)

    def test_pollers_are_not_started_on_a_broker_transport(self, monkeypatch, caplog):
        captured = self._capture_tasks(monkeypatch, "sqs")

        with caplog.at_level("WARNING"):
            IOHandler.run(pollers=[self._poller()])

        assert not [task for task in captured["tasks"] if task.thread_name.startswith("poller-")]
        # Poller lifetime must not track this request-bound tier's replica count.
        assert "PollerRunner.run" in caplog.text


class TestRealtimeWebSocket:
    def test_realtime_does_not_co_host_the_websocket_handlers(self, monkeypatch, caplog):
        """Realtime replies go to the stateful edge, never the WS push path, so the WebSocket
        handlers are not mounted and no identity block is demanded."""
        from agentkernel.pipeline.ws.endpoint import PushEndpointHandler
        from agentkernel.pipeline.ws.handler import PipelineWebSocketHandler

        captured = {}
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_EXECUTION__MODE", "realtime")
        AKConfig._reset()
        monkeypatch.setattr("agentkernel.api.http.RESTAPI.build_app", classmethod(lambda cls, handlers=None: captured.update(handlers=handlers)))
        monkeypatch.setattr("agentkernel.pipeline.io_handler.uvicorn.Server", MagicMock())
        monkeypatch.setattr(IOHandler, "_install_signal_handlers", classmethod(lambda cls, server: None))
        monkeypatch.setattr(ThreadRunner, "run", staticmethod(lambda tasks, max_workers=None, exit_on_shutdown=True: None))

        with caplog.at_level("WARNING"):
            IOHandler.run()

        assert not [h for h in captured["handlers"] if isinstance(h, (PipelineWebSocketHandler, PushEndpointHandler))]


class TestMessageTypeTopology:
    """Runner selection and WebSocket co-hosting under the mode / message_type pair (#641)."""

    @staticmethod
    def _run(monkeypatch, mode, message_type=None, identity=False):
        captured = {}
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        if identity:
            _identity_config_file(monkeypatch)
        monkeypatch.setenv("AK_EXECUTION__MODE", mode)
        if message_type:
            monkeypatch.setenv("AK_EXECUTION__MESSAGE_TYPE", message_type)
        AKConfig._reset()
        runners = {name: MagicMock(name=name) for name in ("AgentRunner", "StreamAgentRunner", "RealtimeAgentRunner")}
        for name, runner in runners.items():
            monkeypatch.setattr(f"agentkernel.pipeline.io_handler.{name}", runner)
        monkeypatch.setattr("agentkernel.api.http.RESTAPI.build_app", classmethod(lambda cls, handlers=None: captured.update(handlers=handlers)))
        monkeypatch.setattr("agentkernel.pipeline.io_handler.uvicorn.Server", MagicMock())
        monkeypatch.setattr(IOHandler, "_install_signal_handlers", classmethod(lambda cls, server: None))
        monkeypatch.setattr(ThreadRunner, "run", staticmethod(lambda tasks, max_workers=None, exit_on_shutdown=True: None))
        try:
            IOHandler.run()
        finally:
            from agentkernel.identity import IdentityProviderFactory

            IdentityProviderFactory.reset()
        selected = [name for name, runner in runners.items() if runner.called]
        return captured["handlers"], selected

    def test_rest_sync_delta_streams_without_co_hosting_the_websocket(self, monkeypatch):
        from agentkernel.pipeline.ws.endpoint import PushEndpointHandler
        from agentkernel.pipeline.ws.handler import PipelineWebSocketHandler

        handlers, selected = self._run(monkeypatch, "rest_sync", "delta")

        assert selected == ["StreamAgentRunner"]
        assert not [h for h in handlers if isinstance(h, (PipelineWebSocketHandler, PushEndpointHandler))]

    def test_async_delta_selects_the_stream_runner(self, monkeypatch):
        _, selected = self._run(monkeypatch, "async", "delta", identity=True)
        assert selected == ["StreamAgentRunner"]

    def test_async_complete_selects_the_plain_runner_and_co_hosts_the_websocket(self, monkeypatch):
        from agentkernel.pipeline.ws.endpoint import PushEndpointHandler
        from agentkernel.pipeline.ws.handler import PipelineWebSocketHandler

        handlers, selected = self._run(monkeypatch, "async", identity=True)
        assert selected == ["AgentRunner"]
        assert [type(h) for h in handlers if isinstance(h, (PipelineWebSocketHandler, PushEndpointHandler))] == [
            PipelineWebSocketHandler,
            PushEndpointHandler,
        ]

    def test_async_without_an_identity_block_is_refused(self, monkeypatch):
        with pytest.raises(AKConfigError, match="identity block"):
            self._run(monkeypatch, "async")

    def test_realtime_selects_the_realtime_runner_not_the_stream_runner(self, monkeypatch):
        _, selected = self._run(monkeypatch, "realtime")
        assert selected == ["RealtimeAgentRunner"]


class TestNestedDrainCoordination:
    def test_thread_runner_returns_instead_of_exiting_when_exit_on_shutdown_false(self, monkeypatch):
        exit_called = threading.Event()
        monkeypatch.setattr("agentkernel.pipeline.thread_runner.os._exit", lambda code: exit_called.set())

        ThreadRunner.shutdown_event.set()
        results = ThreadRunner.run(
            tasks=[ThreadRunner.Task(execution_function=lambda: "done", thread_name="noop")],
            exit_on_shutdown=False,
        )

        assert not exit_called.is_set(), "a nested runner must return, not end the process"
        assert list(results.values()) == ["done"]


class TestExternalWebSocketHandler:
    """A caller-supplied ws_handler replaces pod push (#870: ECS delivers through API Gateway)."""

    @staticmethod
    def _capture_tasks(monkeypatch):
        """Async mode on SQS with neither pod-push prerequisite: no push token, no shared connection store."""
        captured = {}
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_EXECUTION__MODE", "async")
        monkeypatch.setenv("AK_EXECUTION__QUEUES__TYPE", "sqs")
        monkeypatch.setenv("AK_EXECUTION__QUEUES__INPUT__URL", "https://sqs.local/input")
        monkeypatch.setenv("AK_EXECUTION__QUEUES__OUTPUT__URL", "https://sqs.local/output")
        AKConfig._reset()

        monkeypatch.setattr("agentkernel.api.http.RESTAPI.build_app", classmethod(lambda cls, handlers=None: MagicMock()))
        monkeypatch.setattr("agentkernel.pipeline.io_handler.uvicorn.Server", MagicMock())
        monkeypatch.setattr(IOHandler, "_install_signal_handlers", classmethod(lambda cls, server: None))
        monkeypatch.setattr(ThreadRunner, "run", staticmethod(lambda tasks, max_workers=None, exit_on_shutdown=True: captured.update(tasks=tasks)))
        return captured

    def test_the_response_handler_delivers_through_the_given_handler(self, monkeypatch):
        captured = self._capture_tasks(monkeypatch)
        response_handler_class = MagicMock()
        monkeypatch.setattr("agentkernel.pipeline.io_handler.ResponseHandler", response_handler_class)
        ws_handler = MagicMock()

        IOHandler.run(ws_handler=ws_handler)

        [task] = [task for task in captured["tasks"] if task.thread_name == "response-handler"]
        task.execution_function()
        response_handler_class.assert_called_once_with(ws_handler=ws_handler)

    def test_without_it_the_pod_push_prerequisites_still_apply(self, monkeypatch):
        self._capture_tasks(monkeypatch)
        with pytest.raises(AKConfigError, match="push_auth_token"):
            IOHandler.run()

    def test_topology_check_skips_the_push_token_only_when_told(self):
        config = _cfg(mode=ExecutionMode.ASYNC)
        IOHandler._validate_topology("sqs", config, pod_push=False)
        with pytest.raises(AKConfigError, match="push_auth_token"):
            IOHandler._validate_topology("sqs", config)


class TestCheckDeployment:
    def test_runs_the_topology_checks_then_the_no_agents_warning(self, monkeypatch):
        calls = []
        monkeypatch.setattr(IOHandler, "_validate_topology", classmethod(lambda cls, t, c, pod_push=True: calls.append(("topology", t, pod_push))))
        monkeypatch.setattr(IOHandler, "_warn_if_no_agents", classmethod(lambda cls, c: calls.append(("agents",))))

        IOHandler.check_deployment("sqs", object(), pod_push=False)

        assert calls == [("topology", "sqs", False), ("agents",)]
