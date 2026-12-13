"""A stand-in for Acme's policy service: the proprietary system that holds who may do what.

A real one is a service the application reaches over the network, through a client library of its own. This one
answers from a JSON file, policy.json, in the service's own names: role bindings, each giving its members a set
of permissions on one resource. Like the service it stands in for, it answers from the policy as it is now (the
file is read for every question, so an edit applies to the next request), and it keeps an audit log: one JSON
line per question, with its answer.
"""

import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any


class AcmePolicy:
    """Answers "may any of these subjects do this action on this resource" from Acme's role bindings."""

    def __init__(self, policy_file: str | Path, audit_log: str | Path | None = None):
        """
        :param policy_file: The policy, as JSON: {"bindings": [{"members", "resource", "permissions"}, ...]}.
        :param audit_log: Where each question is recorded, one JSON line each. Omitted, nothing is recorded.
        :raises OSError: If the policy cannot be read.
        :raises ValueError: If it is not a policy.
        """
        self._policy_file = Path(policy_file)
        self._audit_log = Path(audit_log) if audit_log else None
        self._lock = threading.Lock()
        self._bindings()

    def may(self, subjects: Sequence[str], action: str, resource: str) -> bool:
        """
        :param subjects: Every name the caller goes by: the employee, and each role it holds.
        :param action: The permission asked about.
        :param resource: What it is asked about.
        :return: Whether a binding gives one of the subjects the permission on the resource.
        :raises OSError: If the policy cannot be read now.
        """
        allowed = any(
            binding["resource"] == resource
            and action in binding["permissions"]
            and not set(binding["members"]).isdisjoint(subjects)
            for binding in self._bindings()
        )
        if self._audit_log is not None:
            line = json.dumps({"subjects": list(subjects), "action": action, "resource": resource, "allowed": allowed})
            with self._lock, self._audit_log.open("a") as log:
                log.write(line + "\n")
        return allowed

    def _bindings(self) -> list[dict[str, Any]]:
        policy = json.loads(self._policy_file.read_text())
        bindings = policy.get("bindings") if isinstance(policy, dict) else None
        if not isinstance(bindings, list) or not all(isinstance(binding, dict) for binding in bindings):
            raise ValueError(f"{self._policy_file} holds no list of bindings")
        if any({"members", "resource", "permissions"} - binding.keys() for binding in bindings):
            raise ValueError(f"{self._policy_file} has a binding without its members, resource or permissions")
        return bindings
