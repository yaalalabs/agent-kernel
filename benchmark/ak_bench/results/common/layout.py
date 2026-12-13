from pathlib import Path


class ResultsLayout:
    """Every path under results/. Returns paths only; folders are created by whoever writes into them."""

    def __init__(self, root: Path, run_id: str):
        self.root = Path(root)
        self.run_id = run_id

    def run_dir(self) -> Path:
        return self.root / self.run_id

    def run_log(self) -> Path:
        return self.run_dir() / "run.log"

    def deployment_dir(self, platform: str, host: str, mode: str) -> Path:
        """Holds state.json, run-metadata.json and the cost CSVs."""
        return self.run_dir() / platform / host / mode

    def deployment_dirs(self) -> list[Path]:
        """Every deployment folder of the run that holds a state.json. The glob is built from deployment_dir, so a change
        to the folder levels changes both."""
        pattern = self.deployment_dir("*", "*", "*").relative_to(self.run_dir()) / "state.json"
        return sorted(p.parent for p in self.run_dir().glob(str(pattern)))

    def test_type_dir(self, platform: str, host: str, mode: str, test_type: str) -> Path:
        """Holds the test type's step folders."""
        return self.deployment_dir(platform, host, mode) / test_type

    def step_dir(self, platform: str, host: str, mode: str, test_type: str, step: int, load_steps: list[int]) -> Path:
        """step-<N>, zero-padded to the digits of the largest saved load step ([1, 10, 100, 1000] -> step-0001)."""
        width = len(str(max(load_steps)))
        return self.test_type_dir(platform, host, mode, test_type) / f"step-{step:0{width}d}"
