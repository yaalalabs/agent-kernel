"""
Client-library-agnostic implementation shared by the Redis and Valkey drivers.

This module must not import ``redis`` or ``valkey``: concrete subclasses supply
the client library via ``_from_url``, ``_error_class``, and ``_backend_name``.
"""

from __future__ import annotations

import math
import time
from abc import abstractmethod
from typing import Any
from urllib.parse import urlsplit

from .base import BaseDriver


class _RedisLikeDriver(BaseDriver):
    """
    Shared connection lifecycle and generic command surface for Redis-compatible
    backends (the ``valkey`` client is a fork of ``redis-py`` with an identical API).

    The driver owns lazy connect (3 attempts, 2-second delay), a ping health-check
    with automatic reconnect on every ``client`` access, and TTL plumbing. Key
    schemas and serialization stay in the consuming stores. ``client`` is a public
    part of the driver contract for consumers whose data operations exceed the
    generic surface.
    """

    _UNPARSEABLE_LOCATION = "<unparseable connection URL>"

    # Longest single BLPOP; assumes the client's socket read deadline is longer than this.
    _BLPOP_SLICE_SECONDS = 1.0

    # subclasses set these
    _backend_name: str = "RedisLike"
    _error_class: type[BaseException] = Exception

    def __init__(self, url: str, prefix: str = "", ttl: int = 0, decode_responses: bool = False):
        """
        Initialize the driver. Constructor arguments are trusted; config reading and
        validation happen in the stores.

        :param url: Connection URL.
        :param prefix: Key prefix applied by :meth:`key` and prefix-scoped scans.
        :param ttl: TTL in seconds applied by :meth:`set` and :meth:`expire` (0 disables).
        :param decode_responses: Whether the client decodes responses to strings.
        """
        super().__init__(f"ak.core.util.driver.{self._backend_name.lower()}")
        self._url = url
        self._prefix = prefix
        self._ttl = int(ttl)
        self._decode_responses = decode_responses
        self._client = None

    @abstractmethod
    def _from_url(self, url: str, **kwargs):
        """Create a client from a URL using the concrete backend's library."""

    @property
    def client(self):
        """
        Returns the client instance, connecting lazily on first use.

        An established client is pinged on every access and reconnected if the ping
        fails with the backend's error class; a ping failure outside that scope
        propagates to the caller.
        """
        client = self._client
        if client is None:
            self._ensure_connected(expected=None)
        else:
            try:
                client.ping()
                self._log.debug("%s client is alive", self._backend_name)
            except self._error_class:
                self._log.warning("%s client is not alive, reconnecting", self._backend_name)
                self._ensure_connected(expected=client)
        return self._client

    @property
    def ttl(self) -> int:
        """Returns the configured TTL in seconds (0 = disabled)."""
        return self._ttl

    def _ensure_connected(self, expected) -> None:
        """
        Connect while holding the lock, re-verifying that ``self._client`` is still
        ``expected`` (``None`` on first use; the exact object whose ping failed on
        reconnect). If another thread already replaced it, skip — concurrent first
        use or concurrent failed pings produce exactly one connect.
        """
        with self._lock:
            if self._client is not expected:
                return
            self._connect()

    def _connect(self) -> None:
        """Connects using the configured URL, with retries on the backend's error class."""

        def connect():
            self._log.debug("Connecting to %s at %s", self._backend_name, self._location(self._url))
            client = self._from_url(self._url, decode_responses=self._decode_responses, socket_connect_timeout=5)
            client.ping()
            return client

        self._client = self._connect_with_retries(connect, self._error_class)

    @staticmethod
    def _location(url: str) -> str:
        """
        Returns where a connection URL points, for a log line: the URL without its user, password and query.

        A URL may carry the password (``redis://user:password@host``, or ``?password=`` on a socket URL), and
        the client is handed the URL as configured, so only what is logged leaves them out. A value that does
        not parse as a URL with a scheme and a host is never echoed: it fails on the first connection attempt,
        so the log line would be its only trace, and it may be a credential-bearing URL with a typo in it.

        :param url: The connection URL as configured.
        :return: The scheme, host, port and path, or a fixed placeholder when the value has no scheme or no
            host (a ``unix://`` socket URL has a path in place of a host).
        """
        try:
            parts = urlsplit(url)
            host = parts.netloc.rpartition("@")[2]
        except ValueError:
            return _RedisLikeDriver._UNPARSEABLE_LOCATION
        if not parts.scheme or (not host and not (parts.scheme == "unix" and parts.path)):
            return _RedisLikeDriver._UNPARSEABLE_LOCATION
        return f"{parts.scheme}://{host}{parts.path}"

    def key(self, suffix: str) -> str:
        """
        Composes a full key from the configured prefix and the given suffix.

        :param suffix: The key suffix (the store's key schema).
        :return: ``f"{prefix}{suffix}"``.
        """
        return f"{self._prefix}{suffix}"

    # ------------------------------------------------------------------ strings
    def set(self, key: str, value: Any, nx: bool = False) -> bool:
        """
        SET a key, applying ``ex=ttl`` atomically when a TTL is configured.

        :param key: The key to set.
        :param value: The value to store.
        :param nx: When True, only set if the key does not exist (conditional create).
        :return: Whether the SET was applied.
        """
        self._log.debug(f"SET {key} nx={nx}")
        kwargs: dict = {}
        if self._ttl > 0:
            kwargs["ex"] = self._ttl
        if nx:
            kwargs["nx"] = True
        return bool(self.client.set(key, value, **kwargs))

    # GET, compare, SET in one script, so no other client's write lands between the compare and the SET.
    _SET_IF_EQUAL = "if redis.call('GET', KEYS[1]) == ARGV[1] then redis.call('SET', KEYS[1], ARGV[2]) return 1 end return 0"

    def set_if_equal(self, key: str, expected: Any, value: Any) -> bool:
        """
        SET a key only if it holds ``expected``: a compare-and-swap. A missing key is no match. Applies no TTL.

        :param key: The key to set.
        :param expected: The value the key must hold.
        :param value: The value to store.
        :return: Whether the SET was applied.
        """
        self._log.debug(f"SET {key} if equal")
        return bool(self.client.eval(self._SET_IF_EQUAL, 1, key, expected, value))

    def set_with_expiry(self, key: str, value: Any, ttl: float) -> None:
        """
        SET a key with an expiry of its own, in one command (``SET ... PX``), ignoring the configured TTL.

        For a value whose lifetime is its own rather than the store's, such as a credential that expires with
        its token. One command, not SET followed by ``expire_in``: anything that interrupted the pair would
        leave the value alive forever. The expiry is sent in milliseconds, so a fractional lifetime is kept.

        :param key: The key to set.
        :param value: The value to store.
        :param ttl: Seconds until the key expires; fractions are kept, and anything above zero lasts at least 1 ms.
        :raises ValueError: If ``ttl`` is not positive. A plain SET would keep forever a value meant to expire.
        """
        if ttl <= 0:
            raise ValueError(f"set_with_expiry needs a positive ttl; got {ttl}")
        milliseconds = math.ceil(ttl * 1000)  # at least 1 for any positive ttl
        self._log.debug(f"SET {key} PX {milliseconds}")
        self.client.set(key, value, px=milliseconds)

    def get(self, key: str) -> Any:
        """
        GET a key's value (raw bytes unless ``decode_responses`` is set).

        :param key: The key to read.
        :return: The stored value, or None if the key does not exist.
        """
        self._log.debug(f"GET {key}")
        return self.client.get(key)

    def incr(self, key: str) -> int:
        """
        INCR a counter key, applying the configured TTL on the first increment.

        The TTL is applied when the counter is created (result == 1) so the whole counter
        expires a fixed time after it started, rather than being extended by every increment.

        :param key: The counter key.
        :return: The counter's new value.
        """
        self._log.debug(f"INCR {key}")
        value = int(self.client.incr(key))
        if value == 1:
            self.expire(key)
        return value

    def delete(self, *keys: str) -> None:
        """
        DEL one or more keys.

        :param keys: The keys to delete.
        """
        self._log.debug(f"DEL {keys}")
        self.client.delete(*keys)

    def getdel(self, key: str) -> Any:
        """
        GETDEL a key: read and delete it in one command.

        :param key: The key.
        :return: The value it held, or None if it did not exist.
        """
        self._log.debug(f"GETDEL {key}")
        return self.client.getdel(key)

    def exists(self, key: str) -> bool:
        """
        Checks whether a key exists. Errors propagate to the caller.

        :param key: The key to check.
        :return: True if the key exists, False otherwise.
        """
        return bool(self.client.exists(key))

    # ------------------------------------------------------------------- hashes
    def hset(self, key: str, field: str, value: Any) -> None:
        """
        Sets a field in the hash stored at the given key.

        :param key: The hash key.
        :param field: The field to set.
        :param value: The value to set for the field.
        """
        self._log.debug(f"HSET {key} field={field}")
        self.client.hset(name=key, key=field, value=value)

    def hget(self, key: str, field: str) -> bytes | None:
        """
        Retrieves a field from the hash stored at the given key.

        :param key: The hash key.
        :param field: The field to retrieve.
        :return: The value of the field, or None if the field does not exist.
        """
        self._log.debug(f"HGET {key} field={field}")
        return self.client.hget(name=key, key=field)

    def hkeys(self, key: str) -> list[str]:
        """
        Retrieves all field names in the hash stored at the given key.

        :param key: The hash key.
        :return: A list of field names, decoded to strings.
        """
        self._log.debug(f"HKEYS {key}")
        raw = self.client.hkeys(name=key)
        return [k.decode("utf-8") if isinstance(k, (bytes, bytearray)) else k for k in raw]

    def hdel(self, key: str, field: str) -> None:
        """
        Deletes a field from the hash stored at the given key.

        :param key: The hash key.
        :param field: The field to delete.
        """
        self._log.debug(f"HDEL {key} field={field}")
        self.client.hdel(key, field)

    def hgetall(self, key: str) -> dict[str, str]:
        """
        Retrieves all fields and values of the hash stored at the given key.

        :param key: The hash key.
        :return: A dict of field names to values, decoded to strings.
        """
        self._log.debug(f"HGETALL {key}")

        def _decoded(value: Any) -> str:
            return value.decode("utf-8") if isinstance(value, (bytes, bytearray)) else value

        return {_decoded(field): _decoded(value) for field, value in self.client.hgetall(name=key).items()}

    # -------------------------------------------------------------------- lists
    def rpush(self, key: str, value: Any) -> None:
        """
        Appends a value to the list stored at the given key.

        :param key: The list key.
        :param value: The value to append.
        """
        self._log.debug(f"RPUSH {key}")
        self.client.rpush(key, value)

    def rpush_with_expiry(self, key: str, value: Any, ttl: int) -> None:
        """
        Appends a value to the list stored at the given key and sets the key's TTL, atomically.

        Two commands in one pipeline rather than ``rpush`` followed by ``expire_in``: RPUSH on a
        missing key creates it with no expiry, so anything that interrupts the pair — a dropped
        connection, a failover, a killed process — would leave the key alive forever. Callers that
        create a key whose whole purpose is to expire need the pair to be indivisible.

        :param key: The list key.
        :param value: The value to append.
        :param ttl: TTL in seconds; a non-positive value falls back to a plain append, since a
            raw ``EXPIRE key 0`` would delete the key.
        """
        if ttl <= 0:
            return self.rpush(key, value)
        self._log.debug(f"RPUSH {key} + EXPIRE {ttl}")
        pipeline = self.client.pipeline()
        pipeline.rpush(key, value)
        pipeline.expire(name=key, time=ttl)
        pipeline.execute()

    def lpop(self, key: str) -> str | None:
        """
        Removes and returns the first element of the list, decoded to a string.

        :param key: The list key.
        :return: The popped element, or None if the list is empty.
        """
        self._log.debug(f"LPOP {key}")
        item = self.client.lpop(key)
        if item is None:
            return None
        return item.decode() if isinstance(item, (bytes, bytearray)) else item

    def blpop(self, key: str, timeout: float) -> str | None:
        """
        Removes and returns the first element of the list, blocking until one arrives.

        The wait is issued as consecutive BLPOPs of at most ``_BLPOP_SLICE_SECONDS`` each rather
        than one block for the whole timeout. A single long block outlives the client's socket read
        deadline, and the expiry then surfaces as the client's timeout error instead of None. The budget is a
        monotonic deadline, so time spent inside each command counts against it.

        :param key: The list key.
        :param timeout: Maximum seconds to block. Clamped above zero, because redis reads a
            timeout of 0 as "block forever", which would hang the caller past any budget.
        :return: The popped element, or None if the timeout expired first.
        """
        self._log.debug(f"BLPOP {key} within {timeout} s")
        client = self.client
        deadline = time.monotonic() + max(timeout, 0.001)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            item = client.blpop([key], timeout=min(remaining, self._BLPOP_SLICE_SECONDS))
            if item is not None:
                value = item[1]
                return value.decode() if isinstance(value, (bytes, bytearray)) else value

    def llen(self, key: str) -> int:
        """
        Returns the length of the list stored at the given key.

        :param key: The list key.
        :return: The number of elements in the list.
        """
        return self.client.llen(key)

    def lrem(self, key: str, count: int, value: Any) -> None:
        """
        Removes occurrences of a value from the list stored at the given key.

        :param key: The list key.
        :param count: The number of occurrences to remove (0 = all).
        :param value: The value to remove.
        """
        self._log.debug(f"LREM {key} count={count}")
        self.client.lrem(key, count, value)

    def lrange(self, key: str, start: int, end: int) -> list:
        """
        Returns a range of elements from the list stored at the given key, raw
        (consumers decode/deserialize themselves).

        :param key: The list key.
        :param start: Zero-based start index.
        :param end: Zero-based end index (inclusive).
        :return: The list elements in the range.
        """
        self._log.debug(f"LRANGE {key} {start} {end}")
        return self.client.lrange(key, start, end)

    # --------------------------------------------------------------------- sets
    def sadd(self, key: str, member: Any) -> None:
        """
        Adds a member to the set stored at the given key.

        :param key: The set key.
        :param member: The member to add.
        """
        self._log.debug(f"SADD {key}")
        self.client.sadd(key, member)

    def srem(self, key: str, member: Any) -> None:
        """
        Removes a member from the set stored at the given key. Removing an absent
        member is not an error.

        :param key: The set key.
        :param member: The member to remove.
        """
        self._log.debug(f"SREM {key}")
        self.client.srem(key, member)

    def smembers(self, key: str) -> set[str]:
        """
        Returns all members of the set stored at the given key, decoded to strings.

        :param key: The set key.
        :return: The set members.
        """
        self._log.debug(f"SMEMBERS {key}")
        return {m.decode() if isinstance(m, (bytes, bytearray)) else m for m in self.client.smembers(key)}

    # ------------------------------------------------------------ key iteration
    def scan_keys(self, match_suffix: str) -> list[str]:
        """
        Scans for keys matching the configured prefix plus the given suffix pattern.

        :param match_suffix: Pattern appended to the prefix (e.g. ``"*:meta"``).
        :return: Matching key names, decoded to strings.
        """
        pattern = f"{self._prefix}{match_suffix}"
        self._log.debug(f"SCAN match={pattern}")
        return [k.decode() if isinstance(k, (bytes, bytearray)) else k for k in self.client.scan_iter(match=pattern)]

    # -------------------------------------------------------------- maintenance
    def expire(self, key: str) -> None:
        """
        Applies the configured TTL to the given key. No-op when ``ttl <= 0`` — a
        raw ``EXPIRE key 0`` would delete the key.

        :param key: The key to set the TTL for.
        """
        self.expire_in(key, self._ttl)

    def expire_in(self, key: str, ttl: int) -> None:
        """
        Applies an explicit TTL to the given key, ignoring the configured one.

        For state whose lifetime is its own, not the store's: the response store's chunk
        close-marker must die in minutes even where records are kept for a week, and must still
        expire where the configured TTL is 0 (keep forever). No-op when ``ttl <= 0``, since a
        raw ``EXPIRE key 0`` would delete the key.

        :param key: The key to set the TTL for.
        :param ttl: TTL in seconds.
        """
        if ttl > 0:
            self._log.debug(f"EXPIRE {key} {ttl}")
            self.client.expire(name=key, time=ttl)

    def clear_prefix(self) -> None:
        """Deletes all keys matching the configured prefix pattern."""
        pattern = f"{self._prefix}*"
        keys = list(self.client.scan_iter(match=pattern, count=1000))
        if keys:
            self.client.delete(*keys)
