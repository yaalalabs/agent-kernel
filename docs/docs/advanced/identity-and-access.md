---
sidebar_position: 7.5
---

# Identity and Access

Open Agent Kernel (OAK) **authenticates every request through one configured identity provider and establishes a
`Principal` for the run**. The provider is configuration, not code: an `identity` block names it (an
OpenID Connect issuer such as Auth0, Keycloak or Okta, Amazon Cognito, Microsoft Entra ID, Firebase, a
static credential map, or your own class), and every surface the agent is reached through (REST,
WebSocket, AG-UI, MCP, A2A, the CLI, the messaging integrations) resolves the caller through it. Tools
and hooks read the same principal, threads and scheduled tasks belong to it, and a credential value is
never written in a configuration file. An optional `authorization` block then decides what each
principal may do: which agents it may run and see, and which of their tools it is offered. The policy
is written in the block, or kept in a policy engine you already run: Casbin, OpenFGA, or any decision
point that speaks AuthZEN ([Authorization](#authorization)).

```yaml
identity:
  provider:
    type: oidc
    issuer: https://login.example.com/
    audience: agent-kernel-api
```

```python
from agentkernel.core import ToolContext

def whoami() -> str:
    principal = ToolContext.get().principal
    return f"{principal.subject} in {principal.namespace} with groups {principal.groups}"
```

## Overview

| Concern | What it means |
| --- | --- |
| **Enablement** | An `identity` block selects the provider. Without one every request runs as the anonymous principal and an `Authorization` header is ignored. |
| **Provider** | One per deployment: `oidc`, `cognito`, `entra`, `firebase`, `static`, or a dotted path to an `IdentityProvider` subclass. |
| **Credential** | A bearer token on HTTP (`Authorization: Bearer <token>`), `?token=<credential>` on the WebSocket handshake, `--token` or `AK_CLI_TOKEN` on the CLI. |
| **Principal** | The subject, its namespace, groups, roles and claims, plus the agent acting on its behalf. Read it with `ToolContext.get().principal` in tools and `Session.get_principal()` in hooks. |
| **Anonymous** | With a provider configured, a request without a credential is anonymous and a credential that does not validate is a `401`. Which routes refuse the anonymous principal is each surface's rule (below). |
| **Roles** | The token providers issue no roles; a `static` entry may list them. An optional `role_mapper` replaces them with roles derived from groups and listed claims. A grant names one as `role:<name>`. |
| **Authorization** | An `authorization` block grants principals a level (`read`, `write`, `admin`) on agents. With it, a caller runs only the agents it is granted and sees only the ones it may see; without it nothing is restricted. The grants are written in the block (`static`) or held by a [policy engine](#policy-engines): `casbin`, `openfga` or `authzen`. See [Authorization](#authorization). |
| **Extra** | `oidc`, `cognito`, `entra` and `firebase` need `agentkernel[auth]` (PyJWT, cryptography, httpx), and so do the `authzen` authorizer and the `rfc8693` token exchanger. The `casbin` and `openfga` authorizers each have an extra of their own name. The `static` provider and the `static` authorizer need nothing extra. |

## How it fits together

Authentication decides who is calling; authorization decides what that caller may do. OAK does the
first once, where a request enters, and the second twice: at the surface, before anything is queued, and
again where every run starts, down to the tools the agent may call.

```mermaid
flowchart TD
    Caller["Caller<br/>person, service, messaging sender, voice caller, CLI"]
    Surface["Surface<br/>REST · A2A · MCP · AG-UI · WebSocket · messaging · LiveKit · CLI"]
    Caller -->|"bearer token, or the platform's identity"| Surface

    subgraph authn ["1 · Authentication: who is calling"]
        Provider["Identity provider<br/>oidc · cognito · entra · firebase · static · your own"]
        Mapper["Role mapper<br/>groups and claims to roles"]
        Principal(["Principal<br/>subject · provider · namespace · groups · roles"])
        Provider --> Mapper --> Principal
    end

    Surface -->|"verify the credential"| Provider
    Surface -.->|"messaging and voice edges name the platform's sender"| Principal
    Provider -.->|"credential refused"| Unauthorized["401"]

    subgraph authz ["2 · Authorization: what the caller may do"]
        Registry[("Agent registry<br/>visibility · surfaces · tags · tools")]
        Authorizer["Authorizer<br/>static · casbin · openfga · authzen · your own"]
        Gate{{"Access gate"}}
        Registry --> Gate
        Authorizer --> Gate
    end

    Principal --> Gate
    Gate -->|"at the surface, before anything is queued"| Edge["Agent check and the caller's catalog"]
    Edge -.->|"hidden: 404 · no level: 403"| Refused["Refused"]
    Gate -->|"where every run starts"| Admit["Run admitted<br/>level · session owner · tool filter"]
    Admit --> Run["Agent run<br/>principal and tool filter published for the run"]
    Run --> ToolGate["Framework tool gate<br/>every adapter, voice calls included"]
    ToolGate -->|"allowed"| Tool["Tool runs"]
    ToolGate -->|"denied"| Reason["Hidden, or answered with the reason"]
    Surface -.->|"identity.credentials: the caller's token, encrypted"| Creds[("Credential store<br/>by reference, until the run ends")]
    Tool -.->|"token_for(audience)"| Creds
```

1. **A caller presents a credential** to the surface it uses: a bearer token on HTTP, a token on the
   WebSocket handshake or the CLI. A messaging platform or a voice room vouches for its own sender
   instead.
2. **The identity provider verifies it** and returns a [principal](#the-principal): who the caller is,
   which provider and namespace vouched for it, and its groups. The role mapper adds roles. A credential
   that does not verify is a `401`; a request with none runs as the anonymous principal. Messaging and
   voice edges build the principal from the platform's sender (`messaging:<platform>`,
   `realtime:<gateway>`).
3. **The access gate decides** from two things: the agent registry, which says which agents exist and
   how each is described, and the authorizer, which answers from the grants and the tool policy of the
   [`authorization` block](#authorization), or asks the [policy engine](#policy-engines) the block
   names. Without the block nothing is restricted.
4. **At the surface**, before a session is loaded or anything is queued, the gate checks that the
   caller may use the agent it named and narrows what the caller is listed. An agent it may not see is a
   `404`, exactly as if it did not exist; one it sees and holds no level on is a `403`.
5. **Where every run starts**, the gate asks again, whichever surface the request came through: the
   caller's level on the agent, whether the [session](#sessions) is its to continue, and the run's tool
   filter. The principal and the filter are published for the run, where tools and hooks read them.
6. **The framework adapter's tool gate** applies the filter: a denied tool is kept from the model, or a
   call to it is answered with the reason instead of running ([where a denied tool is
   stopped](#where-a-denied-tool-is-stopped)). [Scheduled tasks](#scheduled-tasks) are decided again
   when they fire, and a paused tool call when its approval arrives.
7. **With `identity.credentials`**, the surface also keeps the caller's token, encrypted, under a
   reference the principal carries, and a tool that calls another service asks for a token for it; the
   token is deleted when the run ends ([credentials for downstream
   calls](#credentials-for-downstream-calls)).

## Configuration

```yaml
identity:
  provider:
    type: oidc                       # oidc | cognito | entra | firebase | static | a dotted path
    issuer: https://login.example.com/   # required by oidc; derived by cognito, entra and firebase
    audience: agent-kernel-api       # required by oidc, cognito (the app client id) and entra (the application id)
    jwks_uri: null                   # optional; discovered from the issuer when omitted
    algorithms: [RS256, ES256]       # allowed signing algorithms; symmetric ones are refused
    leeway: 30                       # seconds of clock skew tolerated on exp and nbf
    required_claims: []              # claims a token must carry beyond the standard set
    claims:
      subject: sub                   # claim path of the subject
      groups: groups                 # claim path of the group list, e.g. realm_access.roles
    cognito: {region: eu-west-1, user_pool_id: eu-west-1_abc123, token_use: access}
    entra: {tenant_id: 00000000-0000-0000-0000-000000000000}
    firebase: {project_id: my-project}
    static:
      principals:
        ALICE_TOKEN:                 # a secret key, resolved through the secret capability
          subject: alice
          kind: user                 # user | agent | service
          groups: [ops]
          roles: []                  # roles issued directly; a role_mapper replaces them
          claims: {email: alice@example.com}
  role_mapper:                       # optional; absent leaves only a static entry's own roles
    type: mapping                    # mapping | a dotted path to a RoleMapper subclass
    mapping:
      ops: [admin]                   # group name, or a value of a listed claim -> roles
    claims: []                       # claim paths whose values are looked up too; only groups by default
    pass_through: null               # a claim path whose string or list value becomes roles as it is
```

Every field has an environment form with the usual `AK_` prefix and `__` nesting:
`AK_IDENTITY__PROVIDER__TYPE=oidc`, `AK_IDENTITY__PROVIDER__ISSUER=...`,
`AK_IDENTITY__PROVIDER__AUDIENCE=...`, `AK_IDENTITY__PROVIDER__COGNITO__USER_POOL_ID=...`.

A claim path is a claim name, a namespaced name such as `https://acme.com/roles` (tried as one key
first, the way Auth0 issues custom claims), or dotted segments into a nested claim such as
`realm_access.roles`.

## Providers

| `type` | What it validates | Settings | Notes | Example |
| --- | --- | --- | --- | --- |
| `oidc` | A signed JWT from any OpenID Connect issuer: signature against the issuer's JWK set, `iss`, `aud`, `exp` and `nbf` | `issuer`, `audience`; optional `jwks_uri`, `claims` | Auth0, Keycloak, Okta and any other issuer. `namespace` is the issuer. | [`api/identity/oidc-keycloak`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/identity/oidc-keycloak) |
| `cognito` | An Amazon Cognito user pool token | `cognito.region`, `cognito.user_pool_id`, `audience` (the app client id); `cognito.token_use` `access` (default) or `id` | Groups come from `cognito:groups`. | [`aws-serverless/openai-cognito`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-serverless/openai-cognito) |
| `entra` | A Microsoft Entra ID v2.0 token (v1 tokens are refused) | `entra.tenant_id`, `audience` (the application id) | The subject is `oid`; the `tid` claim must match the tenant. `roles` and `wids` stay in `claims`. | [`azure-containerized/openai-entra`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/azure-containerized/openai-entra) |
| `firebase` | A Firebase Authentication id token | `firebase.project_id` | Issuer, audience and Google's JWK set are derived from the project. Groups default to the application's `roles` custom claim. | [`gcp-containerized/openai-firebase`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/gcp-containerized/openai-firebase) |
| `static` | A credential from a configured map | `static.principals` | For development, tests and the CLI. The keys name secrets; see below. | [`api/identity/principal-in-tools`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/identity/principal-in-tools) |
| a dotted path | Whatever your class accepts | The whole `identity.provider` block | See bring your own provider. | [`api/identity/custom-provider`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/identity/custom-provider) |

### Any OpenID Connect issuer (`oidc`)

The provider reads `<issuer>/.well-known/openid-configuration` once to find the JWK set (or uses
`jwks_uri` directly), caches the keys, and refreshes them once when a token names an unknown key,
rate-limited so a flood of bad tokens cannot turn into a flood of fetches. An issuer that cannot be
reached refuses the token with a `401`, never a `500`, and a failed first load is retried only after
a short cooldown. A token must carry `exp`,
`iss` and `aud`; `aud` must contain the configured `audience`. The principal's `subject` is the
`claims.subject` path (`sub` by default), its `namespace` is the issuer, its `groups` the
`claims.groups` path, and every claim but the subject arrives in `claims` for the role mapper and the
tools, the groups claim included, so `role_mapper.pass_through` can lift it as it is. `algorithms` is
checked when the provider is built: an empty list, `none`, an unknown name or a symmetric `HS*`
algorithm is a configuration error at startup.

**Auth0** is served by this provider. Use the tenant's issuer (or the custom domain) with the trailing
slash as Auth0 issues it, the API identifier as the audience, and the namespaced claim an Auth0 Action
sets as the groups path:

```yaml
identity:
  provider:
    type: oidc
    issuer: https://<tenant>.<region>.auth0.com/   # or the custom domain; trailing slash included, as Auth0 issues it
    audience: <the API identifier of your Auth0 API>
    claims:
      groups: https://<your namespace>/roles       # the namespaced claim an Auth0 Action sets; omit if you set none
```

`permissions`, `org_id` and the other Auth0 claims reach the role mapper and the tools through
`claims`; the mapper looks a claim up only when `role_mapper.claims` lists it (`claims: [permissions]`).
A token to test with comes from the tenant's `/oauth/token` endpoint, for example through
the client-credentials flow of a machine-to-machine application authorised for the API.

**Keycloak**: the realm is the issuer, the client id is the audience (give the client an audience
mapper), and realm roles sit in a nested claim:

```yaml
identity:
  provider:
    type: oidc
    issuer: https://<host>/realms/<realm>
    audience: <client id>
    claims:
      groups: realm_access.roles
```

**Okta**: the authorization server is the issuer and its custom audience the audience; a `groups`
claim configured on the server fills the groups:

```yaml
identity:
  provider:
    type: oidc
    issuer: https://<domain>/oauth2/<authorization server id>
    audience: <the audience of the authorization server>
    claims:
      groups: groups
```

### Amazon Cognito (`cognito`)

```yaml
identity:
  provider:
    type: cognito
    audience: <app client id>
    cognito:
      region: eu-west-1
      user_pool_id: eu-west-1_abc123
      token_use: access              # or id
```

The issuer is derived from the region and the pool. A Cognito access token carries no `aud`: its
audience is `client_id`, which is checked against the configured audience; an id token carries `aud`
and is checked as any other. Groups come from `cognito:groups`.

### Microsoft Entra ID (`entra`)

```yaml
identity:
  provider:
    type: entra
    audience: <application id>
    entra:
      tenant_id: <tenant id>
```

The provider accepts **v2.0 tokens only**: the issuer is derived from the tenant as
`https://login.microsoftonline.com/<tenant>/v2.0`, and the token's `tid` must match it. Entra issues
v2.0 access tokens for your API only when its app registration sets `requestedAccessTokenVersion: 2`
(`api.requestedAccessTokenVersion` in the manifest; Terraform `azuread_application`:
`api { requested_access_token_version = 2 }`). Without it the access tokens are v1, carry the issuer
`https://sts.windows.net/<tid>/`, and are refused.

The subject is `oid`, the groups claim is `groups`, and `roles` and `wids` stay in `claims`, where the
role mapper reads them when `role_mapper.claims` lists them. A token carrying the groups-overage marker
for the configured groups claim (more groups than fit in a token) yields no groups, with one warning
per process: resolving them needs a Graph call this provider does not make. App roles read as groups
(`claims.groups: roles`) are not affected by the marker.

### Firebase Authentication (`firebase`)

```yaml
identity:
  provider:
    type: firebase
    firebase:
      project_id: <project id>
```

The issuer, the audience and Google's JWK set are derived from the project. Firebase has no built-in
role claim, so the groups path defaults to the application's `roles` custom claim; every custom claim
stays in `claims`. A boolean flag such as `admin: true` needs a role mapper of your own.

### Static credentials (`static`)

```yaml
identity:
  provider:
    type: static
    static:
      principals:
        ALICE_TOKEN:
          subject: alice
          groups: [ops]
        BOB_TOKEN:
          subject: bob
          kind: service
          claims: {team: finance}
```

Each key names a **secret**, not a value: `ALICE_TOKEN` is resolved through the
[secret capability](./secrets.md) when the provider is built (the process environment first, then the
configured secret provider), so the credential a client sends lives in an environment variable, an SSM
parameter or a mounted Kubernetes Secret, never in the file. A key with no secret is a configuration
error at startup, and so is an empty `principals` map; two keys resolving to the same value are
refused. An entry may list `roles` of its own; a `role_mapper` replaces them. Authentication compares the
presented credential against every resolved value in constant time, and the principal's `namespace`
is `static`. This is the provider the examples and the CLI run on.

### Bring your own provider

Set `identity.provider.type` to a dotted path to an `IdentityProvider` subclass. The class receives
the whole `identity.provider` block and reads settings of its own from `config.model_extra` (the block
keeps fields it does not define), and the configured role mapper wraps it like any built-in:

```python
from agentkernel.identity import AuthenticationError, IdentityProvider, RequestContext
from agentkernel.core.model import Principal


class ApiKeyProvider(IdentityProvider):
    name = "api_key"   # the value of Principal.provider

    def __init__(self, config):          # the identity.provider block
        self._keys = load_keys(config.model_extra["keys_table"])   # a setting of this provider's own

    async def authenticate(self, credential: str, context: RequestContext | None = None) -> Principal:
        key = self._keys.get(credential)
        if key is None:
            raise AuthenticationError("unknown api key")   # logged, never returned to the caller
        return Principal(subject=key.id, kind="service", provider=self.name, namespace="acme", claims={"tier": key.tier})
```

```yaml
identity:
  provider:
    type: myapp.identity.ApiKeyProvider
    keys_table: acme-api-keys
```

A provider returns the facts it can vouch for (subject, groups, claims, the namespace the subject is
unique within) and never writes `roles`; `context` carries the request path, method and headers when
the surface knows them. `security_scheme()` is what an agent card and the MCP surface advertise. Every
surface reads the credential as a bearer token (or `?token=` on a WebSocket handshake), so the default,
bearer, fits a key like this one; only a provider in front of an OpenID Connect issuer overrides it, with
`("openIdConnect", {"url": <discovery URL>})` as `oidc` does, and any other answer is advertised as bearer.
`agentkernel.identity.provider.testing.IdentityProviderContract` and
`RoleMapperContract` are reusable pytest contract suites for provider and mapper implementations.

### Role mapper

Providers assert groups and claims; the `role_mapper` turns them into OAK roles, replacing
any a `static` entry listed. The built-in `mapping` type looks every group name up in `mapping` and
appends the roles found. A claim is looked up only when its path is listed in `claims`, and then its
string value (or each string item of a list) is looked up the same way. Only groups are looked up by
default because a user sets many of their own claims (a display name, a sign-up username, an email
address): matching every claim value would let one of them grant a role, so list only claims your
issuer controls. Last, the `pass_through` claim's string or list value is appended as roles as it is.
Boolean flags and nested claim objects are not mapped; bring a `RoleMapper` subclass by dotted path
for those. A dotted-path mapper receives the whole `identity.role_mapper` block, its own settings in
`config.model_extra`.

```yaml
identity:
  provider:
    type: oidc
    issuer: https://<host>/realms/<realm>
    audience: <client id>
    claims:
      groups: realm_access.roles
  role_mapper:
    type: mapping
    mapping:
      ops: [admin]                     # a realm role, read as a group
      finance: [reader]
      report-viewer: [reader]          # a client role, a value of the listed claim
    claims: [resource_access.<client id>.roles]   # client roles, which the realm assigns
    pass_through: https://acme.com/roles
```

## The principal

`Principal` (`agentkernel.core.model`) is who a run acts as:

| Field | Meaning |
| --- | --- |
| `subject` | The stable identifier the provider resolved: an OIDC `sub`, Entra's `oid`, a static entry's subject, a messaging platform's user id. |
| `kind` | `user` (default), `agent` or `service`. |
| `provider` | The provider's short name (`oidc`, `static`, ...), or `messaging:<platform>` and `realtime:<gateway>` for the integrations. |
| `namespace` | The scope the subject is unique within: the OIDC issuer, `static`, a Slack workspace id. |
| `groups` | The memberships the provider asserted. |
| `roles` | What the role mapper derived; without one, a `static` entry's own roles (the token providers issue none). A grant names one as `role:<name>`. |
| `claims` | Every other fact the provider kept, for the role mapper and the tools. |
| `actor` | The party acting on the subject's behalf: the agent principal (`kind: agent`, `provider: agentkernel`) the runtime attaches while a run executes. |

`Principal.anonymous()` is the principal of a request nobody authenticated; `principal.is_anonymous`
tells the two apart.

The runtime publishes the principal for the duration of a run. Tools read it with
`ToolContext.get().principal`, hooks and any code running inside the session with
`Session.get_principal()`, and `Session.get_owner()` returns a `SessionOwner` (`subject`, `provider`,
`namespace`), which records the first authenticated principal a session was used by. Threads and
scheduled tasks keep their own owner (the thread's `user_id`, the task's `principal`):

```python
from agentkernel.core import AgentReplyText, PreHook, Session

class OpsOnly(PreHook):
    async def on_run(self, session: Session, agent, requests):
        principal = session.get_principal()
        if "ops" not in principal.groups:
            return AgentReplyText(response="This agent serves the ops group only.")  # replies without running the agent
        return requests
```

A `principal` a client puts in a request body is never trusted: the surface that authenticated the
request overwrites it.

## Credentials for downstream calls

A tool that calls another service on the user's behalf needs a token for that service. With an
`identity.credentials` block, Open Agent Kernel (OAK) keeps the credential a request was authenticated with and
hands a tool a token for an audience you configure:

```python
from agentkernel.core.tool import ToolContext
from agentkernel.identity import CredentialError

async def list_invoices(customer_id: str) -> str:
    """List a customer's invoices."""
    try:
        token = await ToolContext.get().credentials.token_for("https://api.billing.example")
    except CredentialError as error:
        return f"Cannot reach billing: {error}"
    ...  # call the billing API with Authorization: Bearer <token>
```

```yaml
identity:
  provider:
    type: oidc
    ...
  credentials:
    encryption_key: AK_CREDENTIAL_KEY  # names a secret: a base64url-encoded 32-byte key; required by every store but in_memory
    inbound_ttl: 300                   # seconds a request's credential is kept, at most
    store:
      type: redis                      # in_memory (default) | redis | valkey | dynamodb | a dotted path
      redis:
        url: redis://cache:6379
    exchangers:
      - audience: https://api.billing.example
        type: passthrough              # development only: forwards the inbound token unchanged; rfc8693 exchanges it (below)
        scopes: [invoices.read]        # asked for when a tool names none
```

How it works:

- **The token never travels.** The credential is kept, encrypted with AES-GCM under the key named by
  `encryption_key`, in the credential store under a random reference. The principal carries the reference
  (`credential_ref`), never the token, so the token is not in the session, a queue message or a log line.
- **It ends with the run, or the connection.** OAK deletes a request's credential when the run it was kept
  for ends, however it ends, or when the request is answered without a run (refused, say, for an unknown
  agent), and at the latest when `inbound_ttl` has passed or the token itself expires. A WebSocket
  connection's or CLI session's is deleted when the connection or session ends, and lasts as the next point
  says. No copy outlives either: `passthrough` caches nothing.
- **Where it is kept.** The REST, A2A and AG-UI routes keep the credential of each authenticated request that
  can start a run (not of a `GET`, `HEAD` or `OPTIONS` request such as a catalog listing or a poll for a
  reply), and MCP the credential of each tool call (not of the session's other requests); on AWS Lambda the
  request-handler Lambda keeps it from the request's `Authorization` header when it starts a run (the
  authorizer keeps nothing, since API Gateway caches its answer for every request with the same token). A
  WebSocket connection (the `/ws` gateway, the ECS and the Lambda WebSocket APIs) and a CLI session keep
  theirs for the connection and forget it when it ends. It lasts as long as the token's `exp`; a token
  without one is kept for `inbound_ttl` from the latest frame (on the CLI, the latest prompt). A WebSocket
  route you add to a router behind the identity dependency keeps none.
- **Exchange.** A tool asks for an audience, and the exchanger configured for exactly that audience issues
  the token. `passthrough` forwards the inbound token as it came, which an MCP server or an API that checks
  its audience will refuse: it is for development, and logs a warning at startup.
  [`rfc8693`](#token-exchange-rfc8693) exchanges the token at an authorization server's token endpoint
  (OAuth 2.0 Token Exchange), as the client the run's agent declares. For another flow (Entra
  on-behalf-of), [bring your own exchanger](#bring-your-own-exchanger). A token an exchanger issues is a
  token of its own, for that audience: it is cached per user, agent, audience, scopes and inbound credential
  until 30 seconds before it expires, so only a run that still holds the same inbound credential is served
  it. The names `entra_obo` and `id_jag` are reserved for later releases.
- **Errors.** `token_for` raises `CredentialError` when the block is not configured, the run has no credential
  of its own (an anonymous caller, a scheduled task), no exchanger serves the audience, the exchange fails or
  the store cannot be reached. Return it to the model as the tool's result.

The stores: `in_memory` keeps credentials in the process, unencrypted unless you set a key, and refuses to start
on a broker transport, on AWS Lambda (queued routes, WebSocket routes) and on the ECS WebSocket API, where the
process that keeps a credential is not the one that runs the agent. A store of your own is refused in the same
places when its class sets `shared = False`. `redis` and `valkey` keep each credential under `ak:cred:` with
its own expiry; `dynamodb` needs a table keyed by `credential_key` (S) with TTL on `expiry_time`, and reads it
with strongly consistent reads. Generate a key with
`python -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"` and store it as the
secret `encryption_key` names.

A queued request that is delivered again after its run started finds its credential gone. An authenticated request
that changes a record without running an agent (amending or cancelling a schedule, an A2A `tasks/get`), or whose
body the route cannot parse (a `422`), leaves its encrypted entry to expire within `inbound_ttl`.

### Token exchange (`rfc8693`)

`rfc8693` is OAuth 2.0 Token Exchange ([RFC 8693](https://www.rfc-editor.org/rfc/rfc8693)). OAK posts the
caller's token to your authorization server's token endpoint and receives a token for the audience the
tool asked for, issued to the agent on the caller's behalf. Any authorization server that implements the
RFC can serve it; Keycloak does from version 26.2. It needs `agentkernel[auth]`.

```yaml
identity:
  credentials:
    encryption_key: AK_CREDENTIAL_KEY
    store:
      type: redis
      redis:
        url: redis://cache:6379
    exchangers:
      - audience: orders-api             # what a tool passes to token_for(...), sent as the exchange's audience
        type: rfc8693
        scopes: [orders.read]            # asked for when a tool names none
        rfc8693:
          token_endpoint: https://idp.example/realms/corp/protocol/openid-connect/token
          client_id: oak-agents          # the default client, for an agent that declares none
          client_secret_key: OAK_AGENTS_CLIENT_SECRET   # names a secret, never the secret itself
          client_auth: basic             # basic (default) | post
          timeout: 10                    # seconds to wait for one exchange
```

| Setting | Meaning |
| --- | --- |
| `token_endpoint` | Required. The token endpoint's address: `http` or `https`, with no fragment and no credentials in it. Use `https`: plain `http` to another host is accepted, for a network that encrypts the hop itself, and logged as a warning at startup. |
| `client_id`, `client_secret_key` | The default client: the one an exchange is made as for an agent that declares none. Set both or neither. `client_secret_key` names a secret resolved through the [secret capability](./secrets.md). |
| `client_auth` | How the client authenticates: `basic` (HTTP Basic, the default) or `post` (`client_id` and `client_secret` in the request body). |
| `subject_token_type` | What the caller's credential is, as an RFC 8693 token type. Default `urn:ietf:params:oauth:token-type:access_token`. |
| `requested_token_type` | The token type asked for. Omitted, the server's default, which is an access token. |
| `timeout` | Seconds to wait for the endpoint to answer one exchange. Default `10`. |

**An exchange is made as the run's agent.** Give an agent a client of its own on its descriptor, and the
authorization server sees which agent is acting for the user, so its own policy can decide which agent
may get a token for which audience:

```yaml
registry:
  agents:
    billing:
      identity:
        client_id: billing-agent
        client_secret_key: BILLING_AGENT_CLIENT_SECRET   # names a secret
```

`Module.describe(agent, identity={"client_id": ..., "client_secret_key": ...})` declares the same in
code. An agent that declares no client is given the exchanger's default one. With neither, `token_for`
raises `CredentialError` and nothing is sent. An agent that declares only one of the two, or an empty
one, is refused as well, and is not given the default client: that would be another identity than the
one you meant it to act as. A token is cached for the client it was issued to, the token endpoint and the
token types asked for, so an agent given another client is not served a token its old one obtained, and
deployments that share a credential store but exchange at different endpoints never serve each other's tokens.

What to know:

- **The request** is a form post with `grant_type=urn:ietf:params:oauth:grant-type:token-exchange`, the
  caller's token as `subject_token`, `subject_token_type`, `audience`, the scopes as `scope`, and
  `requested_token_type` when set. No `actor_token` and no `resource` are sent, and a redirect is not
  followed.
- **Secrets.** A client's secret is read through the [secret capability](./secrets.md) for each
  exchange, so one rotated in the secret provider is picked up within `secret.cache_ttl` (300 seconds by
  default) without a restart; one set in the environment needs a restart. The default client's secret is
  also read once when the exchanger is built, so one that is missing stops the application. Every process
  that carries the `identity.credentials` block builds the exchangers, the one that only accepts requests
  included, so each needs the default client's secret ([Deployments](#deployments) says how it reaches
  them); an agent's own client secret is needed only where agents run.
- **Basic authentication.** The client id and the secret are form-encoded before they are joined and
  Base64-encoded, as RFC 6749 requires, so a secret holding a `+` or a `%` arrives as it was written.
- **The token's lifetime** is the answer's `expires_in`, or else the token's own `exp` claim. A token
  with neither is handed to the tool and not cached.
- **The answer is held to what was asked for.** A tool sends the token as a bearer token, so an answer
  whose `issued_token_type` is not the type requested (an access token, unless `requested_token_type`
  names another), or whose token is presented any way but as a `Bearer` one (`DPoP`, say), is a failure
  and no token. `N_A` (no access token) is accepted only when `requested_token_type` names something
  else than an access token.
- **A refusal** reaches the tool as a `CredentialError` carrying the endpoint's error code and nothing
  else: `the token exchange for audience 'orders-api' was refused: invalid_request`. The endpoint's
  description of the refusal, which is what says why, is logged at debug level by the
  `ak.identity.credential.rfc8693` logger, with the caller's token and the client's secret struck out.
  An answer that is not an OAuth error, or whose `error` repeats any of what was sent, even 8
  characters of it inside other text, is `failed: HTTP <status>`.
- **The authorization server decides** whether a client may exchange a token at all. Keycloak, for
  example, requires the requesting client to be confidential with standard token exchange enabled, the
  `audience` to be a client of the same realm, and the caller's token to name the requesting client in
  its `aud` claim.
- **Startup checks.** A `type: rfc8693` entry without its `rfc8693` block, an `rfc8693` block under any
  other type (the default type is `passthrough`, which would forward the caller's own token), a key the
  block does not take, half a default client and an unusable `token_endpoint` each stop the application.

[`examples/api/identity/token-exchange`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/identity/token-exchange) runs this flow end to end: Keycloak's standard token exchange, a
Redis store, and an orders API that accepts only tokens issued for it.

### Bring your own exchanger

For a flow OAK does not ship (Microsoft Entra's on-behalf-of, say), `type` takes a dotted path to a
`TokenExchanger` subclass. It is built with its entry, and the entry's keys beyond `audience`, `type` and
`scopes` arrive in `config.model_extra`:

```yaml
identity:
  credentials:
    exchangers:
      - audience: api://partner
        type: my_app.tokens.PartnerExchanger
        partner_url: https://partner.example/token
```

```python
import time

from agentkernel.identity import IssuedToken, TokenExchanger

class PartnerExchanger(TokenExchanger):
    def __init__(self, config):
        super().__init__(config)
        self._url = config.model_extra["partner_url"]

    async def exchange(self, inbound, audience, scopes, actor, agent) -> IssuedToken:
        """Turn the caller's token (inbound) into a token for the audience."""
        token, lifetime = ...  # ask the partner's endpoint
        return IssuedToken(access_token=token, expires_at=time.time() + lifetime)
```

`agent` is how the run's agent identifies itself: its `subject`, which is always set, and the `client_id`
and `client_secret_key` its descriptor declares, if any. `actor` is the same agent as a principal. Raise
`CredentialError` for an exchange that is refused, and the tool receives it; any other exception reaches
the tool as a `CredentialError` that names only the exception's type. Set `cacheable = False` on the class
when what it returns must not be kept, such as a token that is the caller's own. Cached tokens are kept
apart by `issued_to(agent)`, which answers the agent's `client_id`: override it when your exchanger asks
as another client than that one. They are also kept apart by `issued_by()`, empty by default: override it
to name the issuer your exchanger asks and the type of token it asks for, so deployments that share a
credential store but exchange somewhere else never serve each other's tokens. An exchanger must never log a token.
`agentkernel.identity.credential.testing.TokenExchangerContract` is a reusable pytest suite for an
implementation.

## Authorization

Authentication establishes who is calling. An `authorization` block decides what that caller may do:
which agents it may run, which it may see, and which of an agent's tools it is offered. The block is
optional. Without it nothing is restricted, and every caller reaches every agent a surface serves.

```yaml
authorization:
  type: static                         # static | casbin | openfga | authzen | a dotted path to an Authorizer subclass
  static:
    grants:
      - subjects: [group:support]      # who
        agents: [support-triage]       # on which agents
        level: write                   # read | write | admin
      - subjects: [authenticated]
        agents: [tag:help]             # every agent carrying the tag
        level: read
      - subjects: [provider:messaging:slack]
        agents: [support-triage]
        level: read
    tools:
      - agent: support-triage
        tiers: {refund_order: admin}   # the lowest level that is offered the tool
        deny: [purge_queue]            # never offered, at any level
```

The policy denies by default. Once the block exists, a principal runs an agent only when a grant gives
it a level on that agent, and a block with no grants denies every agent to everyone. The environment
form is `AK_AUTHORIZATION__TYPE` and `AK_AUTHORIZATION__STATIC__GRANTS` (a JSON list).

`static` keeps the grants in the block itself. When your organisation already writes its policy
somewhere else, a [policy engine](#policy-engines) holds them instead: `casbin`, `openfga` or `authzen`.
Everything from [Visibility](#visibility) to the [tool policy](#tool-policy) below is the same whichever
of them decides.

Four examples serve the same two agents to the same two users, one per backend:
[`examples/api/authorization/static`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/static), [`examples/api/authorization/casbin`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/casbin),
[`examples/api/authorization/openfga`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/openfga) and [`examples/api/authorization/authzen`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/authzen).

### Grants

A grant gives every subject it names a level on every agent it names. A principal holds the highest
level its grants give it. `subjects` and `agents` each take one entry or a list.

| Subject | Who it names |
| --- | --- |
| `*` | Everyone, the anonymous principal included. |
| `authenticated` | Every principal that is not anonymous, messaging and realtime senders included. |
| `user:<subject>` | The principal with that subject, as the identity provider authenticated it. It never names a messaging or realtime sender, whose subject is a platform id, nor the anonymous principal. |
| `group:<name>` | A principal whose `groups` include the name. |
| `role:<name>` | A principal whose `roles` include the name. Roles come from the [role mapper](#role-mapper), or from a `static` entry. |
| `provider:<name>` | A principal the named provider established (`oidc`, `static`, `messaging:slack`). A name ending in a colon matches by prefix: `provider:messaging:` is every messaging sender, `provider:realtime:` every realtime caller. |

| Agent entry | Which agents |
| --- | --- |
| an agent id | That agent. |
| `*` | Every agent. |
| `tag:<name>` | Every agent whose descriptor carries the tag (`Module.describe(agent, tags=[...])` or `registry.agents.<id>.tags`). |

The levels are ordered: `read`, then `write`, then `admin`. Any level runs the agent. The level decides
which of the agent's tools the caller is offered ([Tool policy](#tool-policy)).

Every caller needs a grant, not only the ones that send a token. A Slack user arrives as a
`messaging:slack` principal, a LiveKit caller as `realtime:livekit`, and a CLI run without `--token`
as the anonymous principal, so grant them through `provider:messaging:slack`, `provider:realtime:livekit`
or `*` when they should reach an agent.

### Visibility

Each agent's descriptor declares a `visibility`, set with `Module.describe(agent, visibility=...)` or
`registry.agents.<id>.visibility`. It decides who may see an agent they hold no level on:

| `visibility` | Seen by |
| --- | --- |
| `private` (default) | Only the principals a grant names. |
| `internal` | Those, and every authenticated principal. |
| `public` | Everyone. |

Seeing an agent is not using it: visibility never gives a level. The difference shows in the answer.
A caller that names an agent it may not see gets the answer an agent that does not exist gets, so a
response never confirms that a hidden agent is there. A caller that sees an agent and holds no level
on it is told so.

### What a caller gets

| Surface | An agent the caller may not see | An agent it sees, with no level | Listing |
| --- | --- | --- | --- |
| REST chat and the thread chat routes | `404`, `Agent '<name>' not found`, the answer for an unknown agent | `403`, `Principal '<subject>' holds no level on agent '<name>'` | `GET /api/v1/agents` lists the agents the caller may see |
| AG-UI | `404`, as for an unknown agent | `403` | `GET {prefix}/agents` lists the agents the caller may see |
| A2A | `404` on every route of the agent, card included, as for an agent that is not served | `403` on the message and task routes; the card is still served | `/a2a/catalog` lists the cards the caller may see |
| MCP | The tool is not listed, and a call is answered as a call to an unknown tool | The tool is listed; a call is the tool error `Agent not available` | `tools/list` lists the agents the caller may see |
| Messaging integrations | The platform's error message is delivered | The same | n/a |
| LiveKit realtime | No session is opened; the room gets one error, `Realtime session could not start: ...` | The same | n/a |
| Scheduled tasks | Not created (the chat route's `404`); a task whose owner later loses access is [skipped](./scheduling.md#skipped-occurrences) when it fires | Not created (`403`); skipped when it fires | n/a |

On the HTTP routes a refusal comes before anything is done for the request: no session is loaded, no
thread message is written, and on a streaming route the status is sent before the stream opens. A
request that names no agent runs the default agent, and when the caller may not see that agent the
answer is `400`, `No agent available`, which names no agent.

A listing carries only what the caller is offered. In a catalog entry and on an A2A card, `tools` and
the skills that stand for a tool are narrowed to the ones the caller's level reaches; a skill you
declared yourself, which names no tool, stays. Because the catalog and a card now depend on who asks,
those A2A responses carry `Vary: Authorization`.

### Sessions

With the block, a session belongs to the first authenticated principal that ran in it, and only that
principal continues it. Anyone else who sends its `session_id`, an anonymous caller included, gets a
`403`, `Session '<id>' belongs to another principal`. A session nobody authenticated in has no owner
and stays open. The owner is kept with the session under a key the runtime owns (`ak.owner`), which
application code reads through `session.get_owner()` and cannot write or delete; an owner record that
cannot be read (a stored null included) refuses everyone rather than leaving the session open. A session stored by 0.10.x, which
kept the record under `owner`, is not carried over: it has no owner, and the first authenticated caller
to send its id becomes its owner. Clear the session store when you upgrade if stored sessions must stay
with their owners.

A conversation on a messaging platform or a realtime call is shared by nature: several people post in
one Slack thread. Such a session belongs to the place it started in (the platform and its workspace,
tenant or project) and not to one sender. Anyone from the same place continues it, and a caller from
another workspace, another platform or the REST API does not.

### Scheduled tasks

A task runs as its owner. The owner must hold a level on the task's agent when the task is created,
and is asked about again every time the task fires, since a grant can be taken away in between. An
occurrence the owner may no longer run is not run: it is recorded on the task with the reason and
answered `403`. See [Skipped occurrences](./scheduling.md#skipped-occurrences).

The task keeps its owner as it was when the task was created, groups and roles included, because an
unattended run has no token to read them from again. A group the identity provider later removes is
therefore still on the task. To stop a task, change the grants, which are read each time it fires, or
cancel it.

### Tool policy

A tool policy sets, per agent, which tools each level is offered. It is the `tools` list of the
authorizer's section: `authorization.static.tools`, and likewise under `casbin`, `openfga` and `authzen`.

- **`tiers`** names the lowest level that is offered a tool. A tool with no tier is `read`, except
  OAK's own tools that change something outside the conversation, which declare `write`: the sandbox
  tools, the schedule tools, `write_kb` and `update_agui_state`.
- **`allow`**, when set, is the whole list of tools the agent offers, whatever the level.
- **`deny`** lists tools the agent never offers. It wins over `allow`.

The policy is decided once per run and published. Tools and hooks read it:

```python
from agentkernel.core import AccessLevel, ToolContext

def refund_order(order_id: str) -> str:
    level = ToolContext.get().access_level   # None when no authorization block gates the run
    if level is not None and level < AccessLevel.ADMIN:
        return "Refunds need the admin level."
    ...
```

`Session.get_tool_filter()` returns the whole decision in a hook or a tool: `level`, `allows(name)` and
`reason(name)`, the sentence that says why a tool is refused.

#### Where a denied tool is stopped

On every framework the policy narrows what the catalog and A2A cards list and is published for your
own code to read. Whether OAK also keeps the model from a denied tool depends on the framework the
agent is built with:

| Framework | A denied tool |
|---|---|
| OpenAI Agents SDK | Is not offered to the model, and a call that reaches it is answered with the reason. |
| Pydantic AI | Is not offered to the model, and a call that reaches it is answered with the reason. |
| Claude Agent SDK | Is not offered to the model (`disallowed_tools`), and a call that reaches it is denied with the reason. |
| Microsoft Agent Framework | Is not offered to the model, and a call that reaches it is answered with the reason. A call to a hidden tool bound with `approval_mode="always_require"` is still put to a person first, since MAF asks before any middleware runs, and is refused when the approval arrives. |
| Google ADK | Is still shown to the model; the call is answered with the reason and the tool is not run. |
| CrewAI | Is still shown to the model; the call is blocked and the model reads the reason. |
| LangGraph | Is still shown to the model; the call is answered with the reason and the tool is not run. Only tools bound with `LangGraphToolBuilder` can be gated: a bound tool is checked however it is called, while a node that calls an unbound tool or a plain function itself is outside the gate and the startup check. |
| smolagents | Is still shown to the model; the call is answered with the reason and the tool is not run. |

On a realtime call the OpenAI and Google ADK gates act as on a turn, with two differences. OpenAI's
realtime session answers a denied tool `Tool <name> not found` rather than with the reason. And a call
can have several participants (a LiveKit room), all speaking into one conversation, so the policy is
the room's: a tool is offered only when every participant who has spoken may use it, at the lowest
level among them, and a participant holding no level on the agent leaves the room no tool. Who
spoke last does not matter, so no participant can borrow another's level. A tool still reads the
identity of the participant who spoke last as its principal.

The reason is the sentence `Session.get_tool_filter().reason(name)` gives, for example
`Tool 'refund_order' requires level admin; the current principal has write`. The model reads it as the
tool's result and carries on, so a refusal never fails the run.

What the policy covers is the tools an agent declares when it loads, which are the tools its catalog
entry lists:

- **Tools that exist only inside a run are not offered.** The tools of an MCP server, or of a
  toolset handed over for one run, have no name a policy could offer. On Pydantic AI, Microsoft
  Agent Framework and Google ADK they are left out of, or refused in, a run that has an
  `authorization` block. An OpenAI Agents SDK agent with `mcp_servers`, or with a handoff built by
  hand that does not hold its agent, does not load while the block is configured: the error names
  what could not be gated. A Claude Agent SDK agent's other MCP servers are the exception: they stay
  outside the gate, as the hosted and built-in tools below do.
- **Agents a run can reach.** A run keeps the policy of the agent it started with, whichever agent
  ends up calling a tool. So the tools of the agents it can reach are listed under that agent and
  take their tiers from its policy; state them there. That covers the agents an OpenAI agent hands
  off to or uses as tools, the sub-agents, workflow nodes and agent tools under a Google ADK root,
  and the coworkers of a CrewAI agent that may delegate.
- **Moves between agents are not gated.** An OpenAI handoff, an ADK transfer to another agent, the
  tools CrewAI adds for delegation and a call to a smolagents managed agent are how a run moves, not
  tools you declared, so a policy cannot deny them. Nor is smolagents' `final_answer`, which ends a
  run. The tools the run reaches afterwards are gated as above, and a smolagents manager lists the
  tools of its managed agents.
- **Tools OAK cannot gate stop the agent from loading.** With an `authorization` block, a LangGraph
  agent with a tool not bound through `LangGraphToolBuilder` (a `@tool` from LangChain, a
  `StructuredTool` you built), a smolagents code agent that runs its tools in a remote sandbox
  (E2B, Docker, Modal), and an OpenAI Agents SDK agent with a tool the SDK runs in your process
  without a guardrail (a local `ShellTool`, `LocalShellTool`, `ApplyPatchTool`, `ComputerTool` or
  `CustomTool`) fail to load and the error names the tools. A LangGraph tool in a compiled
  subgraph counts too. Rebind the tools with the tool builder or as function tools, or run the code
  agent on the local executor.
- **Hosted and built-in tools are not stopped.** A tool the provider runs (OpenAI's web search, file
  search and code interpreter, Google Search and URL context on ADK), Claude Code's built-in tools
  and the tools of other MCP servers on a Claude agent are outside the gate. The application starts
  and logs a warning naming them; use the framework's own settings for those.
- **A paused call.** A tool that waits for a human's approval is asked about again when the approval
  arrives: if the policy denies it by then, it is not run.

### Policy engines

`static` keeps the grants in the configuration file. When your organisation already writes its policy
somewhere else, name that policy engine as the `type`, and OAK asks it:

| `type` | Where the policy is | How it is asked | Extra |
| --- | --- | --- | --- |
| [`casbin`](#casbin-casbin) | A Casbin policy file, read when the application starts | In the process | `agentkernel[casbin]` |
| [`openfga`](#openfga-openfga) | An OpenFGA store | Over HTTP, one batch of checks per decision | `agentkernel[openfga]` |
| [`authzen`](#authzen-authzen) | Any policy decision point that speaks the OpenID Authorization API 1.0 (AuthZEN), such as Cerbos | Over HTTP | `agentkernel[auth]` |

Only where the grants are written changes. Visibility, the answers a caller gets, sessions, scheduled
tasks and where the block goes are as described above, and an engine's section takes the same `tools`
list as `static` for the [tool policy](#tool-policy).

An engine is asked one kind of question: may this subject do this action on this resource?

| Part | What OAK asks about by default |
| --- | --- |
| Subject | Each name the caller goes by, in the six forms a `static` grant uses: `*`, `authenticated`, `user:<subject>`, `group:<name>`, `role:<name>` and `provider:<name>`. A provider name with colons also goes by each prefix, so a Slack sender is `provider:messaging:slack` and `provider:messaging:`. A messaging or realtime sender and the anonymous caller have no `user:` name. |
| Resource | `agent:<id>`, and `tag:<name>` for each tag the agent carries. |
| Action | A level: `read`, `write` or `admin`. |

The caller holds the highest level the engine says yes to, on the agent or on one of its tags, so a
policy that gives `write` need not give `read` as well. A policy written in these names needs no further
configuration. One that already exists under other names is reached through a
[`mapping`](#an-existing-policy-system).

An engine that cannot answer approves nothing. When it is unreachable, times out or returns an answer
OAK cannot read, the request fails (a `500` on the HTTP routes) and the run does not start. The error
names the engine and the kind of failure (`openfga could not answer: ConnectError`), never a token, an
address or the policy.

### Casbin (`casbin`)

[Casbin](https://casbin.apache.org/) decides inside the application's own process, from a policy file. Install
`agentkernel[casbin]`.

```yaml
authorization:
  type: casbin
  casbin:
    policy: policy.csv                 # the policy file; a relative path is read from the working directory
    model: null                        # a Casbin model of your own; omitted, the model OAK packages
    tools:                             # the tool policy, as under static
      - agent: support-triage
        tiers: {refund_order: admin}
```

```csv
p, group:support, agent:support-triage, write
p, authenticated, tag:help, read
p, provider:messaging:slack, agent:support-triage, read
p, role:operator, agent:support-triage, admin
g, group:sre, role:operator
```

With the packaged model, a `p` rule is `p, <subject>, <resource>, <level>`: the subject holds the level
on the agent or on every agent carrying the tag. A `g` rule gives its first subject whatever its second
holds, so the `sre` group above holds what the `operator` role holds. A rule names one agent or one tag;
to grant every agent, give them a tag in common.

- **The files are read once**, when the application starts. A changed policy needs a restart, and every
  process that carries the block needs the files (bake them into the image, or mount them).
- **A model of your own** is used as it is, as long as its request is `(subject, resource, action)`. A
  model with domains is not supported.
- **One yes is enough.** A caller is asked about under each of its names in turn. In a model of your own
  that has deny rules, a deny therefore refuses only the subject it names: another of the caller's names
  may still be allowed.
- **Cost.** Casbin scans the policy for every question, off the event loop. As a rough guide, working
  out the level of a caller with seven names took about 8 ms over 200 rules and about 65 ms over 2,000
  when it was measured. For a larger policy, use an engine that indexes it.

### OpenFGA (`openfga`)

[OpenFGA](https://openfga.dev/) holds the policy as relationship tuples in a store and is asked over
HTTP. Install `agentkernel[openfga]`. The server must offer batch check (OpenFGA 1.8 or later).

```yaml
authorization:
  type: openfga
  openfga:
    api_url: https://openfga.internal
    store_id: 01HVMMBCMGZNT3SED4Z17ECXCA
    authorization_model_id: null       # omitted, the store's latest model
    api_token_key: OPENFGA_API_TOKEN   # names a secret; omitted, no token is sent
    timeout: 5                         # seconds to wait for one request; a request is not retried
    membership_relation: member        # the relation between a caller and its groups, roles and provider
    tools:                             # the tool policy, as under static
      - agent: support-triage
        tiers: {refund_order: admin}
```

OAK packages a reference model for the default names, as `openfga_model.fga` (and `openfga_model.json`,
the same model in the form the API takes) beside the authorizer in the installed package:
`python -c "from agentkernel.identity import OpenFGAAuthorizer; print(OpenFGAAuthorizer.PACKAGED_MODEL)"`
prints its path. Write it to a store with `fga model write --store-id <id> --file <path>`, then grant
with tuples:

| Grant | User | Relation | Object |
| --- | --- | --- | --- |
| One user | `user:dave` | `write` | `agent:billing` |
| A group | `group:support#member` | `write` | `agent:billing` |
| A role, on every agent tagged `ops` | `role:operator#member` | `admin` | `tag:ops` |
| Anyone a provider authenticated | `provider:oidc#member` | `read` | `agent:faq` |
| Any authenticated caller | `access:authenticated#member` | `read` | `agent:faq` |
| Everyone, anonymous callers included | `user:*` | `read` | `agent:faq` |

- **Memberships come from the request.** The check's user is `user:<subject>`. The caller's groups,
  roles, provider and `access:authenticated` travel with each check as contextual tuples
  (`user:<subject>`, `member`, `group:<name>`), taken from the principal. Nothing is written to the
  store, and you do not copy group memberships into it. OpenFGA accepts at most 100 contextual tuples
  on a request, so a caller with more memberships is refused, not decided on some of them.
- **A caller with no user** (the anonymous caller, a messaging or realtime sender) is asked about as
  `user:%no-user`. Public tuples (`user:*`) and its memberships (its provider, say) still reach it. Never
  write a tuple that names `user:%no-user`: it would grant every such caller.
- **Ids are percent-encoded** where OpenFGA cannot take them: `%`, `:`, `#`, `*`, whitespace and control
  characters. The provider `messaging:slack` is the object `provider:messaging%3Aslack`, and a tuple is
  written under the encoded name. Other characters stay as they are (`user:auth0|64f1`).
- **The model is not checked at startup.** OAK sends nothing to OpenFGA until the first request. A model
  that lacks a type or a relation the questions name fails that request, with OpenFGA's error code in
  the log, and is never read as a refusal.
- **Pin the model** with `authorization_model_id` when a new model should take effect only when you
  say so. Without it, a model written to the store is used at once.
- **One attempt per request.** A request that fails, times out or cannot connect is not retried, so
  an overloaded store is not asked again and the run that needed the decision fails. `timeout` bounds
  each request: a decision of more than 500 checks (a large listing) is sent 50 checks to a request,
  ten requests at a time, so it can take a few times `timeout`.
- **Use `https` when the store takes a token.** A token sent over plain `http` to another host is
  accepted, for a network that encrypts the hop itself, and logged as a warning at startup.

### AuthZEN (`authzen`)

`authzen` asks any policy decision point that implements the
[OpenID Authorization API 1.0](https://openid.net/specs/authorization-api-1_0.html) (AuthZEN), whatever
the product: Cerbos, for one. It needs `agentkernel[auth]`.

```yaml
authorization:
  type: authzen
  authzen:
    pdp_url: https://pdp.internal      # the decision point's base address
    token_key: PDP_TOKEN               # names a secret, sent as a bearer token; omitted, none is sent
    timeout: 5                         # seconds to wait for one request
    batch_size: 50                     # the most evaluations one request carries
    subject_properties:                # the property each fact about the caller is sent as; null leaves it out
      subjects: subjects
      groups: groups
      roles: roles                     # Cerbos reads a caller's roles from cerbos.roles
      provider: provider
      namespace: namespace
      anonymous: anonymous
    tools:                             # the tool policy, as under static
      - agent: support-triage
        tiers: {refund_order: admin}
```

A question is an access evaluation, `POST {pdp_url}/access/v1/evaluation`:

```json
{
  "subject": {
    "type": "user",
    "id": "alice",
    "properties": {
      "subjects": ["*", "authenticated", "user:alice", "group:support", "provider:oidc"],
      "groups": ["support"],
      "roles": [],
      "provider": "oidc",
      "namespace": "https://login.example.com/",
      "anonymous": false
    }
  },
  "resource": {"type": "agent", "id": "support-triage"},
  "action": {"name": "write"}
}
```

Only an answer whose `decision` is `true` approves.

- **The policy decides from the subject and its properties.** `subjects` holds every name the caller
  goes by, which is what a policy written like `static` grants matches on. `groups`, `roles`, `provider`,
  `namespace` and `anonymous` are the principal's own facts. `subject_properties` renames a property to
  what your policy reads (Cerbos takes a caller's roles from `cerbos.roles`, so `roles: cerbos.roles`)
  and leaves one out when set to null.
- **A caller with no user** (the anonymous caller, a messaging or realtime sender) is asked about as the
  subject id `%no-user`, and its platform id is not sent. The policy tells who it is from the
  properties. Do not grant that id: it would grant every such caller.
- **Batches.** The questions of one decision travel together, in requests of at most `batch_size`
  evaluations, to `POST {pdp_url}/access/v1/evaluations`. A decision point without that endpoint (it is
  optional in the specification) is asked one evaluation at a time from its first `404`, `405` or `501`
  on, which is logged once as a warning.
- **What is not read:** the `context` of a decision, the decision point's metadata document (the API is
  asked at its default paths under `pdp_url`) and the search endpoints. A redirect is not followed.
- **Use `https`.** Each request carries who is asking and brings back a decision. Plain `http` to another
  host is accepted, for a network that encrypts the hop itself, and logged as a warning at startup.

### An existing policy system

A policy that already exists has names of its own. A `mapping` in the engine's section gives them, so
OAK asks in your names and you write no second policy:

```yaml
authorization:
  type: openfga
  openfga:
    api_url: https://openfga.internal
    store_id: 01HVMMBCMGZNT3SED4Z17ECXCA
    mapping:
      subject:
        user: "employee:{subject}"
        role: "job_role:{name}"
        group: null                    # null: the policy has no such subject, and it is never asked about
        provider: null
        authenticated: null
      resource:
        agent: "ai_agent:{id}"
        tag: null                      # the policy holds nothing about tags
      levels:
        read: viewer
        write: operator
        admin: owner
```

| Key | Default | Placeholders |
| --- | --- | --- |
| `subject.everyone` | `*` | none |
| `subject.authenticated` | `authenticated` | none |
| `subject.user` | `user:{subject}` | `{subject}`, `{namespace}`, `{provider}` |
| `subject.group` | `group:{name}` | `{name}` |
| `subject.role` | `role:{name}` | `{name}` |
| `subject.provider` | `provider:{name}` | `{name}` |
| `resource.agent` | `agent:{id}` | `{id}` |
| `resource.tag` | `tag:{name}` | `{name}` |
| `levels.read`, `levels.write`, `levels.admin` | `read`, `write`, `admin` | none |

A subject form, `resource.tag` or a level set to null is never asked about. `casbin` and `authzen` take
the defaults as they are. `openfga` names every object as `type:id`, so its defaults for two forms
differ: `subject.everyone` is null (a model grants everyone with its own `user:*` tuples) and
`subject.authenticated` is `access:authenticated`, and every template must begin with a literal type and
a colon. `authzen` sends the user, the agent, the tag and a tool's resource as a type and an id, so it asks
the same of those four templates. Both need `subject.user`. The example above works the same under
`casbin` and `authzen`.

**Let the engine decide tools.** By default an engine answers levels and OAK applies the `tools` list to
them, because an engine denies whatever it holds no rule about, which would refuse every tool nobody
wrote a rule for. Add a `tool` block to the mapping when your policy does hold a rule for each tool:

```yaml
    mapping:
      tool:
        resource: "ai_agent:{agent}"   # default tool:{agent}/{tool}
        action: "{tool}"               # default call
        names:                         # the policy's name for a tool, where it differs
          lookup_invoice: can_view_invoices
          refund: can_refund
```

- The caller's level on the agent is asked first. A caller with no level is offered no tool, whatever
  the engine holds about the tool.
- Each tool is then one question, on the tool's resource and action. A no is answered
  `Tool 'refund' is refused by the openfga policy`.
- OAK's own tools that declare a tier (the sandbox and schedule tools, `write_kb` and
  `update_agui_state`) keep it: the level decides them, not the engine.
- A `tools` list beside `mapping.tool` stops the application. One of the two decides.

[`examples/api/authorization/existing-model`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/existing-model) plugs OAK into an OpenFGA model written in an enterprise's own
names through this `mapping`. A policy system that is none of the three is reached with a short class of
your own, as [`examples/api/authorization/custom-engine`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/custom-engine) reaches a policy service no built-in speaks: see
[Bring your own authorizer](#bring-your-own-authorizer).

### Startup checks

The policy is checked when the application starts, so a mistake does not wait for the request it
would have affected:

- A key the block does not take, a subject that is not one of the six forms, or a level outside the
  three stops the application with an error that names the entry, for example
  `authorization.static.grants[2]`.
- A tool policy that names a tool its agent does not have stops the application, with the tools the
  agent does have. A misspelt `deny` would otherwise deny nothing.
- An agent with tools OAK cannot gate (a LangGraph tool not bound with `LangGraphToolBuilder`, the
  tools of a smolagents code agent on a remote executor, an OpenAI agent's `mcp_servers`, a handoff
  that does not hold its agent or an SDK tool that runs in the process) stops the application,
  naming the tools.
- A [policy engine](#policy-engines)'s settings are checked the same way, with nothing sent to the
  engine. Its section must be present and its extra installed. A Casbin model or policy file must
  exist and load, every policy line must be of a rule type the model defines (Casbin itself drops such
  a line without a word), every rule must have as many values as its definition takes (a `g` row with a
  value too many would still grant the role), and the model must answer a `(subject, resource, action)`
  question. An OpenFGA `api_url` must be an `http` or `https` address with no credentials in it (an
  address with an `@` in it is never repeated in the error), its
  `store_id` a valid id, and each level's name a relation OpenFGA can hold. An AuthZEN `pdp_url` must
  be an `http` or `https` address with no credentials in it. A token secret an engine names must exist
  and not be empty, a `mapping` template may use only its own placeholders, and `tools` may not sit
  beside `mapping.tool`. The error names the setting, for example `authorization.casbin.policy`.
- A grant that names an agent id or a tag no agent carries, and a `role:` subject with no role mapper
  configured, are logged as warnings: they match nothing today. So are an agent's hosted and
  built-in tools, which the tool policy does not reach, and a `mapping.tool.names` entry for a tool no
  registered agent has.
- What a policy engine holds is not read back. A rule for an agent that does not exist is not
  reported, and an OpenFGA model or a decision point that cannot answer the questions shows on the
  first request, which fails.

### Where the block goes

Put the same `authorization` block in the configuration of every process. The process that runs the
agents is where the decision is enforced, for every run and whatever route the request took. The
process that accepts requests answers early from the same policy: it filters the listings, and it
refuses a request before queueing it when its [agent registry](../core-concepts/configuration.md#agent-registry)
knows the agents. Where that process knows no agent at all, or the request arrives another way (a
WebSocket frame, a messaging webhook), the runner's refusal is the one the caller gets.

A [policy engine](#policy-engines) has to be within reach of each of those processes as well: the Casbin
files in every image, and the address of the OpenFGA server or the decision point, with the secret
that holds its token, in every environment.

A handoff from one agent to another inside a framework is not a new request. The level is checked for
the agent a request enters by.

### Bring your own authorizer

`type` also takes a dotted path to an `Authorizer` subclass, for a policy held somewhere else. The
class is handed the whole block, with its own settings in `config.model_extra`, and answers two
questions:

```yaml
authorization:
  type: my_app.authz.TeamAuthorizer
  team_service_url: https://teams.internal
```

```python
from agentkernel.core import AccessLevel
from agentkernel.identity import Authorizer, Decision

class TeamAuthorizer(Authorizer):
    def __init__(self, config):
        self._url = config.model_extra["team_service_url"]

    async def agent_level(self, principal, agent_id) -> AccessLevel | None:
        """The level the principal holds on the agent, or None for no access."""
        ...

    async def check_tool(self, principal, agent_id, tool) -> Decision:
        """Whether the principal may call the tool; a refusal carries the reason."""
        return Decision(allowed=True)
```

Everything else has a default built on those two: `filter_tools`, `check_tools` (every tool of a run
decided in one call, each with its reason) and `visible_agents` ask them once per item, and a backend
that can answer a whole list at once overrides them. `validate` is where a backend checks its own
policy at startup. An authorizer can be awaited from more than one event loop, so it must not tie a
connection to the first one. `agentkernel.identity.authz.testing.AuthorizerContract` is a reusable
pytest suite for an implementation. `cedar` is a reserved type name for an engine that is not shipped
yet.

**A policy system of your own.** When the policy lives in a system that answers "may this subject do
this action on this resource", subclass `EngineAuthorizer` instead and write that one question. The
class inherits everything a built-in engine does: the levels and the listings asked in batches, the
[`mapping`](#an-existing-policy-system) onto your names, the `tools` policy and engine-decided tools.

```yaml
authorization:
  type: my_app.authz.AcmeAuthorizer
  acme_url: https://policy.internal
  mapping:
    subject: {user: "employee:{subject}"}
    levels: {read: view, write: operate, admin: manage}
```

```python
from agentkernel.identity import EngineAuthorizer, EngineQuestion

class AcmeAuthorizer(EngineAuthorizer):
    name = "acme"   # how errors and refusal reasons name the engine

    def __init__(self, block):
        settings = block.model_extra or {}
        super().__init__(section="authorization", mapping=settings.get("mapping"), tools=settings.get("tools", []))
        self._url = settings["acme_url"]

    async def _allowed(self, question: EngineQuestion) -> bool:
        """May any of question.subjects do question.action on question.resource?"""
        ...
```

`question.subjects` holds the caller's names, each with its `kind` and its `value` in your mapping's
names, and `question.principal` the principal itself, for a system that decides on attributes. Only an
answer that is `True` approves. Raise `AuthorizerError` when the system cannot answer; any other
exception is turned into one that names the engine and the exception's type, and the run does not
start. Override `_allowed_many` when the system answers several questions in one call. To change a tool
decision in a subclass of a built-in authorizer, override `check_tools`, which decides a run's tools in
one go. A rule you add in `check_tool` or `filter_tools` instead is enforced too, in runs and in
listings, at the cost of deciding tool by tool.
`agentkernel.identity.authz.testing.EngineToolContract` covers engine-decided tools, beside
`AuthorizerContract`.

## What each surface does

| Surface | Credential | Without a credential | Refused credential |
| --- | --- | --- | --- |
| REST chat (`/api/v1/chat`, `/api/v1/chat-multipart`; SSE under `rest_streaming`) | `Authorization: Bearer` | Runs anonymous | `401` |
| Conversation threads (`/api/v1/threads`, the thread chat routes) | `Authorization: Bearer` | `401 Authentication required`: a thread belongs to its principal and listing is scoped to the caller | `401` |
| Scheduled tasks (`/api/v1/schedules`, a `schedule` block on a chat request) | `Authorization: Bearer` | `401` on the management routes; a chat request with a `schedule` block is `403` (scheduling requires an authenticated principal) | `401` |
| WebSocket gateway (`/ws`: the Kubernetes gateway tier, a single-process websocket mode) | `?token=<credential>` on the handshake | The socket is accepted, then closed with code `1008` and the reason `Authentication token is required` | Closed with `1008` and `Authentication failed` |
| AWS ECS WebSocket and the Lambda `$connect` | `?token=<credential>` on the handshake | The handshake is refused: `401 Authentication token is required` | `401 Authentication failed` |
| AG-UI | `Authorization: Bearer` | `401`: AG-UI runs an agent on a caller's behalf | `401` |
| MCP | `Authorization: Bearer`, enforced by FastMCP | `401` once an `identity` block exists; open and anonymous without one. With an OpenID-family provider the `401` points at the RFC 9728 resource metadata for `mcp.url` ([MCP guide](../api/mcp-server.md)) | `401` |
| A2A | `Authorization: Bearer` | Runs anonymous | `401` |
| CLI | `--token <credential>` or `AK_CLI_TOKEN` | Runs anonymous | Exits with `Authentication failed` |
| Messaging integrations | The platform's own verification; the webhook routes skip the identity dependency, so a platform token in `Authorization` (Teams) reaches it | A `messaging:<platform>` principal: the platform user id as subject, the workspace or tenant as namespace, platform facts in claims. A webhook whose verification secret is unset (`whatsapp.app_secret`, `messenger.app_secret`, `instagram.app_secret`, `telegram.webhook_secret`) logs a warning and runs its deliveries anonymous | n/a |
| LiveKit realtime | The gateway's own verification | A `realtime:<gateway>` principal | n/a |

Two consequences for request bodies: `user_id` is not a request field any more (a body carrying it is a
`400` with `user_id is not a request field; the acting user comes from the credential`), and the thread
and schedule listings take no `user_id` query parameter: they return the caller's own records. Thread
and task objects still report their owner in a `user_id` field. The thread and schedule handlers
(`AgentThreadRequestHandler`, `ThreadRequestHandler`, `ScheduleRESTRequestHandler`) and
`AGUIRequestHandler` take no arguments and refuse to construct without an `identity` block, as do the
WebSocket modes.

On the routes `RESTAPI` serves, a `401` for a refused bearer token, and the `401 Authentication required`
of a route that needs an authenticated caller, carry `WWW-Authenticate: Bearer`. A WebSocket route of
your own on a router `RESTAPI` mounts goes through the same identity dependency: a refused bearer
header closes the socket with `1008` and the public reason instead.

The sandbox's default principal resolver reads the run principal, so a profile with `identity.mode: user`
runs code as the authenticated caller with no custom resolver. A run for a messaging or realtime sender
(a `messaging:` or `realtime:` principal, whose subject is a platform id) resolves to agent mode like an
anonymous one, so a `user`-mode profile refuses it. A profile left on `agent` mode keeps running as the
agent whoever calls; see the [sandbox guide](./sandbox.md).

## Deployments

The identity block belongs in the configuration of the **process that authenticates**, and the
credential of a static provider reaches that process as an environment variable or a mounted Secret.

- **AWS Lambda** ([guide](../deployment/aws-serverless.md)): the API Gateway authorizer Lambda is one
  line, `handler = APIGatewayAuthorizer().handle`; it authenticates the bearer token through the
  provider and returns an Allow policy whose context carries the principal; a refused, expired or
  malformed token raises `Unauthorized` (a 401 from API Gateway), and a request with no token is a
  Deny (403). The
  request-handler Lambda puts that principal on the chat request; a custom route registered with
  `Lambda.register` reads it with `Lambda.principal(event)`. Webhook routes that carry their own
  verification bypass the authorizer with `APIGatewayAuthorizer(bypass=WebhookRouteMatcher.for_integrations("slack"))`;
  the A2A and MCP routes carry no authorizer at all: the request-handler Lambda authenticates them itself, as on ECS, so its
  `config.yaml` must carry the `identity` block
  ([A2A and MCP on Lambda](../deployment/aws-serverless.md#a2a-and-mcp-on-lambda)).
  For WebSocket APIs the `$connect` Lambda is `handler = WebsocketConnectionHandler.handler`, which
  authenticates `?token=` and stores the principal with the connection; a custom WebSocket route
  registered with `Lambda.register` reads that connection's principal with `Lambda.principal(event)`
  as well. The authorizer module keeps
  its `handler_path` contract and the connections table its `user_id` hash key: the Terraform modules
  are unchanged. With `identity.credentials`, use a shared store (`redis`, `valkey` or `dynamodb`) that
  the request-handler, `$connect` and agent-runner Lambdas can all reach, and give all three the
  `encryption_key` secret. With an `rfc8693` exchanger they each build it too, so all three also need
  the `auth` extra in their package and the secret of the exchanger's default client.
- **AWS ECS** ([guide](../deployment/aws-containerized.md)): the REST service authenticates every
  request; in WebSocket mode the service authenticates the handshake's `?token=`, and custom WebSocket
  routes receive `{"message": ..., "principal": ...}`. With `identity.credentials` in WebSocket mode,
  use a shared store, which the service requires: a frame can reach a task other than the one that took
  the handshake, as it does during every rolling deploy.
- **Kubernetes** ([guide](../deployment/onprem-kubernetes.md)): the io handler and the WebSocket
  gateway build the provider, so a static credential reaches them through the chart's per-tier
  `ioHandler.extraEnv` and `wsGateway.extraEnv` from a Secret, which keeps it off the agent runner;
  the `secretStore` mount reaches only the agent-executing tier. With `identity.credentials`, the
  `encryption_key` secret reaches every tier, since the io handler and the gateway keep tokens and the
  agent runner reads them, and the store is a shared one. The secret of an `rfc8693` exchanger's
  default client reaches every tier as well, since each builds the exchanger and stops at startup
  without it. The `secretStore` mount does not reach the io handler or the gateway, so deliver both
  secrets to those tiers through `ioHandler.extraEnv` and `wsGateway.extraEnv` from a Secret, as a
  static provider's keys are. An agent's own client secret reaches the agent runner only.
- **GCP** ([guides](../deployment/gcp-serverless.md)): API Gateway checks the caller's token, then calls
  Cloud Run with its own token in `Authorization` and forwards the caller's header as
  `X-Forwarded-Authorization`, which the built-in providers do not read. A provider of your own can,
  since `context.headers` carries it: the `openai-auth` examples
  ([containerized](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/gcp-containerized/openai-auth), [serverless](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/gcp-serverless/openai-auth))
  subclass `OIDCIdentityProvider` to verify the forwarded token, keep
  `allow_unauthenticated_invocation = false` so that only callers allowed to invoke the service (the
  gateway's service account, and whoever holds `run.routes.invoke` on it) reach Cloud Run, and grant the
  agents to authenticated callers alone: one of those calling without the gateway, and without an
  `Authorization` header, runs as the anonymous principal and is refused. The
  guides say when the forwarded headers can be trusted. A service called on its Cloud Run URL directly
  reads `Authorization` as any other, as
  [`examples/gcp-containerized/openai-firebase`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/gcp-containerized/openai-firebase) does.

## Migrating from `agentkernel.auth`

The `agentkernel.auth` package (`AuthValidator`, `Authoriser`, the JWT and JWKS validators) and the
handler-level hooks that took them are gone. Authentication is configuration now:

| Before | Now |
| --- | --- |
| `RESTAPI.add_auth_handlers([...])`, `WebSocketGateway.run(auth_validator=...)`, `IOHandler.run(auth_validator=...)` | An `identity` block; `WebSocketGateway.run()`, `IOHandler.run(handlers=[...])` |
| `AgentThreadRequestHandler(authoriser)`, `ThreadRequestHandler(authoriser)`, a schedule handler with an `Authoriser` | `AgentThreadRequestHandler()`, `ThreadRequestHandler()`, `ScheduleRESTRequestHandler()`; ownership is the principal's |
| `AGUIRequestHandler(authoriser)` | `AGUIRequestHandler()` |
| A JWT validator class per deployment | `type: oidc` (or `cognito`, `entra`, `firebase`) |
| A Lambda authorizer that wraps a validator | `handler = APIGatewayAuthorizer().handle` |
| `GCPAuthorizer` | Gone; the API Gateway's own JWT check, and behind it a provider that verifies `X-Forwarded-Authorization` (see [Deployments](#deployments)) |
| `user_id` in request bodies and `?user_id=` on listings | The credential; a body carrying `user_id` is a `400` |
| `acting_user_id` on `Runtime.run` | `principal` on `Runtime.run`, `AgentService.run_multi` and `stream_multi` |
| Custom validation logic | A bring-your-own `IdentityProvider` by dotted path, or a `RoleMapper` |

Threads and scheduled tasks recorded before the change carry a user id without a namespace; recreate
or migrate them outside the system.

## Examples

### Identity providers

- [`examples/api/identity/oidc-keycloak`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/identity/oidc-keycloak)
  : the `oidc` provider against a Keycloak realm the suite starts in docker, realm roles read from
  `realm_access.roles` and turned into roles by a `mapping` role mapper; `config.auth0.yaml` and
  `config.okta.yaml` are the same app on Auth0 and Okta.
- [`examples/api/identity/custom-provider`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/identity/custom-provider)
  : a provider of your own, by dotted path, for signed API keys that yield `kind: service` principals.
- [`examples/aws-serverless/openai-cognito`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-serverless/openai-cognito)
  : the authorizer Lambda on `cognito`; its Terraform creates the user pool, app client, group and test user.
- [`examples/azure-containerized/openai-entra`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/azure-containerized/openai-entra)
  : `entra` on Azure Container Apps; its Terraform registers the API (v2 tokens) and a client to test with.
- [`examples/gcp-containerized/openai-firebase`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/gcp-containerized/openai-firebase)
  : `firebase` in queue mode, Identity Platform's email and password sign-in, the principal reaching the
  tool on the runner.
- [`examples/gcp-containerized/openai-auth`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/gcp-containerized/openai-auth)
  and [`examples/gcp-serverless/openai-auth`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/gcp-serverless/openai-auth)
  : behind API Gateway, a provider of their own that verifies the caller's Google identity token from
  `X-Forwarded-Authorization`.

### The principal in the application

- [`examples/api/identity/principal-in-tools`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/identity/principal-in-tools)
  : tools reading `ToolContext.principal` (with its `actor`) and the session's owner, and a hook reading
  `session.get_principal()`.
- [`examples/api/identity/protocols`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/identity/protocols)
  : an MCP client and an A2A client sending the same bearer token to one agent.
- [`examples/cli/openai-identity`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/cli/openai-identity)
  : the CLI as a signed-in caller, the token in `AK_CLI_TOKEN` or `--token`.
- [`examples/sandbox/identity-provider`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/sandbox/identity-provider)
  : sandboxed code running as the caller with configuration alone (`identity.mode: user`, the default
  resolver), and [`examples/sandbox/identity`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/sandbox/identity) with a custom resolver as the override of the default.

### Authorization

- [`examples/api/authorization/static`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/static), [`examples/api/authorization/casbin`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/casbin),
  [`examples/api/authorization/openfga`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/openfga) and [`examples/api/authorization/authzen`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/authzen)
  : the same policy in each backend's own form, and the same answers for each caller.
- [`examples/api/authorization/existing-model`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/existing-model)
  : an OpenFGA model written in an enterprise's names, reached through a `mapping`, with the tools
  decided by the engine.
- [`examples/api/authorization/custom-engine`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/authorization/custom-engine)
  : an `EngineAuthorizer` subclass for a policy service no built-in speaks.

### Credentials for downstream calls

- [`examples/api/identity/token-exchange`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/identity/token-exchange)
  : a tool calling an orders API with a token Keycloak exchanged for it, the caller's credential kept in
  Redis for the run.

### Deployments on the static provider

These run on the `static` provider with its credential read from the environment: `ALICE_TOKEN` and
`BOB_TOKEN` for the two-user API demos, `DEMO_TOKEN` for the single-user ones, and `DEMO_AUTH_TOKEN` for
the AWS and Kubernetes deployments (a sensitive `demo_auth_token` Terraform variable, or the
`demo-credentials` Secret on Kubernetes).

- [`examples/aws-serverless/openai-auth`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-serverless/openai-auth)
  : the authorizer Lambda on the static provider, with the Auth0 `oidc` configuration documented beside it.
- [`examples/api/thread-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/thread-openai)
  and [`examples/api/multimodal/thread-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/multimodal/thread-openai)
  : two users whose threads stay their own.
- [`examples/api/schedule-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/schedule-openai)
  and [`examples/aws-serverless/schedule-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-serverless/schedule-openai)
  : scheduled tasks owned by the authenticated caller; the serverless one adds an authorizer Lambda and reads the owner with `Lambda.principal`.
- [`examples/api/agui`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/agui),
  [`examples/api/hitl`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/hitl) and
  [`examples/api/a2ui-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/a2ui-openai)
  : single-user API demos, the a2ui frontend sending the bearer token.
- [`examples/aws-containerized/openai-websocket`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-containerized/openai-websocket),
  [`openai-stream`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-containerized/openai-stream),
  [`openai-stream-queue-mode`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-containerized/openai-stream-queue-mode) and
  [`openai-websocket-scalable`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-containerized/openai-websocket-scalable)
  : ECS WebSocket handshakes authenticated with `?token=`, custom routes reading the principal.
- [`examples/aws-containerized/crewai-auth`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-containerized/crewai-auth)
  and [`examples/aws-containerized/openai-schedule`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-containerized/openai-schedule)
  : ECS REST services on the static provider.
- [`examples/aws-serverless/slack-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-serverless/slack-openai)
  : the authorizer with a webhook bypass for Slack's signed deliveries.
- [`examples/aws-serverless/websocket-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-serverless/websocket-openai)
  and [`examples/aws-serverless/streaming-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-serverless/streaming-openai)
  : the `$connect` Lambda on `WebsocketConnectionHandler.handler`.
- [`examples/k8s/openai-queue-mode`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/k8s/openai-queue-mode)
  : the credential delivered through a Secret and the io and gateway tiers' `extraEnv`, sent by the WebSocket and protocol clients.
