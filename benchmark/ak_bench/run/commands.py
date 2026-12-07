import asyncio
import re
import secrets
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ak_bench.config import BenchConfig, TestType
from ak_bench.errors import BenchConfigError, RunStopped, ScriptFailed, StepRefused
from ak_bench.hosts.host import Deployment, Host
from ak_bench.hosts.registry import HostRegistry
from ak_bench.load.driver.factory import DriverFactory
from ak_bench.results.common.keyed_csv import KeyedCsv
from ak_bench.results.common.layout import ResultsLayout
from ak_bench.results.csv.per_request import ClientRequests, PerRequestWriter
from ak_bench.results.csv.per_window import PerWindowWriter
from ak_bench.results.graphs.cost_graph import CostReport
from ak_bench.results.graphs.fetcher_graphs import FetcherGraphs
from ak_bench.results.graphs.step_graphs import StepPlots
from ak_bench.results.metadata import RunMetadataWriter, StepMetadataWriter
from ak_bench.run.deployment_folder import DeploymentFolder, ScriptEnv
from ak_bench.run.fetcher_invoker import FetcherInvoker
from ak_bench.run.run_log import RunLog
from ak_bench.run.state import DeploymentLock, DeploymentState
from ak_bench.run.step_runner import StepRunner


class Command:
    """Shared by every command: the loaded config, the results root and the deployment-folder root."""

    def __init__(self, config: BenchConfig, results_root: Path, deploy_root: Path):
        self.config = config
        self.results_root = Path(results_root)
        self.deploy_root = Path(deploy_root)

    def _run_log(self, run_id: str, command: str) -> RunLog:
        return RunLog(ResultsLayout(self.results_root, run_id).run_log(), command)

    def _states(self, deployment_id: str | None, run_id: str | None) -> list[DeploymentState]:
        """One deployment, or every deployment of a run."""
        if deployment_id:
            return [DeploymentState.locate(self.results_root, deployment_id)]
        run_dir = ResultsLayout(self.results_root, run_id).run_dir()
        states = [DeploymentState(p) for p in sorted(run_dir.glob("*/*/*/*/state.json"))]
        if not states:
            raise BenchConfigError(f"no deployments under {run_dir}")
        return states

    @staticmethod
    def _deployment(data: dict[str, Any]) -> Deployment:
        """The saved deployment; an empty one when deploy.sh never wrote one (fetchers still get the deployment id)."""
        return Deployment.from_json(data["deployment"]) if data.get("deployment") else Deployment("", {}, {}, {}, {})

    @staticmethod
    def _time(value: str) -> datetime:
        return datetime.fromisoformat(value)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    @classmethod
    def _new_run_id(cls) -> str:
        """No '-' in it, so a deployment id splits into run id, host, mode and message type (DeploymentState.locate)."""
        return cls._now().strftime("%Y%m%dT%H%M%SZ")

    @staticmethod
    def _warn_not_read(state: DeploymentState, host: Host, run_log: RunLog, consequence: str) -> None:
        """Warns about steps after-all-steps hasn't read yet, when the host has per-step after_all_steps fetchers."""
        steps = state.steps_not_read() if any(f.per_step for f in host.fetchers.after_all_steps) else []
        if steps:
            run_log.warning(f"steps {', '.join(steps)} have no after-all-steps data yet: {consequence}")

    def _destroy(self, state: DeploymentState, run_log: RunLog) -> None:
        """Runs destroy.sh with the deploy inputs; on success records teardown_at and drops the auth secret."""
        data = state.read()
        delays = data.get("mock_delays")
        env = ScriptEnv(
            data["deployment_id"],
            data.get("auth_secret") or "",
            tuple(delays) if delays else None,
            data.get("host_settings") or {},
            state.path.parent,
            data.get("build_ak_local", False),
        )
        folder = DeploymentFolder(self.deploy_root, data["platform"], data["host"], data["mode"], data["message_type"])
        run_log.info(f"running destroy.sh in {folder.path}")
        try:
            folder.destroy(env)
        except ScriptFailed as e:
            run_log.error(f"{e}: resources may be left running")
            raise
        run_log.info("destroy.sh done")
        with state.update() as d:
            d["teardown_at"] = KeyedCsv.cell(self._now())
            d.pop("auth_secret", None)


