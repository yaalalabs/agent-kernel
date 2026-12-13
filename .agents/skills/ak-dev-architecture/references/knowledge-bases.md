# Knowledge Bases (`ak-py/src/agentkernel/knowledgebase/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

Pluggable storage backends agents retrieve from and persist to as tools. Each backend declares what
it honestly supports, and both the ABC and the agent's tool set route on that declaration. To add a
backend, use the `ak-dev-new-knowledgebase-integration` skill.

- **`KnowledgeBase`** (`base.py`): the ABC. Only three members are abstract: `backend_name`,
  `connect()`, `get_description()`. Five operations are optional and each raises
  `KnowledgeCapabilityError` unless the backend declares it: `search(query, limit)`,
  `query(statement, limit)`, `fetch(ids)`, `browse(path, limit)`, `write(records)`. There is **no
  `read()`**: every member is a declared capability, never a router over the others, and the rule that
  lets one agent tool serve every backend lives in `KnowledgeBuilder.read_kb`. `schema()`,
  `add_schema()`, `_derived_schema()`,
  `format_results()`, `close()` and the static `validate_capabilities()` come from the base;
  `schema()` writes `capabilities` last and unoverridably.
- **`KnowledgeCapabilities`** (`model.py`): the per-instance declaration — `kinds` (open taxonomy),
  `search`/`search_mode`, `query`/`query_language`, `fetch`, `browse`, `writable`, `derives_schema`.
  `__init__` rejects a declaration that reaches nothing, or `query` without a `query_language` (and the
  reverse). `KnowledgeMetadata`/`KnowledgeRecord` document the record shape and are never validated —
  `Record = Mapping[str, Any]` stays the annotation.
- **Errors** (`errors.py`): `KnowledgeError` base; `KnowledgeCapabilityError` (an undeclared operation,
  deliberately *not* a `NotImplementedError`); `KnowledgePathError` (a path escaping a store namespace).
- **`KnowledgeBuilder`** (`knowledgebuilder.py`): wraps one or more `KnowledgeBase` instances and
  `build(writable=True)`s plain-function tools for binding via a framework's `ToolBuilder`. Three are
  always emitted (`get_schemas`, `read_kb`, `get_all_kb_descriptions`), `write_kb` joins them at index 2
  unless `writable=False`, and up to three more are appended on their gates: `fetch_kb` (any backend
  declares `fetch`), `browse_kb` (any declares `browse`), `search_kb` (any declares `search`).
  `write_kb` is the exception to *capability* gating: the original four are a compatibility promise, so
  a registered backend declaring `writable=False` is refused per call rather than hiding the tool —
  `writable=False` answers the different question of whether this agent may write at all. `read_kb`
  owns the routing rule (`query()` when `query` is declared, `search()` otherwise). It also resolves
  `semantic_map` placeholders in queries, browse paths and each comma-separated `fetch` id segment.
- **Config-driven OKF** (`okf/roles.py`, `okf/capability.py`, `okf/prompts.py`, `okf/tools.py`): an
  optional `okf` block names bundles and, per bundle, the agents that `consumer`/`producer`/`curator`
  them. `OKFCapabilityManager` (`get()`/`reset()` singleton, None when the block is absent) is the
  **only** reader of that block and resolves it to stores, one shared `OKFManager` per database, and a
  per-agent `KnowledgeBuilder` holding only that agent's databases — which makes read scoping
  structural rather than checked. `OKFToolFactory.get_tools(agent_name)` is reached from one branch in
  `SystemToolFactory.get_all`, deliberately **not** through `_agent_allowed` (OKF's scoping is per
  `(agent, database)`, and the block has no `agents` field). Write permission is the one thing checked
  at call time, in a `write_kb` wrapper. The role vocabulary never leaves `okf/`: this introduces no
  generic role or permission framework. Construction is lazy — `get_tools` walks no store.
- **Storage axis** (`store/`): `DocumentStore` (`store/base.py`) is bytes at paths, owning path
  containment for every caller; `LocalDocumentStore` (`local.py`, probes writability) and
  `S3DocumentStore` (`s3.py`, declares it, needs `boto3`). `DocumentStore.from_uri()` resolves a bare
  path, `file://`, `s3://bucket/prefix`, or `python:pkg.mod.Class`.
- **`DocumentKnowledgeBase`** (`document.py`): the abstract middle tier for backends addressed by
  document path. Holds the store, folds `store.writable` into the declaration with `and` so the more
  restrictive side wins, and maps a missing document to `None` rather than an exception.
- **Backends**: `ChromaManager` (vector, `chroma.py`, declares `search`+`writable`), `Neo4jManager`
  (graph, `neo4j.py`, declares `query`/`cypher`+`writable`), `StarburstManager` (read-only SQL via
  Trino, `starburst.py`, declares `query`/`sql` and `writable=False`; its Trino schema attribute is
  `db_schema`, not `schema`, which would shadow the method) — each behind an optional extra
  (`chromadb`, `neo4j`, `trino`) and deliberately **not** exported from `knowledgebase/__init__.py`,
  because each imports its SDK at module import. `OKFManager` (`okf/`) is the document backend: an Open
  Knowledge Format bundle over any `DocumentStore`, declaring `search` (lexical), `fetch`, `browse`,
  `writable` and `derives_schema`, with `OKFParserUtil`/`OKFConcept` in `okf/parser.py`/`okf/model.py`.
  It needs no extra — `pyyaml` is core.
- **Exports** (`__init__.py`): PEP 562 `_LAZY_EXPORTS` with a `TYPE_CHECKING` mirror, so importing the
  package pulls no optional SDK. The reusable `KnowledgeBaseContract` / `DocumentStoreContract` live in
  `knowledgebase/testing.py` — next to the ABC they constrain, like `sandbox/testing.py` and
  `pipeline/testing.py`, and kept out of the lazy export map because they import `pytest`.
