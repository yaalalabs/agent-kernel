"""ScheduleManager — service façade for the scheduling capability.

Owns the scheduled-task lifecycle: semantic validation of an occurrence rule, the ordering of
store and provider writes (and the rollback when the second one fails), ownership enforcement,
the frozen trigger body every occurrence delivers, and occurrence recording. A single shared
instance serves the ChatService interception, the management routes and the agent tools.
"""

import json
import logging
import uuid
from threading import RLock
from typing import Any, ClassVar, Optional

from ..core.config import AKConfig
from ..core.model import AgentSurface, BaseChatRequest, Principal, ScheduleSpec
from ..core.service import AgentService
from ..core.util.factory import AKConfigError
from ..core.util.pagination import DEFAULT_PAGE_SIZE, clamp_limit, decode_cursor, encode_cursor
from ..pipeline.transport.base import QueueTransportFactory
from .model import TOKEN_OCCURRENCE_TIME, TOKEN_REQUEST_ID, ScheduledTask, ScheduledTaskPage, ScheduleStatus, utc_now_iso
from .provider.base import ScheduleProvider, ScheduleProviderFactory
from .store.base import ScheduleStore, ScheduleStoreBuilder
from .timing import OccurrenceCalculator

# Fields an amendment may carry: the occurrence rule, the prompt, and the paused/active switch.
# Everything else about a task (its owner, its session, its occurrence history) is immutable.
_SPEC_AMENDABLE_FIELDS = frozenset({"at", "cron", "timezone", "session_mode"})
_AMENDABLE_FIELDS = _SPEC_AMENDABLE_FIELDS | {"prompt", "status"}

# Statuses an amendment may set: completing and cancelling are lifecycle outcomes, not amendments.
_AMENDABLE_STATUSES = (ScheduleStatus.ACTIVE, ScheduleStatus.PAUSED)

# Statuses that close a task: neither an amendment nor a cancellation applies to one.
_TERMINAL_STATUSES = (ScheduleStatus.COMPLETED, ScheduleStatus.CANCELLED)