class Deploy(Command):
    RUN_ID = re.compile(r"[A-Za-z0-9_]+")

    def check(self, host: str, mode: str, message_type: str) -> tuple[Host, tuple[float, float] | None, DeploymentFolder]:
        """Checks 1-4, before any script runs (`run` calls this for every combination first)."""
        host_obj = HostRegistry.get(host)
        host_obj.fetchers.validate(host)
        DriverFactory.driver_class(mode, message_type)
        # Every host's names, so one ak-bench.yaml can hold the keys of all hosts
        self.config.fetchers.check_names({f.name for name in HostRegistry.names() for f in HostRegistry.get(name).fetchers.all()})
        delays = self.config.mock_agent.delays() if self.config.mock_agent else None
        folder = DeploymentFolder(self.deploy_root, host_obj.platform, host, mode, message_type)
        folder.check()
        return host_obj, delays, folder

    def execute(self, host: str, mode: str, message_type: str, run_id: str | None, build_ak_local: bool = False) -> str:
        host_obj, delays, folder = self.check(host, mode, message_type)
        if run_id is not None and not self.RUN_ID.fullmatch(run_id):
            raise BenchConfigError(f"--run-id '{run_id}' must match ^[A-Za-z0-9_]+$")
        run_id = run_id or self._new_run_id()
        deployment_id = f"{run_id}-{host}-{mode}-{message_type}"
        deployment_dir = ResultsLayout(self.results_root, run_id).deployment_dir(host_obj.platform, host, mode, message_type)
        settings = self.config.host_settings.get(host)
        host_settings = dict(settings.model_extra or {}) if settings else {}  # max_cooldown_s is the harness's, not deploy.sh's
        started = self._now()
        state = DeploymentState.create(  # refuses a host x mode x message type already deployed in this run
            deployment_dir / "state.json",
            {
                "run_id": run_id,
                "deployment_id": deployment_id,
                "host": host,
                "platform": host_obj.platform,
                "mode": mode,
                "message_type": message_type,
                "deployment": None,
                "auth_secret": secrets.token_hex(32),
                "load_steps": self.config.load_steps,
                # Saved so destroy.sh gets the same inputs even if ak-bench.yaml changed since
                "mock_delays": delays,
                "host_settings": host_settings,
                "build_ak_local": build_ak_local,
                "deploy_started": KeyedCsv.cell(started),
                "deploy_finished": None,
                "steps": {},
                "lock": None,
                "teardown_at": None,
            },
        )
        run_log = self._run_log(run_id, "deploy")
        run_log.info(f"deploying {deployment_id} into {deployment_dir}")
        env = ScriptEnv(deployment_id, state.read()["auth_secret"], delays, host_settings, deployment_dir, build_ak_local)
        with DeploymentLock(state, run_log, "deploy"):
            self._deploy(state, folder, env, run_log, started, delays)
        run_log.info(f"deployed {deployment_id}")
        print(deployment_id)
        return deployment_id

    def _deploy(
        self, state: DeploymentState, folder: DeploymentFolder, env: ScriptEnv, run_log: RunLog, started: datetime, delays: tuple[float, float] | None
    ) -> None:
        try:
            git = RunMetadataWriter.git_state()  # before deploy.sh, which may change the tree
            run_log.info(f"running deploy.sh in {folder.path} (agentkernel from {'the local ak-py build' if env.build_ak_local else 'PyPI'})")
            deployment = folder.deploy(env)
            run_log.info(f"deploy.sh done in {(self._now() - started).total_seconds():.0f} s; endpoint {deployment.endpoint}")
            with state.update() as d:
                d["deployment"] = deployment.to_json()
                d["deploy_finished"] = KeyedCsv.cell(self._now())
            RunMetadataWriter().write(
                state.path.parent, state.run_info(), started, deployment, delays, git, env.build_ak_local, self.config.step_run.after_all_steps_wait_s
            )
            run_log.info(f"wrote run metadata to {state.path.parent}")
        except Exception as e:  # not on Ctrl-C: state.json already holds what `finish` needs to run destroy.sh
            run_log.error(f"deploy failed: {type(e).__name__}: {e}; running destroy.sh for what it may have created")
            try:
                self._destroy(state, run_log)
            except ScriptFailed:
                pass  # logged by _destroy; the deploy failure is the one raised
            raise


