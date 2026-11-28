from unittest.mock import MagicMock

import pytest

from agentkernel.core.util.factory import AKConfigError
from agentkernel.pipeline.chunk_delivery import ChunkDelivery


def _store(streams=True):
    store = MagicMock()
    store.supports_chunk_streaming.return_value = streams
    return store


class TestStoreChunk:
    def test_adds_the_chunk_under_the_request_id(self):
        store = _store()

        ChunkDelivery.store_chunk("req-1", {"delta": "tok", "done": False}, lambda: store)

        store.add_chunk.assert_called_once_with("req-1", {"delta": "tok", "done": False})

    @pytest.mark.parametrize("request_id", [None, ""])
    def test_a_missing_request_id_raises_before_the_store_is_resolved(self, request_id):
        get_store = MagicMock()

        with pytest.raises(ValueError, match="request_id is required"):
            ChunkDelivery.store_chunk(request_id, {}, get_store)

        get_store.assert_not_called()

    def test_a_store_that_cannot_stream_raises_a_config_error_and_writes_nothing(self):
        store = _store(streams=False)

        with pytest.raises(AKConfigError, match="chunk-streaming response store"):
            ChunkDelivery.store_chunk("req-1", {}, lambda: store)

        store.add_chunk.assert_not_called()


class TestStoreErrorChunk:
    def test_writes_one_terminal_error_chunk_with_the_session(self):
        store = _store()

        ChunkDelivery.store_error_chunk(store, "req-1", "boom", "s1")

        store.add_chunk.assert_called_once_with("req-1", {"error": "boom", "done": True, "session_id": "s1"})

    @pytest.mark.parametrize("session_id", [None, ""])
    def test_leaves_the_session_out_when_there_is_none(self, session_id):
        store = _store()

        ChunkDelivery.store_error_chunk(store, "req-1", "boom", session_id)

        assert store.add_chunk.call_args.args == ("req-1", {"error": "boom", "done": True})
