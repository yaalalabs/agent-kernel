"""Keeps the media socket's token out of the server's logs (experimental, see ``adapter.py``)."""

import logging
import re

from .adapter import MEDIA_PATH


class MediaTokenLogFilter(logging.Filter):
    """Masks the ``token`` and ``nonce`` of Attendee's media websocket URL in a log record.

    Attendee connects to ``/attendee/media/<session>?nonce=...&token=...``, and uvicorn logs a websocket's path with its query string
    when it accepts or refuses it. The token is bound to one join, but it is still a credential for that socket, so keep it out of the
    logs. The filter is explicit, not installed by the adapter: it changes a logger Agent Kernel does not own, which an application
    decides. Attach it before the server starts::

        logging.getLogger("uvicorn.error").addFilter(MediaTokenLogFilter())

    Attendee's own worker log prints the full URL too, and nothing here can filter that.
    """

    MEDIA_PREFIX = MEDIA_PATH.split("{", 1)[0]
    SECRET_PARAMETERS = re.compile(r"\b(token|nonce)=[^&\s\"']+")

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn's formatters unpack ``record.args``, so a tuple keeps its shape and only its strings are masked.
        if isinstance(record.args, tuple) and record.args:
            masked = tuple(self._mask(arg) if isinstance(arg, str) else arg for arg in record.args)
            if masked != record.args:
                record.args = masked
            if isinstance(record.msg, str):
                record.msg = self._mask(record.msg)
            return True
        message = record.getMessage()
        if self.MEDIA_PREFIX in message:
            masked_message = self._mask(message)
            if masked_message != message:
                record.msg, record.args = masked_message, ()
        return True

    def _mask(self, text: str) -> str:
        if self.MEDIA_PREFIX not in text:
            return text
        return self.SECRET_PARAMETERS.sub(r"\1=***", text)
