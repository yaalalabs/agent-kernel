import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from mocks.host import mock_host

from ak_bench.config import BenchConfig
from ak_bench.fetchers.core.cost import CostInfo, CostItem
from ak_bench.hosts.host import Host
from ak_bench.hosts.registry import HostRegistry
from ak_bench.results.common.layout import ResultsLayout

DEPLOY_ROOT = Path(__file__).parent.parent / "mocks" / "deploy"
SECRET = "ab" * 32
RUN_ID = "20261124T100000Z"
DEPLOYMENT_ID = f"{RUN_ID}-mock-websocket"


@dataclass
class Bench:
    """The mock host registered, the mock deployment folder, results under tmp_path."""

    config: BenchConfig
    results: Path
    host: Host

    def __call__(self, command: type, deploy_root: Path = DEPLOY_ROOT):
        return command(self.config, self.results, deploy_root)

    def deployment_dirs(self) -> list[Path]:
        """Every deployment folder of every run under the results root."""
        return [d for run in sorted(self.results.glob("*")) if run.is_dir() for d in ResultsLayout(self.results, run.name).deployment_dirs()]

    def deployment_dir(self, run_id: str = RUN_ID) -> Path:
        return ResultsLayout(self.results, run_id).deployment_dir("mock", "mock", "websocket")

    def state(self, run_id: str = RUN_ID) -> dict:
        return json.loads((self.deployment_dir(run_id) / "state.json").read_text())

    def run_log(self, run_id: str = RUN_ID) -> str:
        return ResultsLayout(self.results, run_id).run_log().read_text()

    def run_log_of(self, deployment_dir: Path) -> str:
        """The run log of the run that holds deployment_dir, found by the run id in its state.json."""
        return self.run_log(json.loads((deployment_dir / "state.json").read_text())["run_id"])


@pytest.fixture
def bench(fast_config, tmp_path, monkeypatch) -> Bench:
    host = mock_host()
    now = datetime.now(UTC)
    host.fetchers.after_teardown[0].script.append(CostInfo([CostItem(now, now, "ecs", 1.25, "unblended")]))
    monkeypatch.setitem(HostRegistry._BUILTINS, "mock", host)
    monkeypatch.setattr("ak_bench.run.commands.secrets.token_hex", lambda _: SECRET)  # MockWsServer checks tokens against it
    fast_config.step_run.max_cooldown_s = 0.3  # the mock cool-down checks never settle
    fast_config.hosts = ["mock"]
    return Bench(fast_config, tmp_path / "results", host)
