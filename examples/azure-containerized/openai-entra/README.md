# Open Agent Kernel on Azure Container Apps with Microsoft Entra ID tokens

This demo runs an agent built with the OpenAI Agents SDK on Azure Container Apps, behind Azure API
Management, for callers holding a Microsoft Entra ID access token issued for the app. Open Agent
Kernel's (OAK) `entra` identity provider validates each token in the app itself, so the agent's tool
and the app's own route see who is calling, and an `authorization` block runs the agent for
authenticated callers only.

Terraform registers the app in your Entra ID tenant next to the deployment: an app registration for
the API, and a test client that calls it as itself.

## What it shows

| Piece | Where | What it does |
| --- | --- | --- |
| `identity.provider.type: entra` | [`config.yaml`](config.yaml) | Validates an Entra ID v2.0 access token: its signature against the tenant's public keys, issuer, audience, expiry and `tid` |
| The tenant and the API's id as environment variables | `environment_variables` in [`deploy/main.tf`](deploy/main.tf) | Fill in the identity block, so `config.yaml` names no tenant |
| `api { requested_access_token_version = 2 }` | `azuread_application.api` in [`deploy/main.tf`](deploy/main.tf) | Makes Entra ID issue v2.0 tokens for the API, the only ones the provider accepts |
| `authorization` with the subject `authenticated` | [`config.yaml`](config.yaml) | Runs the agent for any caller Entra ID authenticated, and for no one else |
| `ToolContext.get().principal` | the `whoami` tool in [`app_agents.py`](app_agents.py) | The caller, inside a tool the agent calls |
| `request.state.principal` | the `whoami` route in [`app.py`](app.py) | The same caller, in a route of the app's own |

## The configuration

```yaml
identity:
  provider:
    type: entra

authorization:
  type: static
  static:
    grants:
      - subjects: [authenticated]
        agents: [assistant]
        level: write
```

The provider needs the tenant and the API's application (client) id, which Terraform knows once it has
registered the API. It passes them to the container as environment variables, which fill in the block
when the configuration loads:

| Variable | Setting | Value |
| --- | --- | --- |
| `AK_IDENTITY__PROVIDER__ENTRA__TENANT_ID` | `identity.provider.entra.tenant_id` | the tenant Terraform signs in to |
| `AK_IDENTITY__PROVIDER__AUDIENCE` | `identity.provider.audience` | the API's application (client) id |

From the tenant, the provider derives the issuer, `https://login.microsoftonline.com/<tenant>/v2.0`,
and the tenant's key set; the token's `tid` must be the tenant, and its `aud` the API's client id. It
accepts **v2.0 tokens only**. Entra ID issues them for an API whose registration sets
`requested_access_token_version = 2`; without it the tokens are v1, carry the issuer
`https://sts.windows.net/<tenant>/`, and every one is refused.

The principal's `subject` is the token's `oid`: the object id of the user, or of the service principal
of an application calling as itself. Its `namespace` is the issuer, its `groups` the `groups` claim
(none here: the registrations configure no group claims), and every other claim (`tid`, `azp`,
`roles`, `scp`, ...) arrives in `claims`. A refused, expired or changed token is answered 401 by the
app; the reason stays in its log.

A request with no token is not refused by the provider: it runs as the anonymous principal, as in
every OAK app. The `authorization` block grants the agent to `authenticated` callers only, so an
anonymous caller is told the agent does not exist (404). To admit only some callers, grant by their
app roles or groups instead (`claims.groups: roles` reads app roles as groups; see the identity and
access guide).

`entra` needs the `auth` extra (PyJWT, cryptography and httpx), which `pyproject.toml` declares.

## Deployed resources

- In Entra ID: the app registration `<prefix>-api` with the identifier URI `api://<client id>` and a
  service principal, and the app registration `<prefix>-test-client` with a service principal and a
  client secret that lapses after 30 days.
- The Container Apps environment and two Container Apps from one image: the edge (`app.py`), which
  authenticates each request and puts each chat request on the Service Bus input queue, and the agent runner
  (`app_agent_runner.py`), which runs the agent. Their container registry, API Management with the chat route
  and `GET /api/v1/whoami`, the Service Bus queues, and an Azure Cache for Redis holding the sessions and the
  replies the edge waits for.

## Prerequisites

- The Azure CLI signed in (`az login`), or the `ARM_*` variables of a service principal, with rights to
  create the resources above in an existing resource group.
- The right to create app registrations in the tenant: the Application Administrator role for a user,
  or the `Application.ReadWrite.OwnedBy` (or `.All`) Microsoft Graph permission for a service
  principal. Terraform's `azuread` provider signs in the same way as `azurerm`.
- Terraform `1.9.5` or higher, and Docker.

## Deploy

1. Set the OpenAI API key, which Terraform passes to the container:
    ```bash
    export TF_VAR_openai_api_key=<OPENAI_API_KEY>
    ```

2. Edit `deploy/terraform.tfvars`: `resource_group_name` (an existing group), `region`,
   `publisher_email` (for API Management) and `prefix`.

3. Deploy:
    ```bash
    cd deploy && ./deploy.sh   # ./deploy.sh local to package a locally built agentkernel
    ```

## Call it

Take a token for the API as the test client (the client credentials flow), and call the agent:

```bash
cd deploy
TOKEN=$(curl -s "https://login.microsoftonline.com/$(terraform output -raw tenant_id)/oauth2/v2.0/token" \
  -d grant_type=client_credentials \
  -d client_id="$(terraform output -raw test_client_id)" \
  --data-urlencode client_secret="$(terraform output -raw test_client_secret)" \
  --data-urlencode scope="$(terraform output -raw api_scope)" \
  | python -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')
URL=$(terraform output -raw agent_invoke_url)

curl -s "$URL" -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"prompt": "Who am I?", "session_id": "s1", "agent": "assistant"}'

curl -s "${URL%/chat}/whoami" -H "Authorization: Bearer $TOKEN"
```

The agent answers with the test client's `oid` as the subject, `provider=entra`, the tenant, and the
test client's id as `client`; the route answers the same as JSON. The same request with no token gets
the 404 of an agent that does not exist.

A user's token works the same way: an application that signs users in asks for the scope
`api://<client id>/.default` (or a delegated scope the API exposes), and the token carries the user's
`oid`. The client credentials flow is used here because it needs no browser.

## Tests

```bash
uv run pytest -s
```

The suite reads what it needs from the stack's Terraform outputs in `deploy/` (or from the environment:
`AK_TEST_ENDPOINT`, `AK_TEST_ENTRA_TENANT_ID`, `AK_TEST_ENTRA_SCOPE`, `AK_TEST_ENTRA_CLIENT_ID`,
`AK_TEST_ENTRA_CLIENT_SECRET`, `AK_TEST_ENTRA_CLIENT_OBJECT_ID`), and is skipped when neither has them.
It takes tokens from the tenant's token endpoint as the test client and asserts:

- that the token is a v2.0 token, and that the `whoami` route reports the client it was issued to: its
  `oid` as the subject (the object id of the test client's service principal), the v2.0 issuer, the
  tenant and the client id;
- that the agent's `whoami` tool reports the same subject and tenant;
- that a request with no token runs as the anonymous principal and is told the agent does not exist;
- that a token Entra ID issued the same client for Microsoft Graph, and a token changed after signing,
  are each answered 401.

Running it calls the deployed agent, which uses the OpenAI key passed to the container.

## Clean up

```bash
cd deploy && terraform destroy
```

This removes the app registrations from the tenant as well.
