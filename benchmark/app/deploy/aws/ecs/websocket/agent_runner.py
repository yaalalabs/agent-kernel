import agent  # noqa: F401  registers the benchmark agent (mock or real) before the runner starts
from agentkernel.pipeline import AgentRunner

if __name__ == "__main__":
    AgentRunner.run()
