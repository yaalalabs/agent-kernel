"""Unit tests for the shared database drivers in ``agentkernel.core.util.driver``."""

import decimal
import json
from unittest.mock import MagicMock

import pytest
import redis
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

from agentkernel.core.util.driver import base as driver_base
from agentkernel.core.util.driver import dynamodb as dynamodb_module
from agentkernel.core.util.driver import redis as redis_driver_module
from agentkernel.core.util.driver import s3 as s3_module
from agentkernel.core.util.driver.dynamodb import DynamoDBDriver
from agentkernel.core.util.driver.redis import RedisDriver
from agentkernel.core.util.driver.s3 import S3Driver


def _s3_error(code: str, operation: str = "GetObject") -> ClientError:
    """Build a real botocore ClientError carrying the given S3 error code."""
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


@pytest.fixture
def sleep_calls(monkeypatch):
    """Patch out the retry back-off sleeps, counting them."""
    calls = {"n": 0}

    def fake_sleep(*_):
        calls["n"] += 1

    monkeypatch.setattr(driver_base.time, "sleep", fake_sleep)
    return calls


def _driver(ttl: int = 0, prefix: str = "", client: MagicMock = None) -> RedisDriver:
    """Build a RedisDriver with an already-established mocked client."""
    driver = RedisDriver(url="redis://localhost:6379", prefix=prefix, ttl=ttl)
    driver._client = client if client is not None else MagicMock()
    return driver


class TestRetry:
    """Connection retry semantics (shared retry helper)."""

    def test_redis_connect_reraises_last_error_after_retries(self, sleep_calls, monkeypatch):
        calls = {"n": 0}

        def always_fail(*a, **k):
            calls["n"] += 1
            raise redis.ConnectionError("boom")

        monkeypatch.setattr(redis_driver_module.redis, "from_url", always_fail)
        driver = RedisDriver(url="redis://localhost:6379")
        with pytest.raises(redis.RedisError):
            _ = driver.client
        assert calls["n"] == 3
        assert sleep_calls["n"] == 2

    def test_redis_error_outside_scope_fails_fast(self, sleep_calls, monkeypatch):
        calls = {"n": 0}

        def bad_url(*a, **k):
            calls["n"] += 1
            raise ValueError("malformed URL")

        monkeypatch.setattr(redis_driver_module.redis, "from_url", bad_url)
        driver = RedisDriver(url="not-a-url")
        with pytest.raises(ValueError):
            _ = driver.client
        assert calls["n"] == 1
        assert sleep_calls["n"] == 0

    def test_s3_connect_reraises_last_error_after_retries(self, sleep_calls, monkeypatch):
        calls = {"n": 0}

        def always_fail(*a, **k):
            calls["n"] += 1
            raise RuntimeError("no credentials")

        monkeypatch.setattr(s3_module.boto3, "client", always_fail)
        driver = S3Driver(bucket="b")
        with pytest.raises(RuntimeError):
            _ = driver.client
        assert calls["n"] == 3
        assert sleep_calls["n"] == 2

    def test_s3_client_is_created_once_and_reused(self, monkeypatch):
        calls = {"n": 0}

        def make_client(*a, **k):
            calls["n"] += 1
            return MagicMock()

        monkeypatch.setattr(s3_module.boto3, "client", make_client)
        driver = S3Driver(bucket="b", region="eu-west-1")
        assert driver.client is driver.client
        assert calls["n"] == 1

    def test_dynamodb_connect_reraises_last_error_after_retries(self, sleep_calls, monkeypatch):
        calls = {"n": 0}

        def always_fail(*a, **k):
            calls["n"] += 1
            raise RuntimeError("no table")

        monkeypatch.setattr(dynamodb_module.boto3, "resource", always_fail)
        driver = DynamoDBDriver(table_name="t", partition_key="pk")
        with pytest.raises(RuntimeError):
            _ = driver.table
        assert calls["n"] == 3
        assert sleep_calls["n"] == 2