class ScheduleManager:
    """Service façade owning scheduled-task lifecycle, ownership and trigger bodies."""

    _instance: ClassVar[Optional["ScheduleManager"]] = None
    _lock: ClassVar[RLock] = RLock()
    _log = logging.getLogger("ak.schedule.manager")

    def __init__(self, provider: ScheduleProvider, store: ScheduleStore):
        """Initialize a ScheduleManager instance. Use :meth:`get`, not this constructor.

        :param provider: Backend that fires the task's occurrences.
        :param store: Backend that persists the task records.
        :raises AKConfigError: If the provider cannot deliver to the configured queue transport, or
                               if the local provider or the in-memory store is paired with anything
                               but a single process.
        """
        self._provider = provider
        self._store = store
        self._validate_transport_compatibility()
        self._validate_local_provider_topology()
        self._validate_store_topology()
        # On the in-memory transport every occurrence is run by this process, so a task's agent has to be
        # hosted here; on a broker the agent runner is another process and the registry says what exists.
        self._runs_occurrences = QueueTransportFactory.resolve_type() == "in_memory"

    @classmethod
    def get(cls) -> Optional["ScheduleManager"]:
        """Return the shared ScheduleManager instance, or None when the scheduling capability is
        not configured (no 'schedule' block). Callers use the None check as the feature-enabled check.

        :return: The shared instance, or None if the capability is disabled.
        :raises AKConfigError: If the configured provider, store, or transport pairing is unusable.
        """
        if AKConfig.get().schedule is None:
            return None
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(provider=ScheduleProviderFactory.create(), store=ScheduleStoreBuilder.build())
            return cls._instance

    @classmethod
    def validate_configuration(cls) -> None:
        """Build the shared instance eagerly, turning an unusable configuration into a startup
        failure rather than a 500 on the first request that schedules anything.

        A no-op when the capability is not configured. Called where the capability's own surface
        is set up — the management routes as they are mounted — so no other layer has to know the
        scheduling backends exist. An app that mounts no routes and reaches the capability only
        through the agent tools builds its backends on first use instead.

        :raises AKConfigError: If the configured provider, store, or transport pairing is unusable.
        """
        cls.get()

    @classmethod
    def reset(cls) -> None:
        """Drop the shared instance so the next get() rebuilds from config. Intended for testing."""
        with cls._lock:
            cls._instance = None

    def create_from_request(self, req: BaseChatRequest) -> ScheduledTask:
        """Register the schedule block of a chat request as a scheduled task.

        :param req: The chat request carrying the schedule block.
        :return: The created task.
        :raises ValueError: If the request carries no schedule block, or the schedule is unusable.
        :raises PermissionError: If the request carries no authenticated principal.
        :raises AgentNotFoundError: If the request names an agent that is not available, or one kept
            off the surface the request entered by.
        :raises ScheduleError: If the provider rejected the registration.
        """
        if req.schedule is None:
            raise ValueError("The request carries no 'schedule' block")
        return self.create(
            principal=req.principal or Principal.anonymous(),
            prompt=req.prompt,
            spec=req.schedule,
            agent=req.agent,
            session_id=req.session_id,
            surface=req.surface,
        )

    def create(
        self,
        principal: Principal | None,
        prompt: str | None,
        spec: ScheduleSpec,
        agent: str | None = None,
        session_id: str | None = None,
        surface: AgentSurface | None = None,
    ) -> ScheduledTask:
        """Validate, store and register a new scheduled task.

        The record is written before the provider registration and rolled back (hard-deleted) if
        that registration fails, so a stored active task always has a live registration behind it.

        :param principal: The owner; must be authenticated, since every later mutation is checked
            against its subject and every occurrence runs as it.
        :param prompt: The prompt each occurrence runs.
        :param spec: The occurrence rule.
        :param agent: The agent each occurrence runs on, or None for the default.
        :param session_id: Originating session of the task.
        :param surface: The surface the creating request entered by, or None when no surface governs
            it (a schedule tool). A named agent must be served on it: a request that could not run
            the agent now cannot schedule it either. The task keeps it and every occurrence carries
            it, so an occurrence is served the agents the creating request would have been: a task
            naming no agent runs the first agent on that surface, not one kept off it.
        :return: The created task, carrying its provider reference.
        :raises PermissionError: If the principal is missing or anonymous, or the access gate gives it
            no level on an agent it may see.
        :raises AgentNotFoundError: If the named agent is not available, is kept off the surface, or is
            one the principal may not see.
        :raises ValueError: If the prompt, session or occurrence rule is unusable.
        :raises ScheduleError: If the provider rejected the registration.
        """
        if principal is None or principal.is_anonymous:
            raise PermissionError("scheduling requires an authenticated principal")
        user_id = principal.subject
        if not prompt:
            raise ValueError("Scheduling requires a prompt to run at the scheduled time")
        if not session_id:
            raise ValueError("Scheduling requires a session_id on the request")
        # Every occurrence runs unattended, so a named agent that does not exist has to fail here,
        # where the caller still sees it, rather than in the runner at each fire time. Only a named
        # agent is checked: an unnamed one resolves to whatever default the firing process has, and
        # that process is not necessarily this one. Where this process is the one that fires, the agent
        # must be hosted here: a descriptor a removed agent left in a shared registry is not enough.
        # With an authorization block the owner must also be one the access gate lets use the agent,
        # since every occurrence runs as the owner.
        if agent:
            AgentService.ensure_agent_available(agent, principal, hosted=self._runs_occurrences, surface=surface)
        OccurrenceCalculator.validate(spec)

        now = utc_now_iso()
        # The owner is the user alone: the actor is the agent of the run that created the task, and
        # the credential handle dies with that run, so neither belongs in a record every occurrence
        # of the task is going to run as.
        owner = principal.model_copy(update={"actor": None, "credential_ref": None})
        task = ScheduledTask(
            task_id=str(uuid.uuid4()),
            user_id=user_id,
            principal=owner.model_dump(mode="json"),
            prompt=prompt,
            agent=agent,
            session_id=session_id,
            surface=surface,
            spec=spec,
            created_at=now,
            updated_at=now,
        )
        self._store.create(task)
        try:
            provider_ref = self._provider.create(task, self._build_trigger_body(task))
        except Exception:
            self._log.error(f"Rolling back scheduled task {task.task_id}: provider registration failed")
            self._store.delete(task.task_id)
            raise
        self._log.info(f"Created scheduled task {task.task_id} for user {user_id}")
        return self._store.update(task.model_copy(update={"provider_ref": provider_ref, "updated_at": utc_now_iso()}))

    def get_task(self, task_id: str, user_id: str | None = None) -> ScheduledTask | None:
        """Load a task by id, optionally enforcing ownership.

        :param task_id: Identifier of the task.
        :param user_id: When provided, the task's owner must match.
        :return: The task, or None if it does not exist.
        :raises PermissionError: If user_id is provided and does not own the task.
        """
        task = self._store.get(task_id)
        if task is None:
            return None
        self._check_ownership(task, user_id)
        return task

    def list_tasks(self, user_id: str | None = None, limit: int | None = None, cursor: str | None = None) -> ScheduledTaskPage:
        """Return a page of scheduled tasks, most-recently updated first.

        :param user_id: Filter by owning user id; unfiltered when omitted.
        :param limit: Maximum number of tasks (clamped to [1, MAX_PAGE_SIZE]).
        :param cursor: Opaque cursor from a previous page's next_cursor.
        :return: A ScheduledTaskPage with the tasks and the next opaque cursor.
        :raises ValueError: If the cursor is malformed.
        """
        offset = decode_cursor(cursor)
        page_size = clamp_limit(limit, DEFAULT_PAGE_SIZE)
        tasks, next_offset = self._store.list(user_id=user_id, limit=page_size, offset=offset)
        return ScheduledTaskPage(tasks=tasks, next_cursor=encode_cursor(next_offset))

    def update(self, task_id: str, amendment: dict[str, Any], user_id: str | None = None) -> ScheduledTask:
        """Amend a task's occurrence rule, prompt, or paused/active state.

        The amendment carries the full amendable representation (PUT semantics): the occurrence
        rule is replaced as a unit, so an amendment that names any occurrence field and omits the
        others clears them rather than keeping the previous values (see :meth:`_apply_amendment`).
        The store is written first and restored to the previous record if the provider rejects
        the amendment.

        :param task_id: Identifier of the task to amend.
        :param amendment: The amendable fields: at, cron, timezone, session_mode, prompt, status.
        :param user_id: When provided, the task's owner must match.
        :return: The amended task.
        :raises KeyError: If the task does not exist.
        :raises PermissionError: If user_id is provided and does not own the task.
        :raises ValueError: If the task is closed, predates principal ownership, or the amendment
            is unusable.
        :raises ScheduleError: If the provider rejected the amendment.
        """
        previous = self._require_amendable_task(task_id, user_id)
        if previous.principal is None:
            # An amendment re-freezes the trigger body. With no stored owner that body would carry
            # no principal, and its occurrences would run anonymous and go unrecorded, so a task
            # from before principal ownership is cancelled and created again, never amended.
            raise ValueError(f"Scheduled task {task_id} predates principal ownership and cannot be amended; cancel it and create it again")
        unknown_fields = set(amendment) - _AMENDABLE_FIELDS
        if unknown_fields:
            raise ValueError(f"Cannot amend {sorted(unknown_fields)} of a scheduled task; amendable fields are {sorted(_AMENDABLE_FIELDS)}")

        amended = self._apply_amendment(previous, amendment)
        OccurrenceCalculator.validate(amended.spec)
        self._store.update(amended)
        try:
            self._provider.update(amended, self._build_trigger_body(amended))
        except Exception:
            self._log.error(f"Restoring scheduled task {task_id}: provider amendment failed")
            self._store.update(previous)
            raise
        self._log.info(f"Amended scheduled task {task_id} (status {amended.status.value})")
        return amended

    def cancel(self, task_id: str, user_id: str | None = None) -> ScheduledTask:
        """Cancel a task: deregister its occurrences and record the cancellation.

        The record survives as the audit trail, so cancellation is a status transition rather
        than a delete. Deregistration tolerates a registration that is already gone, which is the
        normal state of a one-time schedule that has already fired.

        Ordered as :meth:`create` and :meth:`update` are — store first, provider second, store
        restored if the provider rejects — so a caller that sees an error never has to wonder which
        of the two took effect. The window this leaves, where the record reads cancelled while the
        registration can still fire once, is the harmless direction: ``apply_trigger`` refuses to
        complete a cancelled task, so a trigger landing in it records its occurrence and nothing more.

        :param task_id: Identifier of the task to cancel.
        :param user_id: When provided, the task's owner must match.
        :return: The cancelled task.
        :raises KeyError: If the task does not exist.
        :raises PermissionError: If user_id is provided and does not own the task.
        :raises ValueError: If the task is already closed.
        :raises ScheduleError: If the provider rejected the deregistration.
        """
        previous = self._require_amendable_task(task_id, user_id)
        cancelled = previous.model_copy(update={"status": ScheduleStatus.CANCELLED, "updated_at": utc_now_iso()})
        self._store.update(cancelled)
        try:
            if previous.provider_ref:
                self._provider.delete(previous.provider_ref)
        except Exception:
            self._log.error(f"Restoring scheduled task {task_id}: provider deregistration failed")
            self._store.update(previous)
            raise
        self._log.info(f"Cancelled scheduled task {task_id}")
        return cancelled

    def record_trigger(
        self,
        task_id: str,
        principal: Principal | None,
        request_id: str | None = None,
        occurred_at: str | None = None,
        error: str | None = None,
    ) -> None:
        """Record that an occurrence of a task fired, and complete a one-time task.

        Never raises: the occurrence fields are advisory bookkeeping, and a store that cannot
        take them must not fail the run the trigger started. A rejected owner is the same kind of
        non-event — the run itself is legitimate, only its claim to be someone's occurrence is not.

        An occurrence that was not run (``error``) is recorded like one that was, with the reason
        in the task's ``last_error``: it fired, and for a one-time task it was the only occurrence.

        :param task_id: Identifier of the task that fired.
        :param principal: The principal the run acts as; its subject must own the task or nothing
            is recorded.
        :param request_id: Request id of the run the occurrence produced, when known.
        :param occurred_at: Occurrence timestamp reported by the provider; now when omitted.
        :param error: Why the occurrence was not run (its owner may no longer use the agent); None
            when it ran.
        """
        try:
            task = self._store.get(task_id)
            if task is None:
                self._log.warning(f"Trigger received for unknown scheduled task {task_id}")
                return
            if not self._owns_occurrence(task, principal):
                return
            # The reason is handed over only when there is one: a bring-your-own store written before
            # the keyword existed keeps recording every occurrence that runs.
            reason = {"error": error} if error else {}
            # A one-time schedule has no further occurrences, so the trigger closes it.
            self._store.record_trigger(
                task_id,
                request_id=request_id,
                occurred_at=occurred_at or utc_now_iso(),
                completed=task.spec.at is not None,
                **reason,
            )
        except Exception as exc:
            self._log.error(f"Failed to record trigger of scheduled task {task_id}: {exc}")

    def _owns_occurrence(self, task: ScheduledTask, principal: Principal | None) -> bool:
        """Check that a run claiming to be a task's occurrence is entitled to say so.

        The trigger metadata (``scheduled_task_id``) rides on the ordinary chat request that
        providers deliver. The public chat routes reject it (``ChatRunRequest``), but a custom route
        parsing ``BaseRunRequest`` still accepts it, so a caller there can name any task id. A genuine
        trigger always matches, because the manager froze the owner's principal into the body; a
        forged one names a task it does not own, and would otherwise inflate another user's occurrence
        counters and complete their one-time task out from under them (after which no amendment or
        cancellation is accepted).

        Stricter than :meth:`_check_ownership`: an absent or anonymous principal is a mismatch
        rather than an unauthenticated caller to wave through, since running anonymous would
        reopen the hole. A subject is unique only within its namespace, so the frozen owner is
        matched on namespace and subject together; only a task from before the owner's principal
        was stored falls back to the subject alone.

        :param task: The task the run claims to be an occurrence of.
        :param principal: The principal the run acts as.
        :return: True when the occurrence may be recorded.
        """
        subject = Principal.subject_of(principal)
        if subject is not None and principal is not None:
            if task.principal is not None:
                if (task.principal.get("namespace"), task.principal.get("subject")) == (principal.namespace, subject):
                    return True
            elif task.user_id == subject:
                return True
        self._log.warning(f"Ignoring trigger for scheduled task {task.task_id}: subject {subject} does not own it")
        return False

    def _validate_transport_compatibility(self) -> None:
        """Fail fast when the provider cannot deliver to the configured queue transport.

        The declared transport type is resolved rather than the transport itself, so the check
        holds on deployments whose pipeline transport class is not the one consuming the queue.

        Unlike the two topology guards below, an absent ``schedule`` block does not skip the check:
        the pairing is undeliverable whoever supplied the provider, so a caller that constructed
        the manager with backends of its own is told the same thing — under the provider's class
        name, since no configured name exists to quote.

        :raises AKConfigError: If the pairing cannot deliver a trigger.
        """
        supported_transports = type(self._provider).supported_transports
        if supported_transports is None:
            return
        transport_type = QueueTransportFactory.resolve_type()
        if transport_type in supported_transports:
            return
        schedule_config = AKConfig.get().schedule
        provider_type = schedule_config.provider.type if schedule_config is not None else type(self._provider).__name__
        raise AKConfigError(
            f"schedule provider '{provider_type}' delivers to {sorted(supported_transports)} transports, "
            f"but the configured queue transport is '{transport_type}'"
        )

    def _validate_local_provider_topology(self) -> None:
        """Fail fast when the local provider is configured outside a single process.

        Its timers are a heap in one process's scheduler thread, so only threads of that process
        can amend them — and the ``in_memory`` store it pairs with holds records the same way. The
        ``in_memory`` transport is what makes a deployment single-process (``RESTGateway`` runs the
        agent runner as a thread only then, and ``AgentRunner.run`` refuses that transport), so on
        a broker transport the management routes and the scheduler thread sit in different
        processes: a cancellation there would report success while the runner kept firing, and a
        listing would not see the runner's tasks at all. Delivery still works, which is why
        :meth:`_validate_transport_compatibility` passes the pairing.

        :raises AKConfigError: If the local provider is paired with a broker transport or a
                               store other than ``in_memory``.
        """
        schedule_config = AKConfig.get().schedule
        # No block means nothing was configured to validate: the only path here is a caller that
        # constructed the manager with backends of its own, which :meth:`get` never does.
        if schedule_config is None or schedule_config.provider.type.lower() != "local":
            return
        transport_type = QueueTransportFactory.resolve_type()
        store_type = schedule_config.store.type.lower()
        if transport_type == "in_memory" and store_type == "in_memory":
            return
        raise AKConfigError(
            f"schedule provider 'local' is single-process only: it requires the 'in_memory' queue transport and the "
            f"'in_memory' store, but the configured transport is '{transport_type}' and the store is '{store_type}'"
        )

    def _validate_store_topology(self) -> None:
        """Fail fast when the in-memory store is configured outside a single process.

        Its records are a dict in one process's memory. A durable provider fires triggers into the
        queue whatever process created them, so on a broker transport the creation paths (chat
        interception and the ``create_schedule`` tool, both in the agent-runner process) and the
        management routes (the RESTGateway process) would each hold their own set of records: a
        listing would not see what the runner created, and an amendment would report success
        against a record the firing process never had. Firing itself is unaffected, which is why
        this is a separate guard from the two above it.

        :raises AKConfigError: If the ``in_memory`` store is paired with a broker transport.
        """
        schedule_config = AKConfig.get().schedule
        if schedule_config is None or schedule_config.store.type.lower() != "in_memory":
            return
        transport_type = QueueTransportFactory.resolve_type()
        if transport_type == "in_memory":
            return
        raise AKConfigError(
            f"schedule store 'in_memory' is single-process only: its records are reachable from one process, "
            f"but the configured queue transport is '{transport_type}'; use the 'redis', 'valkey' or 'dynamodb' store"
        )

    def _require_amendable_task(self, task_id: str, user_id: str | None) -> ScheduledTask:
        """Load a task that a mutation may still be applied to.

        :param task_id: Identifier of the task.
        :param user_id: When provided, the task's owner must match.
        :return: The task.
        :raises KeyError: If the task does not exist.
        :raises PermissionError: If user_id is provided and does not own the task.
        :raises ValueError: If the task is completed or cancelled.
        """
        task = self._store.get(task_id)
        if task is None:
            raise KeyError(f"Scheduled task {task_id} not found")
        self._check_ownership(task, user_id)
        if task.status in _TERMINAL_STATUSES:
            raise ValueError(f"Scheduled task {task_id} is {task.status.value} and can no longer be changed")
        return task

    @staticmethod
    def _check_ownership(task: ScheduledTask, user_id: str | None) -> None:
        """Enforce that a resolved user owns the task.

        :param task: The task being accessed.
        :param user_id: The resolved user, or None when the caller is unauthenticated.
        :raises PermissionError: If user_id is provided and does not own the task.
        """
        if user_id is not None and task.user_id != user_id:
            raise PermissionError(f"Scheduled task {task.task_id} is not owned by user {user_id}")

    @staticmethod
    def _apply_amendment(previous: ScheduledTask, amendment: dict[str, Any]) -> ScheduledTask:
        """Build the amended task from the previous record and the amendment.

        The occurrence rule is replaced as a unit: an amendment naming any of at/cron/timezone/
        session_mode rebuilds the whole spec from what that amendment carries, so an omitted field
        falls back to its default rather than to the stored value. An amendment naming none of them
        leaves the rule untouched, which is how a prompt-only or pause/resume amendment works for a
        caller holding this manager. The REST and agent-tool surfaces above never take that branch:
        both send the full amendable representation, so an amendment through them that names neither
        at nor cron fails the spec's one-of rule rather than keeping the stored rule.

        :param previous: The stored record being amended.
        :param amendment: The amendable fields.
        :return: The amended task (not yet persisted).
        :raises ValueError: If the amended spec, prompt or status is invalid.
        """
        spec_fields = {field: value for field, value in amendment.items() if field in _SPEC_AMENDABLE_FIELDS}
        # Built from the amendment alone, not merged over the stored spec: the occurrence rule is
        # replaced as a unit, so an omitted field falls back to its default rather than to the
        # stored value. Rebuilding also runs the spec's own structural validation on the result.
        spec = ScheduleSpec(**spec_fields) if spec_fields else previous.spec

        prompt = amendment.get("prompt", previous.prompt)
        if not prompt:
            raise ValueError("A scheduled task's prompt cannot be emptied")

        status = ScheduleManager._parse_amended_status(amendment["status"]) if "status" in amendment else previous.status
        return previous.model_copy(update={"spec": spec, "prompt": prompt, "status": status, "updated_at": utc_now_iso()})

    @staticmethod
    def _parse_amended_status(value: Any) -> ScheduleStatus:
        """Resolve an amendment's status value, rejecting the ones an amendment cannot set.

        :param value: The requested status.
        :return: The resolved status.
        :raises ValueError: If the value is not one an amendment may set.
        """
        allowed = [status.value for status in _AMENDABLE_STATUSES]
        if value not in allowed:
            raise ValueError(f"A scheduled task's status can only be amended to one of {allowed}: got '{value}'")
        return ScheduleStatus(value)

    @staticmethod
    def _build_trigger_body(task: ScheduledTask) -> str:
        """Freeze the JSON body every occurrence of the task delivers into the input queue.

        The occurrence placeholders are left for the provider to substitute. The body carries no
        schedule block: an occurrence must execute as a plain chat request, otherwise firing a
        schedule would register another one.

        :param task: The task the body belongs to.
        :return: The frozen trigger body as a JSON string.
        """
        reuses_session = task.spec.session_mode == "reuse"
        body = {
            "prompt": task.prompt,
            "agent": task.agent,
            # The occurrence runs as the owner: the runner publishes this principal for the run.
            "principal": task.principal,
            "session_id": task.session_id if reuses_session else f"ak-sched-{task.task_id}-{TOKEN_OCCURRENCE_TIME}",
            "scheduled_task_id": task.task_id,
            "request_id": TOKEN_REQUEST_ID,
            "scheduled_time": TOKEN_OCCURRENCE_TIME,
        }
        if task.surface is not None:
            # The occurrence is served the agents of the surface its task was created over. A task no
            # surface governs (a schedule tool's) keeps the body it always had, with no key at all.
            body["surface"] = task.surface
        return json.dumps(body)
