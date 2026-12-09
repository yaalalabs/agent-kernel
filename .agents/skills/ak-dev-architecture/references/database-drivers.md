# Shared Database Drivers (`ak-py/src/agentkernel/core/util/driver/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

The Session, Multimodal attachment, Response Store, and Thread backends share one set of
connection drivers: `RedisDriver`, `ValkeyDriver` (both subclassing `_RedisLikeDriver`),
`DynamoDBDriver`, `CosmosDBDriver`, `FirestoreDriver`, and `S3Driver` (object storage, backing
`S3DocumentStore`; unlike `DynamoDBDriver` it runs no probe on connect, because a bucket-level
probe would demand permissions a read-only bundle prefix does not need). Three rules govern the
package:

1. **Drivers never read `AKConfig`**: all connection parameters are explicit constructor
   arguments; config reading and validation stay in the stores and factories
2. **Drivers own the connection lifecycle** (lazy connect, 3-retry/2s back-off, Redis/Valkey
   ping health-check with reconnect, `socket_connect_timeout=5`, TTL plumbing) plus a generic
   command surface; key schemas, serialization, and data layouts stay in the store classes
3. **Drivers expose their native handle** (`client` / `table` / `table_client` / `collection`)
   for consumers whose data operations exceed the generic surface (e.g. the DynamoDB/Cosmos/
   Firestore thread stores)

`driver/__init__.py` has no eager imports: `redis`, `valkey`, `azure`, and `gcp` extras stay
optional; consumers import the concrete module (`from agentkernel.core.util.driver.redis import
RedisDriver`). Connect/reconnect is serialized by a per-instance `threading.Lock`, so drivers
are safe to share across threads (e.g. response stores under `ResponseHandler`).