class TestDynamoDecimalCodec:
    """DynamoDB stores no floats and returns no ints; both halves of that are converted here."""

    def test_floats_become_decimals_recursively(self):
        from agentkernel.core.util.driver.dynamodb import DynamoDecimalCodec

        converted = DynamoDecimalCodec.to_dynamo({"price": 2.5, "nested": {"xs": [1.5, 2]}, "name": "x"})

        assert converted == {
            "price": decimal.Decimal("2.5"),
            "nested": {"xs": [decimal.Decimal("1.5"), 2]},
            "name": "x",
        }

    def test_decimal_uses_the_printed_form_not_the_binary_expansion(self):
        from agentkernel.core.util.driver.dynamodb import DynamoDecimalCodec

        assert DynamoDecimalCodec.to_dynamo({"price": 0.1})["price"] == decimal.Decimal("0.1")

    def test_bools_are_not_treated_as_numbers(self):
        from agentkernel.core.util.driver.dynamodb import DynamoDecimalCodec

        converted = DynamoDecimalCodec.to_dynamo({"active": True, "off": False})

        assert converted == {"active": True, "off": False}
        assert isinstance(converted["active"], bool)

    def test_decimals_come_back_as_int_or_float(self):
        from agentkernel.core.util.driver.dynamodb import DynamoDecimalCodec

        restored = DynamoDecimalCodec.from_dynamo({"count": decimal.Decimal("3"), "price": decimal.Decimal("2.5")})

        assert restored == {"count": 3, "price": 2.5}
        assert isinstance(restored["count"], int)
        assert isinstance(restored["price"], float)

    def test_round_trip_leaves_a_payload_json_serialisable(self):
        """The point of converting on read: no consumer ever meets a Decimal."""
        from agentkernel.core.util.driver.dynamodb import DynamoDecimalCodec

        payload = {"price": 250.0, "count": 3, "coords": [1.5, -2.25], "label": "x", "ok": True}

        restored = DynamoDecimalCodec.from_dynamo(DynamoDecimalCodec.to_dynamo(payload))

        assert restored == payload
        assert json.loads(json.dumps(restored)) == payload

    def test_from_dynamo_passes_none_through(self):
        from agentkernel.core.util.driver.dynamodb import DynamoDecimalCodec

        assert DynamoDecimalCodec.from_dynamo(None) is None


class TestConnectionLogging:
    """A connection URL may carry the password, and DEBUG logs are shipped and kept like any other."""

    def test_connecting_logs_the_host_and_never_the_credentials_in_the_url(self, monkeypatch, caplog):
        seen = {}

        def from_url(url, **kwargs):
            seen["url"] = url
            return MagicMock()

        monkeypatch.setattr(redis_driver_module.redis, "from_url", from_url)
        driver = RedisDriver(url="rediss://ak-user:s3cr3t-p4ss@cache.internal:6380/2")

        with caplog.at_level("DEBUG", logger="ak.core.util.driver.redis"):
            _ = driver.client

        assert seen["url"] == "rediss://ak-user:s3cr3t-p4ss@cache.internal:6380/2"  # the client still gets the URL as configured
        logged = " ".join(record.getMessage() for record in caplog.records)
        assert "cache.internal:6380" in logged
        assert "s3cr3t-p4ss" not in logged and "ak-user" not in logged

    @pytest.mark.parametrize(
        "url, expected",
        [
            ("redis://localhost:6379", "redis://localhost:6379"),
            ("redis://:only-a-password@localhost:6379/0", "redis://localhost:6379/0"),
            ("valkey://user:pw@[::1]:6379", "valkey://[::1]:6379"),
            ("unix:///var/run/redis.sock?password=pw", "unix:///var/run/redis.sock"),
        ],
    )
    def test_the_logged_location_drops_the_user_the_password_and_the_query(self, url, expected):
        assert RedisDriver._location(url) == expected

    @pytest.mark.parametrize(
        "url",
        [
            "not a url at all",
            "redis://user:s3cr3t-p4ss@[::1:6379",  # an unmatched bracket: does not parse
            "user:s3cr3t-p4ss@host:6379",  # no scheme: the user reads as one, the rest as a path
            "s3cr3t-p4ss@host:6379",
            "redis://",
        ],
    )
    def test_a_url_that_does_not_parse_is_logged_as_a_placeholder_never_echoed(self, url):
        """Such a URL fails on the first connection attempt, so the log line would be its only trace, password and all."""
        logged = RedisDriver._location(url)

        assert logged == "<unparseable connection URL>"
        assert "s3cr3t-p4ss" not in logged


