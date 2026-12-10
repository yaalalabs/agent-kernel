import random


class BurstSchedule:
    """One request per client, all at the start."""

    def plans(self, clients: int) -> list[list[float]]:
        """Every client's send offsets from the step's base, in seconds."""
        return [[0.0] for _ in range(clients)]


class SteadySchedule:
    """Each client waits rng.uniform(min_s, max_s) before every send, its first included, for load_time_s from the first send."""

    def __init__(self, min_s: float, max_s: float, load_time_s: float, rng: random.Random):
        self.min_s = min_s
        self.max_s = max_s
        self.load_time_s = load_time_s
        self.rng = rng

    def plans(self, clients: int) -> list[list[float]]:
        """Every client's send offsets from the step's base, in seconds."""
        # the first send waits a gap too, so the clients don't all send at 0 (a burst at the start of a steady step)
        plans = [self._offsets(self.load_time_s + self.max_s) for _ in range(clients)]
        # load_time_s counts from the first send of any client (t_load_up), so a send after that is dropped
        end = min(plan[0] for plan in plans) + self.load_time_s
        return [[t for t in plan if t <= end] for plan in plans]

    def _offsets(self, until: float) -> list[float]:
        """One client's sends: each a uniform(min_s, max_s) gap after the previous one (or after 0), up to `until`."""
        t, out = 0.0, []
        while (t := t + self.rng.uniform(self.min_s, self.max_s)) <= until:
            out.append(t)
        return out
