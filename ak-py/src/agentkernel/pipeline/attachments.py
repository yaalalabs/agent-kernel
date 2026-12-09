import logging

from ..core.chat_service import RequestBuilder
from ..core.config import AKConfig
from ..core.model import BaseRunRequest
from ..core.multimodal.storage import AttachmentStorageManager
from ..core.util.factory import AKConfigError
from .transport.base import QueueTransportFactory


class AttachmentOffloader:
    """Keeps a chat request's file bytes off the queue (#871, #959).

    A broker caps a message far below ``api.max_file_size`` (SQS at 1 MiB), so an edge that enqueues a client's chat
    body saves its base64 files and images to the attachment store first and queues only their ids
    (``AgentRequestAttachmentRef``), which ``MultimodalPreHook`` resolves in the agent runner. Links (``http://``,
    ``https://``, ``s3://``) and plain-text ``data:`` URIs carry no bytes of their own and travel inline.

    Every edge that enqueues a client's chat body uses it: the REST chat routes (``RequestHandler``), the AWS Lambda
    REST and WebSocket routers, and the ECS WebSocket chat route. On the ``in_memory`` transport the agent runs in
    the same process, so nothing is checked or saved.

    Two steps, because the REST route refuses before it writes anything (a thread's user message): ``refusal`` reads
    no store, and ``offload`` saves.
    """

    LINK_PREFIXES = ("http://", "https://", "s3://")
    MULTIMODAL_OFF_ERROR = (
        "This request carries file bytes, but multimodal support is disabled. On a queue transport files are saved to "
        "the attachment store first: set multimodal.enabled: true with storage_type redis or dynamodb."
    )

    def __init__(self, transport_type: str | None = None):
        """
        :param transport_type: The transport the request will cross; defaults to the configured one. An edge that
            always sends through one broker (the AWS routers send through SQS) names it.
        """
        self._config = AKConfig.get()
        self._transport_type = transport_type or QueueTransportFactory.resolve_type()

    def unshared_store_message(self) -> str:
        """The refusal for a store the agent runner cannot read.

        :return: The message, naming the store and the transport.
        """
        return (
            f"multimodal.storage_type '{self._config.multimodal.storage_type}' keeps files in the process that saved them, "
            f"but on the '{self._transport_type}' transport the agent runs in another one. Use redis or dynamodb to send files."
        )

    def warn_if_uploads_refused(self, log: logging.Logger) -> None:
        """Warn at startup, rather than fail, when file uploads on this transport would be refused.

        Text-only chats work with any store, so a store the runner cannot read refuses only file-bearing requests.

        :param log: The edge's logger.
        """
        if self._transport_type == "in_memory" or not self._config.multimodal.enabled:
            return
        try:
            if AttachmentStorageManager.store_is_shared():
                return
            message = self.unshared_store_message()
        except (AKConfigError, ImportError) as e:  # ImportError: the store's driver extra is missing
            message = str(e)
        log.warning(f"File uploads will be refused: {message}")

    def refusal(self, body: BaseRunRequest) -> str | None:
        """Why the request's files cannot cross the broker, decided without reading or writing any store.

        :param body: The chat request.
        :return: The refusal message, or None when the request may be enqueued.
        """
        if self._transport_type == "in_memory":
            return None
        attachments = [(f.name, f.file_data) for f in body.files or []] + [(i.name, i.image_data) for i in body.images or []]
        payloads: list[tuple[str, str]] = []
        for name, data in attachments:
            scheme = data[:8].lower()
            if not data or scheme.startswith(self.LINK_PREFIXES):
                continue
            if scheme.startswith("data:"):
                header, _, data = data.partition(",")
                if not header.lower().endswith(";base64"):
                    continue  # plain-text data: URI: small text that travels inline like a link (offload records it as a url)
            payloads.append((name, data))
        if not payloads:
            return None
        if not self._config.multimodal.enabled:
            return self.MULTIMODAL_OFF_ERROR
        try:
            if not AttachmentStorageManager.store_is_shared():
                return self.unshared_store_message()
        except (AKConfigError, ImportError) as e:  # the refusal the startup warning promised
            return str(e)
        max_size = self._config.api.max_file_size
        for name, payload in payloads:
            # Decoded size without decoding: 3 bytes per 4 base64 characters, minus the padding.
            size = len(payload) * 3 // 4 - payload[-2:].count("=")
            if size > max_size:
                return f"File {name} exceeds maximum size ({size / (1024 * 1024):.2f} MB)"
        return None

    def offload(self, body: BaseRunRequest) -> None:
        """Save the request's file bytes to the attachment store and rewrite the body to carry only their ids.

        Blocks on the store, so a caller on an event loop runs it in a thread. A deferred request's task keeps only
        the prompt, so its files are dropped rather than saved or queued.

        :param body: The chat request, mutated in place into its queue-ready form; its ``session_id`` is set.
        :raises ValueError: When the files cannot be queued (see ``refusal``), the requests cannot be built (a
            missing mime type), or the store refuses a file (one over its item limit).
        """
        if self._transport_type == "in_memory" or not (body.files or body.images):
            return
        message = self.refusal(body)
        if message is not None:
            raise ValueError(message)
        if not self._config.multimodal.enabled:
            return  # no byte-carrying file is left: links travel as they are
        if body.schedule is not None:
            body.files = None
            body.images = None
            return
        requests = RequestBuilder.from_base_request_sync(body)
        requests, _ = AttachmentStorageManager.offload(
            body.session_id,
            requests,
            attachments_disabled_error=self.MULTIMODAL_OFF_ERROR,
            session_cache_error=self.unshared_store_message(),
            # Unlike a thread, nothing here needs old files kept; the headroom keeps this request's own.
            max_attachments=self._config.multimodal.max_attachments + len(requests),
        )
        body.requests = requests
        body.files = None
        body.images = None
