"""MediaTokenLogFilter: the media socket's token and nonce never reach a log line."""

import logging

from agentkernel.integration.attendee import MediaTokenLogFilter

URL = "/attendee/media/abc-defg-hij?nonce=n0nce&token=deadbeef"


def _record(message, *args):
    return logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, message, args or None, None)


def test_the_token_and_the_nonce_are_masked_in_a_record_with_arguments():
    # What uvicorn logs when it accepts a websocket: '%s - "WebSocket %s" [accepted]' with (client address, path with query).
    record = _record('%s - "WebSocket %s" [accepted]', "127.0.0.1:1", URL)

    assert MediaTokenLogFilter().filter(record) is True
    assert record.getMessage() == '127.0.0.1:1 - "WebSocket /attendee/media/abc-defg-hij?nonce=***&token=***" [accepted]'


def test_a_refused_socket_is_masked_too():
    record = _record('%s - "WebSocket %s" 403', "127.0.0.1:1", URL)

    MediaTokenLogFilter().filter(record)

    assert "deadbeef" not in record.getMessage() and "n0nce" not in record.getMessage()


def test_a_record_with_no_tuple_arguments_is_masked():
    record = _record(f'"WebSocket {URL}" [accepted]')

    MediaTokenLogFilter().filter(record)

    assert record.getMessage() == '"WebSocket /attendee/media/abc-defg-hij?nonce=***&token=***" [accepted]'


def test_the_argument_tuple_keeps_its_shape_so_uvicorns_formatter_still_works():
    from uvicorn.logging import AccessFormatter

    record = _record('%s - "%s %s HTTP/%s" %d', "10.0.0.1:5", "GET", URL, "1.1", 200)

    MediaTokenLogFilter().filter(record)
    line = AccessFormatter(fmt='%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False).format(record)

    assert len(record.args) == 5 and "deadbeef" not in line and "token=***" in line


def test_other_records_are_untouched_arguments_included():
    record = _record("connection rejected (%d %s)", 403, "Forbidden")

    MediaTokenLogFilter().filter(record)

    assert (record.getMessage(), record.args) == ("connection rejected (403 Forbidden)", (403, "Forbidden"))


def test_a_token_on_another_path_is_left_alone():
    record = _record('"GET /other?token=keep-me HTTP/1.1" 200')

    MediaTokenLogFilter().filter(record)

    assert "keep-me" in record.getMessage()