class TestPingReconnect:
    """Health-check/reconnect on established Redis clients."""

    def test_failed_ping_reconnects(self, monkeypatch):
        stale = MagicMock()
        stale.ping.side_effect = redis.ConnectionError("gone")
        fresh = MagicMock()
        calls = {"n": 0}

        def from_url(*a, **k):
            calls["n"] += 1
            return fresh

        monkeypatch.setattr(redis_driver_module.redis, "from_url", from_url)
        driver = _driver(client=stale)
        assert driver.client is fresh
        assert calls["n"] == 1

    def test_healthy_ping_does_not_reconnect(self, monkeypatch):
        established = MagicMock()
        monkeypatch.setattr(redis_driver_module.redis, "from_url", MagicMock())
        driver = _driver(client=established)
        assert driver.client is established
        redis_driver_module.redis.from_url.assert_not_called()

    def test_ping_failure_outside_error_class_propagates(self, monkeypatch):
        broken = MagicMock()
        broken.ping.side_effect = TypeError("programming fault")
        from_url = MagicMock()
        monkeypatch.setattr(redis_driver_module.redis, "from_url", from_url)
        driver = _driver(client=broken)
        with pytest.raises(TypeError):
            _ = driver.client
        from_url.assert_not_called()

    def test_concurrent_failed_pings_connect_once(self, monkeypatch):
        stale = MagicMock()
        fresh = MagicMock()
        calls = {"n": 0}

        def from_url(*a, **k):
            calls["n"] += 1
            return fresh

        monkeypatch.setattr(redis_driver_module.redis, "from_url", from_url)
        driver = _driver(client=stale)
        # Two threads observed the same failed client; the first lock holder
        # reconnects, the second sees _client already replaced (identity compare
        # against the object whose ping failed) and skips.
        driver._ensure_connected(expected=stale)
        driver._ensure_connected(expected=stale)
        assert calls["n"] == 1
        assert driver._client is fresh

    def test_concurrent_first_use_connects_once(self, monkeypatch):
        fresh = MagicMock()
        calls = {"n": 0}

        def from_url(*a, **k):
            calls["n"] += 1
            return fresh

        monkeypatch.setattr(redis_driver_module.redis, "from_url", from_url)
        driver = RedisDriver(url="redis://localhost:6379")
        driver._ensure_connected(expected=None)
        driver._ensure_connected(expected=None)
        assert calls["n"] == 1


