"""
Agent Kernel Integration with Attendee

This package contains the Agent Kernel integration implementation for Attendee Realtime Voice (EXPERIMENTAL): an agent in a
Google Meet call through a self-hosted Attendee bot. Zoom and Teams links work the same way but are not tested. Tested against
Attendee v1.105.3.
"""

import importlib.metadata

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .adapter import AttendeeEdgeAdapter, AttendeeLifecycleAdapter
from .client import AttendeeClient
from .log_filter import MediaTokenLogFilter
