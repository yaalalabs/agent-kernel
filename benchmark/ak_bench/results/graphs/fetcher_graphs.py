from pathlib import Path
from typing import ClassVar

from ak_bench.fetchers.core.base import BaseFetcher
from ak_bench.fetchers.core.cost import CostFetcher
from ak_bench.results.graphs.cost_graph import CostReport
from ak_bench.run.run_log import RunLog


class FetcherGraphs:
    """Draws only the deployment graphs of the given fetchers' families (post-run), not every graph again."""

    GRAPHS: ClassVar[dict[type[BaseFetcher], type[CostReport]]] = {CostFetcher: CostReport}

    def __init__(self, run_log: RunLog):
        self.run_log = run_log

    def draw(self, fetchers: list[BaseFetcher], deployment_dir: Path) -> None:
        graphs: list[type[CostReport]] = []
        for f in fetchers:
            graph = next((g for family, g in self.GRAPHS.items() if isinstance(f, family)), None)
            if graph is None:
                self.run_log.info(f"fetcher {f.name} has no graph; nothing drawn for it")
            elif graph not in graphs:
                graphs.append(graph)
        for graph in graphs:
            graph(self.run_log).draw(deployment_dir)