class TestRedisCommandSurface:
    """Command semantics of the shared Redis/Valkey surface."""

    def test_set_applies_ttl_only_when_positive(self):
        driver = _driver(ttl=60)
        driver.set("k", "v")
        driver._client.set.assert_called_once_with("k", "v", ex=60)

        driver = _driver(ttl=0)
        driver.set("k", "v")
        driver._client.set.assert_called_once_with("k", "v")

    def test_set_if_equal_runs_one_compare_and_swap_script(self):
        driver = _driver(ttl=60)
        driver._client.eval.return_value = 1
        assert driver.set_if_equal("k", b"old", b"new") is True
        script, numkeys, *args = driver._client.eval.call_args.args
        assert (numkeys, args) == (1, ["k", b"old", b"new"]) and "GET" in script and "SET" in script
        driver._client.eval.return_value = 0
        assert driver.set_if_equal("k", b"old", b"new") is False

    def test_getdel_reads_and_deletes_in_one_command(self):
        driver = _driver()
        driver._client.getdel.return_value = b"v"
        assert driver.getdel("k") == b"v"
        driver._client.getdel.assert_called_once_with("k")

    def test_set_nx_returns_whether_applied(self):
        driver = _driver(ttl=60)
        driver._client.set.return_value = True
        assert driver.set("k", "v", nx=True) is True
        driver._client.set.assert_called_once_with("k", "v", ex=60, nx=True)

        driver._client.set.return_value = None  # SET NX lost the race
        assert driver.set("k", "v", nx=True) is False

    def test_expire_uses_configured_ttl(self):
        driver = _driver(ttl=60)
        driver.expire("k")
        driver._client.expire.assert_called_once_with(name="k", time=60)

    def test_expire_is_noop_when_ttl_disabled(self):
        # A raw EXPIRE key 0 would delete the key, so ttl <= 0 must never reach the client.
        driver = _driver(ttl=0)
        driver.expire("k")
        driver._client.expire.assert_not_called()

    def test_expire_in_overrides_the_configured_ttl(self):
        """For state with a lifetime of its own — the response store's chunk close-marker.

        A configured ttl of 0 is the case that matters: "keep forever" must not mean forever here.
        """
        driver = _driver(ttl=0)
        driver.expire_in("k", 60)
        driver._client.expire.assert_called_once_with(name="k", time=60)

    def test_expire_in_is_noop_for_a_non_positive_ttl(self):
        driver = _driver(ttl=604800)
        driver.expire_in("k", 0)
        driver._client.expire.assert_not_called()

    def test_rpush_with_expiry_sends_both_commands_in_one_pipeline(self):
        """RPUSH creates a missing key with no expiry, so the pair must be indivisible.

        Anything that interrupts two separate round trips — a dropped connection, a failover, a
        killed process — would otherwise leave a key that was only ever meant to be short-lived
        alive forever.
        """
        driver = _driver(ttl=0)
        pipeline = driver._client.pipeline.return_value

        driver.rpush_with_expiry("k", "v", 60)

        driver._client.pipeline.assert_called_once_with()
        pipeline.rpush.assert_called_once_with("k", "v")
        pipeline.expire.assert_called_once_with(name="k", time=60)
        pipeline.execute.assert_called_once_with()
        driver._client.rpush.assert_not_called()

    def test_rpush_with_expiry_falls_back_to_a_plain_append_without_a_ttl(self):
        """A raw EXPIRE key 0 would delete the key the append just created."""
        driver = _driver(ttl=604800)
        driver.rpush_with_expiry("k", "v", 0)

        driver._client.rpush.assert_called_once_with("k", "v")
        driver._client.pipeline.assert_not_called()

    def test_set_with_expiry_sets_the_value_and_its_expiry_in_one_command(self):
        """SET then EXPIRE would leave a key that must expire alive forever if anything came between them.

        The expiry is in milliseconds, so a lifetime of a fraction of a second is kept rather than rounded to whole
        seconds, and it overrides the configured TTL.
        """
        driver = _driver(ttl=604800)

        driver.set_with_expiry("k", b"v", 1.2)

        driver._client.set.assert_called_once_with("k", b"v", px=1200)
        driver._client.expire.assert_not_called()

    def test_set_with_expiry_never_rounds_a_lifetime_down_to_nothing(self):
        driver = _driver()

        driver.set_with_expiry("k", b"v", 0.0001)

        driver._client.set.assert_called_once_with("k", b"v", px=1)

    @pytest.mark.parametrize("ttl", [0, -1.5])
    def test_set_with_expiry_refuses_a_lifetime_that_is_over(self, ttl):
        # Falling back to a plain SET would keep forever a value whose whole purpose is to expire.
        driver = _driver()

        with pytest.raises(ValueError, match="positive"):
            driver.set_with_expiry("k", b"v", ttl)

        driver._client.set.assert_not_called()

    def test_key_applies_prefix(self):
        driver = _driver(prefix="ak:test:")
        assert driver.key("s1:meta") == "ak:test:s1:meta"

    def test_clear_prefix_scans_and_deletes(self):
        driver = _driver(prefix="ak:test:")
        driver._client.scan_iter.return_value = [b"ak:test:a", b"ak:test:b"]
        driver.clear_prefix()
        driver._client.scan_iter.assert_called_once_with(match="ak:test:*", count=1000)
        driver._client.delete.assert_called_once_with(b"ak:test:a", b"ak:test:b")

    def test_smembers_and_scan_keys_decode_bytes(self):
        driver = _driver(prefix="ak:test:")
        driver._client.smembers.return_value = {b"s1", "s2"}
        assert driver.smembers("k") == {"s1", "s2"}
        driver._client.scan_iter.return_value = [b"ak:test:s1:meta"]
        assert driver.scan_keys("*:meta") == ["ak:test:s1:meta"]
        driver._client.scan_iter.assert_called_with(match="ak:test:*:meta")

    def test_lpop_decodes_bytes(self):
        driver = _driver()
        driver._client.lpop.return_value = b"a1"
        assert driver.lpop("k") == "a1"
        driver._client.lpop.return_value = None
        assert driver.lpop("k") is None

    def test_blpop_returns_the_value_and_decodes_bytes(self):
        """The client answers (key, value); callers want the value."""
        driver = _driver()
        driver._client.blpop.return_value = (b"k", b"a1")
        assert driver.blpop("k", timeout=5) == "a1"
        driver._client.blpop.return_value = ("k", "a1")
        assert driver.blpop("k", timeout=5) == "a1"

    def test_blpop_returns_none_on_timeout(self):
        driver = _driver()
        driver._client.blpop.return_value = None
        assert driver.blpop("k", timeout=0.5) is None

    def test_blpop_never_passes_a_zero_timeout(self):
        """Redis reads 0 as 'block forever', which would hang a worker past any budget."""
        driver = _driver()
        driver._client.blpop.return_value = None
        driver.blpop("k", timeout=0)
        assert driver._client.blpop.call_args.kwargs["timeout"] > 0

    def test_blpop_spends_a_long_timeout_in_short_slices(self, monkeypatch):
        """One long block outlives the client's socket read deadline (#1016)."""
        import agentkernel.core.util.driver.redis_like as mod

        now = [0.0]
        monkeypatch.setattr(mod.time, "monotonic", lambda: now[0])
        driver = _driver()
        waits = []

        def blpop(keys, timeout):
            waits.append(timeout)
            now[0] += timeout
            return None

        driver._client.blpop.side_effect = blpop
        assert driver.blpop("k", timeout=2.5) is None
        assert waits == [1.0, 1.0, 0.5]

    def test_blpop_counts_time_spent_inside_each_command(self, monkeypatch):
        """Command overhead is charged to the budget, so the wait cannot overrun it."""
        import agentkernel.core.util.driver.redis_like as mod

        now = [0.0]
        monkeypatch.setattr(mod.time, "monotonic", lambda: now[0])
        driver = _driver()

        def slow_blpop(keys, timeout):
            now[0] += 1.5
            return None

        driver._client.blpop.side_effect = slow_blpop
        assert driver.blpop("k", timeout=2.5) is None
        assert driver._client.blpop.call_count == 2

    def test_blpop_returns_as_soon_as_a_slice_yields_a_value(self):
        driver = _driver()
        driver._client.blpop.side_effect = [None, (b"k", b"a1")]
        assert driver.blpop("k", timeout=60) == "a1"
        assert driver._client.blpop.call_count == 2


