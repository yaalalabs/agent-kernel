from dataclasses import dataclass, field

from ak_bench.errors import HostRefused
from ak_bench.fetchers.core.base import BaseFetcher
from ak_bench.fetchers.core.scaling import ScalingInfoFetcher


@dataclass
class FetcherSchedule:
    during_step: list[BaseFetcher] = field(default_factory=list)
    cooldown_checks: list[BaseFetcher] = field(default_factory=list)
    after_step: list[BaseFetcher] = field(default_factory=list)
    after_all_steps: list[BaseFetcher] = field(default_factory=list)
    after_teardown: list[BaseFetcher] = field(default_factory=list)

    def all(self) -> list[BaseFetcher]:
        """Every distinct fetcher object, first-seen order."""
        lists = (self.during_step, self.cooldown_checks, self.after_step, self.after_all_steps, self.after_teardown)
        return list({id(f): f for fetchers in lists for f in fetchers}.values())

    def in_step_lists(self, family: type) -> list[BaseFetcher]:
        """Distinct per-step fetchers of this family that write into a step folder (the step lists and after_all_steps), first-seen order."""
        lists = (self.during_step, self.cooldown_checks, self.after_step, self.after_all_steps)
        return list({id(f): f for fetchers in lists for f in fetchers if isinstance(f, family) and f.per_step}.values())

    def validate(self, host: str) -> None:
        seen: dict[str, BaseFetcher] = {}
        for f in self.all():
            if not getattr(f, "name", ""):
                raise HostRefused(f"host '{host}': fetcher {type(f).__name__} has no name")
            if f.name in seen:  # result rows are keyed by name, so one would overwrite the other
                raise HostRefused(f"host '{host}': fetchers {type(seen[f.name]).__name__} and {type(f).__name__} both have the name '{f.name}'")
            seen[f.name] = f
        for list_name in ("during_step", "cooldown_checks", "after_step"):
            for f in getattr(self, list_name):
                if not f.per_step:  # these lists only get one step's range
                    raise HostRefused(f"host '{host}': {list_name} fetcher '{f.name}' is not per step (per_step = False)")
        for f in self.cooldown_checks:
            if type(f).is_settled is BaseFetcher.is_settled:
                raise HostRefused(f"host '{host}': cooldown_checks fetcher '{f.name}' does not implement is_settled()")
            if isinstance(f, ScalingInfoFetcher) and "running" not in f.count_types:
                raise HostRefused(f"host '{host}': cooldown_checks fetcher '{f.name}' does not give the 'running' count type")
