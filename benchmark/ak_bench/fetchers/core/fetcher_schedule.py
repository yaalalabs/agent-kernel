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
            if f.name in seen:  # each fetcher's CSV is named after it, so one would overwrite the other
                raise HostRefused(f"host '{host}': fetchers {type(seen[f.name]).__name__} and {type(f).__name__} both have the name '{f.name}'")
            if "/" in f.name or "\\" in f.name:  # the name is part of its CSV's file name
                raise HostRefused(f"host '{host}': fetcher name '{f.name}' has a path separator")
            seen[f.name] = f
        families: dict[str, BaseFetcher] = {}
        for f in self.all():
            # one fetcher per kind: plot merges a family's CSVs per request and stage, so a second one would overwrite the first
            if f.family_file in families:
                raise HostRefused(
                    f"host '{host}': fetchers '{families[f.family_file].name}' and '{f.name}' are both {f.family_file} fetchers; bind only one"
                )
            families[f.family_file] = f
        stored_in: dict[int, str] = {}
        for list_name in ("during_step", "after_step", "after_all_steps", "after_teardown"):
            for f in getattr(self, list_name):
                if id(f) in stored_in:  # one CSV per fetcher: the later list's re-read would delete what the earlier one stored
                    raise HostRefused(
                        f"host '{host}': fetcher '{f.name}' is in two storing lists ({stored_in[id(f)]}, {list_name}); use two fetchers"
                    )
                stored_in[id(f)] = list_name
        for list_name in ("during_step", "cooldown_checks", "after_step"):
            for f in getattr(self, list_name):
                if not f.per_step:  # these lists only get one step's range
                    raise HostRefused(f"host '{host}': {list_name} fetcher '{f.name}' is not per step (per_step = False)")
        for f in self.cooldown_checks:
            if type(f).is_settled is BaseFetcher.is_settled:
                raise HostRefused(f"host '{host}': cooldown_checks fetcher '{f.name}' does not implement is_settled()")
            if isinstance(f, ScalingInfoFetcher) and "running" not in f.count_types:
                raise HostRefused(f"host '{host}': cooldown_checks fetcher '{f.name}' does not give the 'running' count type")
