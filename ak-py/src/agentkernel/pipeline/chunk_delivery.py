from collections.abc import Callable
from typing import Any

from ..core.model import StreamChunk
from ..core.util.factory import AKConfigError
from .response_store.base import ResponseStore


class ChunkDelivery:
    """Writing one stream chunk to the response store, for SSE and AG-UI delivery (#894).

    One definition shared by the pipeline ResponseHandler and the serverless (Lambda) ResponseHandler, the
    way IntegrationDelivery is shared for platform replies. It speaks plain values, not ``QueueMessage``,
    because Lambda hands its consumer raw SQS records. It holds no state.
    """

    @staticmethod
    def store_chunk(request_id: str | None, body: dict[str, Any], get_store: Callable[[], ResponseStore]) -> None:
        """Add one chunk to the response store, where the request handler's ``store.stream`` reads it.

        :param request_id: The request the chunk belongs to
        :param body: The chunk, as a StreamChunk dict
        :param get_store: Returns the response store; called only once ``request_id`` is known
        :raises ValueError: When ``request_id`` is missing, so the caller's queue retries the message
        :raises AKConfigError: When the store cannot stream chunks
        """
        if not request_id:
            raise ValueError("request_id is required in queue message attributes")
        store = get_store()
        if not store.supports_chunk_streaming():
            raise AKConfigError(
                "rest_sync + delta (SSE) and AG-UI delivery require a chunk-streaming response store (in_memory, redis, valkey, "
                "or a BYO store with the capability)"
            )
        store.add_chunk(request_id, body)

    @staticmethod
    def store_error_chunk(store: ResponseStore, request_id: str, error_text: str, session_id: str | None = None) -> None:
        """Add the terminal error chunk of a permanently failed request, so the caller's stream ends.

        :param store: A response store that can stream chunks (the caller checks)
        :param request_id: The request the chunk belongs to
        :param error_text: The error the stream ends with
        :param session_id: Added to the chunk when set
        """
        chunk = StreamChunk(error=error_text, done=True).model_dump(exclude_none=True)
        if session_id:
            chunk["session_id"] = session_id
        store.add_chunk(request_id, chunk)