class TestDynamoDBDriver:
    """Item-dict semantics of the shared DynamoDB driver."""

    def _driver(self, sort_key="sk", ttl=0) -> DynamoDBDriver:
        driver = DynamoDBDriver(table_name="t", partition_key="pk", sort_key=sort_key, ttl=ttl)
        driver._table = MagicMock()
        return driver

    def test_put_attaches_expiry_time_only_when_ttl_positive(self):
        driver = self._driver(ttl=60)
        driver.put({"pk": "p", "sk": "s"})
        item = driver._table.put_item.call_args.kwargs["Item"]
        assert item["expiry_time"] > 0

        driver = self._driver(ttl=0)
        driver.put({"pk": "p", "sk": "s"})
        item = driver._table.put_item.call_args.kwargs["Item"]
        assert "expiry_time" not in item

    def test_put_does_not_mutate_caller_dict(self):
        driver = self._driver(ttl=60)
        message = {"pk": "p", "sk": "s"}
        driver.put(message)
        assert "expiry_time" not in message

    def test_put_if_absent_writes_on_condition_that_no_item_has_the_key(self):
        driver = self._driver(sort_key=None, ttl=60)
        item = {"pk": "p", "value": b"x"}

        assert driver.put_if_absent(item) is True

        sent = driver._table.put_item.call_args.kwargs
        assert sent["ConditionExpression"] == Attr("pk").not_exists()
        assert sent["Item"]["expiry_time"] > 0
        assert "expiry_time" not in item

    def test_put_if_absent_is_false_when_an_item_has_the_key(self):
        driver = self._driver(sort_key=None)
        driver._table.put_item.side_effect = ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")

        assert driver.put_if_absent({"pk": "p"}) is False

    def test_put_if_absent_raises_any_other_error(self):
        driver = self._driver(sort_key=None)
        driver._table.put_item.side_effect = ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "PutItem")

        with pytest.raises(ClientError):
            driver.put_if_absent({"pk": "p"})

    def test_put_if_equal_writes_on_condition_that_the_attribute_still_holds_the_value(self):
        driver = self._driver(sort_key=None)

        assert driver.put_if_equal({"pk": "p", "value": b"new"}, "value", b"old") is True
        assert driver._table.put_item.call_args.kwargs["ConditionExpression"] == Attr("value").eq(b"old")

        driver._table.put_item.side_effect = ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
        assert driver.put_if_equal({"pk": "p", "value": b"new"}, "value", b"old") is False

    def test_delete_returns_the_old_item_only_when_asked(self):
        driver = self._driver(sort_key=None)
        driver._table.delete_item.return_value = {"Attributes": {"pk": "p", "value": b"x"}}

        assert driver.delete("p") is None
        assert "ReturnValues" not in driver._table.delete_item.call_args.kwargs
        assert driver.delete("p", return_old=True) == {"pk": "p", "value": b"x"}
        assert driver._table.delete_item.call_args.kwargs["ReturnValues"] == "ALL_OLD"
        driver._table.delete_item.return_value = {}
        assert driver.delete("p", return_old=True) is None

    def test_get_asks_for_a_strongly_consistent_read_only_when_told_to(self):
        driver = self._driver(sort_key=None)
        driver._table.get_item.return_value = {}

        driver.get("p1")
        driver.get("p1", consistent=True)

        assert [call.kwargs.get("ConsistentRead") for call in driver._table.get_item.call_args_list] == [None, True]

    def test_get_returns_raw_item_or_none(self):
        driver = self._driver()
        driver._table.get_item.return_value = {"Item": {"pk": "p", "sk": "s", "value": b"x"}}
        assert driver.get("p", "s") == {"pk": "p", "sk": "s", "value": b"x"}
        driver._table.get_item.assert_called_once_with(Key={"pk": "p", "sk": "s"})

        driver._table.get_item.return_value = {}
        assert driver.get("p", "missing") is None

    def test_query_sort_keys_follows_pagination(self):
        driver = self._driver()
        driver._table.query.side_effect = [
            {"Items": [{"sk": "a"}, {"sk": "b"}], "LastEvaluatedKey": {"pk": "p", "sk": "b"}},
            {"Items": [{"sk": "c"}]},
        ]
        assert driver.query_sort_keys("p") == ["a", "b", "c"]
        assert driver._table.query.call_count == 2
        assert driver._table.query.call_args.kwargs["ExclusiveStartKey"] == {"pk": "p", "sk": "b"}

    def test_a_payload_carrying_a_float_survives_the_round_trip(self):
        """The driver's own use of the codec, not the codec in isolation.

        boto3 refuses a float on the way in and returns a Decimal on the way out, and a Decimal is
        no more serialisable than a float was storable — so a consumer doing ``json.dumps`` on a
        polled record (``rest_lambda.py:288``) fails unless both halves are wired up here.
        """
        driver = self._driver()
        body = {"pk": "p", "sk": "s", "body": {"result": {"score": 0.5, "count": 3}}}

        driver.put(body)

        stored = driver._table.put_item.call_args.kwargs["Item"]["body"]["result"]
        assert stored == {"score": decimal.Decimal("0.5"), "count": 3}

        driver._table.get_item.return_value = {"Item": {"pk": "p", "sk": "s", "body": {"result": stored}}}
        read = driver.get("p", "s")["body"]["result"]

        assert read == {"score": 0.5, "count": 3}
        assert isinstance(read["score"], float)
        assert isinstance(read["count"], int)
        assert json.dumps(read)

    def test_query_items_converts_on_the_way_out_too(self):
        """The paginating read path is a separate call site; a refactor can drop it on its own."""
        driver = self._driver()
        driver._table.query.return_value = {"Items": [{"sk": "a", "score": decimal.Decimal("0.5")}]}

        items = driver.query_items("p")

        assert items == [{"sk": "a", "score": 0.5}]
        assert json.dumps(items)

    def test_sort_key_less_mode(self):
        driver = self._driver(sort_key=None)
        driver._table.get_item.return_value = {"Item": {"pk": "p", "body": "b"}}
        assert driver.get("p") == {"pk": "p", "body": "b"}
        driver._table.get_item.assert_called_once_with(Key={"pk": "p"})
        driver.delete("p")
        driver._table.delete_item.assert_called_once_with(Key={"pk": "p"})
        with pytest.raises(ValueError):
            driver.query_sort_keys("p")


