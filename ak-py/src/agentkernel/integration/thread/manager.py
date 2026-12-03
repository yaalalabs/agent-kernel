"""
ConversationThreadManager — service façade for Conversation Thread Support.

Owns thread lifecycle (create/load/append/history) and, when multimodal is
enabled, saving attachment bytes into the existing AttachmentStore before the
agent runs. A single shared instance is used by ChatService and ThreadRouter.
"""

import logging
from threading import RLock
from typing import TYPE_CHECKING, Optional

from ...core.config import AKConfig
from ...core.model import AgentRequest
from ...core.multimodal.storage import AttachmentStorageManager
from ...core.util.pagination import clamp_limit, decode_cursor, encode_cursor
from ...core.util.payload import JSONPayload
from .model import MessagePage, Thread, ThreadAttachment, ThreadMessage, ThreadPage
from .naming import ThreadNamingStrategy, accepts_attribution, naming_attribution
from .store import ThreadStore, ThreadStoreBuilder

if TYPE_CHECKING:  # pragma: no cover
    from ...cost.model import Attribution


# Pagination defaults for message/thread listings (the cap lives in core.util.pagination).
DEFAULT_MESSAGE_PAGE_SIZE = 50
DEFAULT_THREAD_PAGE_SIZE = 50


class ConversationThreadManager:
    """
    Service façade owning thread lifecycle and thread-mode attachment storage.
    """

    _instance: Optional["ConversationThreadManager"] = None
    _naming_strategy: ThreadNamingStrategy | None = None
    _lock: RLock = RLock()
    _log = logging.getLogger("ak.thread.manager")

    def __init__(self, store: ThreadStore, naming_strategy: ThreadNamingStrategy | None = None):
        """
        Initializes a ConversationThreadManager instance.
        :param store: The ThreadStore backend to persist threads in.
        :param naming_strategy: Strategy that names auto-created threads; the
                                built-in LLM-based default when omitted.
        """
        self._store = store
        self._naming = naming_strategy or ThreadNamingStrategy()

    @classmethod
    def get(cls) -> Optional["ConversationThreadManager"]:
        """
        Return the shared ConversationThreadManager instance, or None when
        Conversation Thread Support is not configured (no 'thread' block).
        Callers use the None check as the feature-enabled check.
        :return: The shared instance, or None if the feature is disabled.
        """
        if AKConfig.get().thread is None:
            return None
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(store=ThreadStoreBuilder.build(), naming_strategy=cls._naming_strategy)
            return cls._instance

    @classmethod
    def set_naming_strategy(cls, strategy: ThreadNamingStrategy) -> None:
        """
        Register a user-supplied ThreadNamingStrategy that names auto-created
        threads instead of the built-in default. Call once at startup; also
        applied to an already-built shared instance.
        :param strategy: The strategy to use for auto-generated thread names.
        """
        with cls._lock:
            cls._naming_strategy = strategy
            if cls._instance is not None:
                cls._instance._naming = strategy

    @classmethod
    def reset(cls) -> None:
        """
        Drop the shared instance and any registered naming strategy so the next
        get() rebuilds from config. Intended for testing.
        """
        with cls._lock:
            cls._instance = None
            cls._naming_strategy = None

    def get_or_create_thread(
        self,
        session_id: str,
        user_id: str,
        group_id: str | None = None,
        name: str | None = None,
        first_prompt: str | None = None,
        attribution: "Attribution | None" = None,
    ) -> Thread:
        """
        Load the thread for a session_id, creating it on the session's first request.
        group_id is applied only at creation and ignored for existing threads. name
        applies on any request: at creation it is used verbatim, and on an existing
        thread it renames it; either way an explicitly supplied name locks the name
        against automatic naming. A blank name is ignored. An existing thread is one
        user's conversation: a request from another user neither loads nor renames it.
        :param session_id: Unique identifier for the thread (same as the session id).
        :param user_id: Owning user id, stored at creation and matched on every later request.
        :param group_id: Optional group/project scope, fixed at creation.
        :param name: Optional display name; when given it sets/renames the thread
                     name and locks it, otherwise the naming strategy derives one
                     from first_prompt at creation.
        :param first_prompt: The prompt of the creating request, used by the naming strategy.
        :param attribution: Who the naming call is billed to, with a cost block. Passed to a strategy whose
                            generate_name accepts it, and to _complete through the naming context otherwise.
        :return: The existing (possibly renamed) or newly created thread.
        :raises PermissionError: If the thread exists and user_id does not own it.
        """
        name = (name or "").strip() or None
        thread = self._store.load_metadata(session_id)
        if thread is not None:
            if thread.user_id != user_id:
                raise PermissionError(f"Thread {session_id} is not owned by user {user_id}")
            # Skip the store write when the resent name is already in place and locked.
            if name is not None and (name != thread.name or not thread.name_locked):
                self._log.info(f"Renaming thread for session {session_id}")
                return self._store.update_name(session_id, name)
            return thread
        thread = Thread(
            session_id=session_id,
            user_id=user_id,
            group_id=group_id,
            name=name or self._generate_name(first_prompt or "", attribution),
            name_locked=name is not None,
        )
        self._log.info(f"Creating thread for session {session_id} (user {user_id})")
        return self._store.create(thread)

    def _generate_name(self, first_prompt: str, attribution: "Attribution | None") -> str:
        token = naming_attribution.set(attribution)  # reaches _complete from an override that does not take attribution
        try:
            if attribution is not None and accepts_attribution(type(self._naming).generate_name):
                return self._naming.generate_name(first_prompt, attribution=attribution)
            return self._naming.generate_name(first_prompt)
        finally:
            naming_attribution.reset(token)

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str | JSONPayload,
        attachments: list[ThreadAttachment] | None = None,
        media_type: str | None = None,
    ) -> ThreadMessage:
        """
        Append a message to the thread for a session_id.
        :param session_id: Unique identifier for the thread.
        :param role: Message role — "user" or "assistant".
        :param content: Message text content, or the payload object when media_type is set.
        :param attachments: Optional attachment references for the message.
        :param media_type: The payload's format when the turn carried one; None for text.
        :return: The appended message.
        """
        message = ThreadMessage(role=role, content=content, media_type=media_type, attachments=attachments or [])
        self._store.append_message(session_id, message)
        return message

    def store_attachments(self, session_id: str, requests: list[AgentRequest]) -> tuple[list[AgentRequest], list[ThreadAttachment]]:
        """
        Save each image/file request into the multimodal AttachmentStore and return the
        rebuilt request list plus one ThreadAttachment per attachment the turn carried.

        Every attachment gets a store record and an attachment_id; AttachmentSource decides
        what that record holds and whether the request survives:

        - **Base64 data** is saved as bytes and the request is replaced, in place, by an
          AgentRequestAttachmentRef. Passing the id in-band is how MultimodalPreHook later
          finds the attachment, and no raw bytes travel past storage.
        - **A remote reference** is saved as a url and the request travels on untouched. It
          must not become a ref: MultimodalPreHook strips every ref before the agent runs,
          so a remote attachment turned into one would reach the agent as nothing at all.
          The adapter resolves it instead.

        Descriptions are not generated here; that stays in MultimodalPreHook.

        :param session_id: Session identifier used for attachment isolation.
        :param requests: The incoming agent requests to scan for attachments.
        :return: A tuple of (rebuilt requests, ThreadAttachment references).
        :raises ValueError: If the requests carry attachments while multimodal is disabled, or
                            while multimodal.storage_type is session_cache (storing one needs a
                            shared store). A turn with no attachments is never rejected.
        """
        rebuilt, stored = AttachmentStorageManager.offload(
            session_id,
            requests,
            attachments_disabled_error=(
                "Attachments are not supported when thread support is enabled without multimodal support — "
                "set multimodal.enabled: true in config.yaml to accept images and files"
            ),
            # session_cache runs outside the session context here, so its writes land in a
            # session copy that distributed session stores never persist — silent loss.
            session_cache_error=(
                "multimodal.storage_type 'session_cache' is not supported when thread support is enabled — "
                "use a shared attachment store (in_memory, redis, or dynamodb) in config.yaml"
            ),
        )
        references = [ThreadAttachment(attachment_id=a.attachment_id, name=a.name, mime_type=a.mime_type) for a in stored]
        return rebuilt, references

    def get_thread(self, session_id: str, user_id: str | None = None) -> Thread | None:
        """
        Load a thread's metadata by session_id, optionally enforcing ownership.
        Messages are fetched separately and paginated via get_messages.
        :param session_id: Unique identifier for the thread.
        :param user_id: When provided (the caller's principal subject), the thread's
                        owner must match or a PermissionError is raised.
        :return: The thread metadata, or None if it does not exist.
        :raises PermissionError: If user_id is provided and does not own the thread.
        """
        thread = self._store.load_metadata(session_id)
        if thread is None:
            return None
        if user_id is not None and thread.user_id != user_id:
            raise PermissionError(f"Thread {session_id} is not owned by user {user_id}")
        return thread

    def get_messages(self, session_id: str, limit: int | None = None, cursor: str | None = None) -> MessagePage:
        """
        Return a page of a thread's messages in chronological order.
        :param session_id: Unique identifier for the thread.
        :param limit: Maximum number of messages (clamped to [1, core.util.pagination.MAX_PAGE_SIZE]).
        :param cursor: Opaque cursor from a previous page's next_cursor.
        :return: A MessagePage with the messages and the next opaque cursor.
        :raises ValueError: If the cursor is malformed.
        """
        offset = decode_cursor(cursor)
        page_size = clamp_limit(limit, DEFAULT_MESSAGE_PAGE_SIZE)
        messages, next_offset = self._store.get_messages(session_id, limit=page_size, offset=offset)
        return MessagePage(messages=messages, next_cursor=encode_cursor(next_offset))

    def list_threads(
        self,
        user_id: str | None = None,
        group_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> ThreadPage:
        """
        List threads filtered by user_id and/or group_id (metadata only), paginated.
        :param user_id: Filter by owning user id.
        :param group_id: Filter by group id.
        :param limit: Maximum number of threads (clamped to [1, core.util.pagination.MAX_PAGE_SIZE]).
        :param cursor: Opaque cursor from a previous page's next_cursor.
        :return: A ThreadPage with the threads and the next opaque cursor.
        :raises ValueError: If the cursor is malformed.
        """
        offset = decode_cursor(cursor)
        page_size = clamp_limit(limit, DEFAULT_THREAD_PAGE_SIZE)
        threads, next_offset = self._store.list_threads(user_id=user_id, group_id=group_id, limit=page_size, offset=offset)
        return ThreadPage(threads=threads, next_cursor=encode_cursor(next_offset))