class Step(Command):
    def execute(self, deployment_id: str, test_type: str, step: int, replace: bool) -> None:
        state = DeploymentState.locate(self.results_root, deployment_id)
        run_log = self._run_log(state.read()["run_id"], "step")
        with DeploymentLock(state, run_log, f"step {test_type} {step}"):
            data = state.read()  # read under the lock, so no other command can change it until the step ends
            self._refuse(deployment_id, data, test_type, step)
            self._run(state, data, run_log, test_type, step, replace)

    @staticmethod
    def _refuse(deployment_id: str, data: dict[str, Any], test_type: str, step: int) -> None:
        if data["teardown_at"]:
            raise StepRefused(f"{deployment_id} was torn down at {data['teardown_at']}")
        if not data["deployment"]:
            raise StepRefused(f"{deployment_id} has no deployment: deploy.sh did not finish")
        if step not in data["load_steps"]:
            raise StepRefused(f"step {step} is not a load step of {deployment_id}; its load steps: {data['load_steps']}")
        if test_type not in TestType:
            raise StepRefused(f"test type '{test_type}' is not one of {', '.join(TestType)}")

    def _run(self, state: DeploymentState, data: dict[str, Any], run_log: RunLog, test_type: str, step: int, replace: bool) -> None:
        run, deployment, host = state.run_info(), self._deployment(data), HostRegistry.get(data["host"])
        host.fetchers.validate(data["host"])
        layout = ResultsLayout(self.results_root, run.run_id)
        step_dir = layout.step_dir(run.platform, run.host, run.mode, run.message_type, test_type, step, data["load_steps"])
        if step_dir.exists():
            if not replace:
                raise StepRefused(f"{step_dir} already exists; use --replace to run the step again")
            shutil.rmtree(step_dir)
            run_log.info(f"removed the existing {step_dir} (--replace)")
        run_log.info(f"step {test_type} {step} of {run.deployment_id} started; results in {step_dir}")
        runner = StepRunner(self.config, host, FetcherInvoker(run, deployment, run_log), run_log)
        try:
            record = asyncio.run(runner.run(run, deployment, data["auth_secret"], test_type, step, step_dir))
        except Exception as e:  # Ctrl-C is logged by DeploymentLock
            run_log.error(f"step {test_type} {step} of {run.deployment_id} failed: {type(e).__name__}: {e}")
            raise
        with state.update() as d:
            d["steps"][f"{test_type}/{step}"] = {
                "started": KeyedCsv.cell(record.started),
                "before_end": KeyedCsv.cell(record.before_end),
                "t_load_up": KeyedCsv.cell(record.t_load_up),
                "t_load_down": KeyedCsv.cell(record.t_load_down),
                "ended": KeyedCsv.cell(record.ended),
                "cooldown_max_reached": record.cooldown_max_reached,
            }
        ClientRequests.write(step_dir, record.load.records)  # `plot` builds the step CSVs from it and the raw fetcher files
        StepMetadataWriter().write(step_dir, self.config, host, run, record)
        run_log.info(f"wrote client-requests.csv ({len(record.load.records)} requests) and the step metadata of {step_dir}")
        run_log.info(f"step {test_type} {step} of {run.deployment_id} done")

    def force_unlock(self, deployment_id: str, yes: bool) -> None:
        state = DeploymentState.locate(self.results_root, deployment_id)
        confirm = (lambda _: True) if yes else self._ask
        DeploymentLock(state, self._run_log(state.read()["run_id"], "step"), "step --force-unlock").force_unlock(confirm)

    @staticmethod
    def _ask(prompt: str) -> bool:
        try:
            return input(prompt).strip().lower() in ("y", "yes")
        except EOFError:  # Ctrl-D or no terminal: not confirmed
            return False