class TestS3Driver:
    """Byte-oriented object semantics of the shared S3 driver."""

    def _driver(self, client: MagicMock = None) -> S3Driver:
        """Build an S3Driver with an already-established mocked client."""
        return S3Driver(bucket="b", client=client if client is not None else MagicMock())

    def test_a_bucket_is_required(self):
        with pytest.raises(ValueError, match="requires a bucket"):
            S3Driver(bucket="")

    def test_an_injected_client_is_used_without_connecting(self, monkeypatch):
        def never(*a, **k):
            raise AssertionError("boto3.client must not be called when a client is injected")

        monkeypatch.setattr(s3_module.boto3, "client", never)
        client = MagicMock()
        assert self._driver(client).client is client

    def test_get_bytes_returns_the_body(self):
        client = MagicMock()
        client.get_object.return_value = {"Body": MagicMock(read=lambda: b"payload")}
        driver = self._driver(client)

        assert driver.get_bytes("k") == b"payload"
        client.get_object.assert_called_once_with(Bucket="b", Key="k")

    @pytest.mark.parametrize("code", ["NoSuchKey", "NotFound", "404"])
    def test_an_absent_object_becomes_file_not_found(self, code: str):
        client = MagicMock()
        client.get_object.side_effect = _s3_error(code)

        # Consumers of every driver see one exception type for "absent".
        with pytest.raises(FileNotFoundError, match="no such object"):
            self._driver(client).get_bytes("k")

    def test_a_missing_bucket_is_a_misconfiguration_not_an_absent_object(self):
        client = MagicMock()
        client.get_object.side_effect = _s3_error("NoSuchBucket")

        # Mapped to FileNotFoundError, a typo'd bucket would read as an empty collection
        # everywhere a consumer treats absence as an ordinary empty answer.
        with pytest.raises(ClientError):
            self._driver(client).get_bytes("k")

    def test_an_unrelated_client_error_propagates(self):
        client = MagicMock()
        client.get_object.side_effect = _s3_error("AccessDenied")

        with pytest.raises(ClientError):
            self._driver(client).get_bytes("k")

    def test_get_range_bytes_sends_an_inclusive_range_header(self):
        client = MagicMock()
        client.get_object.return_value = {"Body": MagicMock(read=lambda: b"0123")}
        driver = self._driver(client)

        assert driver.get_range_bytes("k", 0, 3) == b"0123"
        assert client.get_object.call_args.kwargs["Range"] == "bytes=0-3"

    def test_an_invalid_range_falls_back_to_a_full_get(self):
        client = MagicMock()
        client.get_object.side_effect = [_s3_error("InvalidRange"), {"Body": MagicMock(read=lambda: b"")}]

        # A zero-length object rejects any range; the whole object is the prefix.
        assert self._driver(client).get_range_bytes("k", 0, 15) == b""
        assert client.get_object.call_count == 2
        assert "Range" not in client.get_object.call_args.kwargs

    def test_a_missing_object_in_a_ranged_get_becomes_file_not_found(self):
        client = MagicMock()
        client.get_object.side_effect = _s3_error("NoSuchKey")

        with pytest.raises(FileNotFoundError):
            self._driver(client).get_range_bytes("k", 0, 15)

    def test_put_bytes_writes_the_body(self):
        client = MagicMock()
        self._driver(client).put_bytes("k", b"payload")
        client.put_object.assert_called_once_with(Bucket="b", Key="k", Body=b"payload")

    def test_exists_is_false_for_a_missing_object(self):
        client = MagicMock()
        client.head_object.side_effect = _s3_error("404", "HeadObject")
        assert self._driver(client).exists("k") is False

    def test_exists_is_true_for_a_present_object(self):
        client = MagicMock()
        client.head_object.return_value = {"ContentLength": 3}
        assert self._driver(client).exists("k") is True

    def test_exists_propagates_an_unrelated_client_error(self):
        client = MagicMock()
        client.head_object.side_effect = _s3_error("AccessDenied", "HeadObject")
        with pytest.raises(ClientError):
            self._driver(client).exists("k")

    def test_list_keys_follows_continuation_pagination(self):
        client = MagicMock()
        client.list_objects_v2.side_effect = [
            {"Contents": [{"Key": "p/a"}, {"Key": "p/b"}], "IsTruncated": True, "NextContinuationToken": "t1"},
            {"Contents": [{"Key": "p/c"}], "IsTruncated": False},
        ]
        driver = self._driver(client)

        assert driver.list_keys("p/") == ["p/a", "p/b", "p/c"]
        assert client.list_objects_v2.call_count == 2
        assert client.list_objects_v2.call_args.kwargs["ContinuationToken"] == "t1"

    def test_a_truncated_page_without_a_token_stops_the_loop(self):
        client = MagicMock()
        # A malformed response must not spin forever.
        client.list_objects_v2.return_value = {"Contents": [{"Key": "p/a"}], "IsTruncated": True}

        assert self._driver(client).list_keys("p/") == ["p/a"]
        assert client.list_objects_v2.call_count == 1

    def test_an_empty_listing_is_an_empty_list(self):
        client = MagicMock()
        client.list_objects_v2.return_value = {}
        assert self._driver(client).list_keys() == []

    def test_list_keys_preserves_the_paging_order(self):
        client = MagicMock()
        client.list_objects_v2.return_value = {"Contents": [{"Key": "z"}, {"Key": "a"}]}

        # Ordering guarantees belong to the consuming store, not the driver.
        assert self._driver(client).list_keys() == ["z", "a"]
