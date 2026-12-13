"""``integration/adapter/base.py`` must load without FastAPI (the serverless delivery path and the Gmail poller ship without it)."""

import subprocess
import sys
import textwrap


class TestBaseImportsWithoutFastAPI:
    def test_importing_base_leaves_fastapi_out(self):
        code = textwrap.dedent("""
            import sys
            import agentkernel.integration.adapter.base as base

            loaded = sorted(name for name in sys.modules if name == "fastapi" or name.startswith("fastapi."))
            assert base.EdgeLifecycleAdapter.extend_router is not None
            assert not loaded, f"base.py loaded FastAPI: {loaded[:5]}"
            """)
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr or result.stdout