class AfterAllSteps(Command):
    def execute(self, deployment_id: str) -> None:
        state = DeploymentState.locate(self.results_root, deployment_id)
        run_log = self._run_log(state.read()["run_id"], "after-all-steps")
        with DeploymentLock(state, run_log, "after-all-steps"):  # held through the wait, so Ctrl-C there is logged like any other
            self._fetch(state, run_log)

    def _fetch(self, state: DeploymentState, run_log: RunLog) -> None:
        """Per-step fetchers over each step's range into its folder, whole-run ones over (deploy start, now); a re-run replaces the rows."""
        data = state.read()
        if data["teardown_at"]:
            raise StepRefused(f"{data['deployment_id']} was torn down at {data['teardown_at']}")
        fetchers = HostRegistry.get(data["host"]).fetchers.after_all_steps
        if fetchers:  # nothing to wait for without after_all_steps fetchers
            self._wait(data, run_log)
        run, end = state.run_info(), self._now()
        invoker = FetcherInvoker(run, self._deployment(data), run_log)
        run_log.info(f"after-all-steps of {data['deployment_id']}: {len(fetchers)} after_all_steps fetchers")
        per_step = [f for f in fetchers if f.per_step]
        layout = ResultsLayout(self.results_root, run.run_id)
        for key, times in data["steps"].items() if per_step else ():
            test_type, step = key.split("/")
            step_dir = layout.step_dir(run.platform, run.host, run.mode, run.message_type, test_type, int(step), data["load_steps"])
            if not (step_dir / ClientRequests.FILE).exists():
                run_log.info(f"skipped step {key}: the step stopped before writing its files")
                continue
            run_log.info(f"step {key}: {len(per_step)} fetchers")
            for f in per_step:
                invoker.fetch_and_store(f, "after_all_steps", self._time(times["started"]), self._time(times["ended"]), step_dir, replace=True)
        for f in fetchers:
            if not f.per_step:
                invoker.fetch_and_store(f, "after_all_steps", self._time(data["deploy_started"]), end, state.path.parent, replace=True)
        with state.update() as d:
            d["after_all_steps_at"] = KeyedCsv.cell(end)

    def _wait(self, data: dict[str, Any], run_log: RunLog) -> None:
        """Waits what is left of after_all_steps_wait_s since the last step ended (since the deploy started, if no step ran)."""
        wait_s = self.config.step_run.after_all_steps_wait_s
        last = max((self._time(s["ended"]) for s in data["steps"].values()), default=self._time(data["deploy_started"]))
        left = wait_s - (self._now() - last).total_seconds()
        if left > 0:
            run_log.info(f"waiting {left:g} s (after_all_steps_wait_s {wait_s:g} s since the last step ended) for late cloud data")
            time.sleep(left)


class Plot(Command):
    def execute(self, deployment_id: str | None, run_id: str | None) -> None:
        for state in self._states(deployment_id, run_id):
            with DeploymentLock(state, self._run_log(state.read()["run_id"], "plot"), "plot"):
                self.draw(state)

    def draw(self, state: DeploymentState) -> None:
        """Builds every step's CSVs, draws its graphs from them, then the cost graph when a cost CSV exists. The caller holds the lock."""
        data = state.read()
        run_log = self._run_log(data["run_id"], "plot")
        host, deployment, deployment_dir = HostRegistry.get(data["host"]), self._deployment(data), state.path.parent
        self._warn_not_read(state, host, run_log, "their cloud columns are empty until `after-all-steps`, then `plot`")
        per_request = PerRequestWriter(DriverFactory.driver_class(data["mode"], data["message_type"]))
        for test_type in TestType:
            for step_dir in sorted((deployment_dir / test_type).glob("step-*")):
                if (step_dir / ClientRequests.FILE).exists() and (step_dir / "step-metadata.json").exists():
                    run_log.info(f"building the CSVs of {step_dir}")
                    try:
                        per_request.write(step_dir)
                        PerWindowWriter(host, deployment).write(step_dir)
                    except Exception as e:  # noqa: BLE001 - one bad step is logged, the others are still built and drawn
                        run_log.error(f"building the CSVs of {step_dir} failed: {type(e).__name__}: {e}")
                        continue
                elif not (step_dir / "per-request.csv").exists():  # a folder made before `plot` built the CSVs is drawn as it is
                    run_log.info(f"skipped {step_dir}: the step stopped before writing its files")
                    continue
                run_log.info(f"drawing the graphs of {step_dir}")
                StepPlots(run_log).draw(step_dir, test_type, host, deployment)
        run_log.info(f"drawing the cost graph of {deployment_dir} (if a cost CSV exists)")
        CostReport(run_log).draw(deployment_dir)
        run_log.info(f"graphs of {data['deployment_id']} done")


class Finish(Command):
    def execute(self, deployment_id: str) -> bool:
        """Returns whether post-run is needed."""
        state = DeploymentState.locate(self.results_root, deployment_id)
        run_log = self._run_log(state.read()["run_id"], "finish")
        with DeploymentLock(state, run_log, "finish"):
            return self._finish(state, run_log)

    def _finish(self, state: DeploymentState, run_log: RunLog) -> bool:
        data = state.read()
        if data["teardown_at"]:  # set only by a successful destroy, so a failed teardown can still be retried
            raise StepRefused(f"{data['deployment_id']} was torn down at {data['teardown_at']}")
        run_log.info(f"tearing down {data['deployment_id']}")
        self._warn_not_read(state, HostRegistry.get(data["host"]), run_log, "teardown can delete what `after-all-steps` reads; tearing down anyway")
        self._destroy(state, run_log)
        return self._torn_down(data, HostRegistry.get(data["host"]), run_log)

    @staticmethod
    def _torn_down(data: dict[str, Any], host: Host, run_log: RunLog) -> bool:
        run_log.info(f"tore down {data['deployment_id']}")
        names = [f.name for f in host.fetchers.after_teardown]
        print(f"post-run needed: {', '.join(names)}" if names else "post-run not needed")
        return bool(names)


class PostRun(Command):
    def execute(self, deployment_id: str | None, run_id: str | None) -> None:
        states = self._states(deployment_id, run_id)
        for state in states:  # checked before the lock: a set teardown_at is never cleared
            if not state.read()["teardown_at"]:
                raise StepRefused(f"{state.read()['deployment_id']} is not torn down; run finish first")
        for state in states:
            run_log = self._run_log(state.read()["run_id"], "post-run")
            with DeploymentLock(state, run_log, "post-run"):
                self._post_run(state, run_log)

    def _post_run(self, state: DeploymentState, run_log: RunLog) -> None:
        data = state.read()
        invoker = FetcherInvoker(state.run_info(), self._deployment(data), run_log)
        start, end = self._time(data["deploy_started"]), self._time(data["teardown_at"])
        fetchers = HostRegistry.get(data["host"]).fetchers.after_teardown
        run_log.info(f"post-run of {data['deployment_id']}: after_teardown fetchers {', '.join(f.name for f in fetchers) or 'none'}")
        for f in fetchers:
            invoker.fetch_and_store(f, "after_teardown", start, end, state.path.parent, replace=True)
        FetcherGraphs(run_log).draw(fetchers, state.path.parent)


class Run(Command):
    def __init__(self, config: BenchConfig, results_root: Path, deploy_root: Path):
        super().__init__(config, results_root, deploy_root)
        self.deploy = Deploy(config, results_root, deploy_root)
        self.step = Step(config, results_root, deploy_root)
        self.after_all_steps = AfterAllSteps(config, results_root, deploy_root)
        self.plot = Plot(config, results_root, deploy_root)
        self.finish = Finish(config, results_root, deploy_root)

    def execute(
        self, hosts: list[str] | None, modes: list[str] | None, message_types: list[str] | None, steps: list[int] | None, build_ak_local: bool = False
    ) -> None:
        hosts = hosts or self.config.hosts or HostRegistry.names()
        modes = modes or self.config.modes or list(dict.fromkeys(m for m, _ in DriverFactory.BUILTINS))
        message_types = message_types or self.config.message_types or list(dict.fromkeys(t for _, t in DriverFactory.BUILTINS))
        bad = [s for s in steps or [] if s not in self.config.load_steps]
        if bad:
            raise BenchConfigError(f"--steps {', '.join(map(str, bad))} not in load_steps {self.config.load_steps}")
        combinations = list(dict.fromkeys((h, m, t) for h in hosts for m in modes for t in message_types))
        if not combinations:
            raise BenchConfigError(f"nothing to run: hosts {hosts}, modes {modes}, message types {message_types}")
        for combination in combinations:  # a bad combination is refused before the first deploy
            self.deploy.check(*combination)

        run_id = self._new_run_id()
        run_log = self._run_log(run_id, "run")
        selected = [n for n in self.config.load_steps if not steps or n in steps]
        run_log.info(
            f"run {run_id}: deployments {['-'.join(c) for c in combinations]}, "
            f"steps {selected}, test types {[str(t) for t in self.config.test_types]}"
        )
        for i, combination in enumerate(combinations, 1):
            run_log.info(f"deployment {i}/{len(combinations)}: {'-'.join(combination)}")
            deployment_id = self.deploy.execute(*combination, run_id, build_ak_local)
            try:
                planned = [(test_type, n) for n in selected for test_type in self.config.test_types]
                for k, (test_type, n) in enumerate(planned, 1):
                    run_log.info(f"step {k}/{len(planned)} of {deployment_id}: {test_type} {n}")
                    self.step.execute(deployment_id, test_type, n, False)
                self.after_all_steps.execute(deployment_id)
                self.plot.execute(deployment_id, None)
            except Exception as e:  # Ctrl-C stops the run at once, also without this message
                message = f"{type(e).__name__}: {e}; {deployment_id} is still deployed: `ak-bench finish --deployment {deployment_id}` tears it down"
                run_log.error(f"run stopped: {message}")
                raise RunStopped(message) from e
            self.finish.execute(deployment_id)
        run_log.info(f"run {run_id} done")
