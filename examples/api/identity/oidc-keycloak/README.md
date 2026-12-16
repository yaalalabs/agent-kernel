# Open Agent Kernel: validating tokens of a real OpenID Connect issuer (Keycloak)

This demo authenticates callers with tokens issued by a real identity provider. Open Agent Kernel
(OAK) ships one `oidc` provider for every OpenID Connect issuer: you give it the issuer and the
audience, and it discovers the issuer's signing keys and validates each token's signature, issuer,
audience and expiry. Nothing in `app.py` names an issuer or touches a token.

The issuer here is a Keycloak that runs in Docker with a realm imported at start-up, so the whole
flow runs on your machine: take a token from Keycloak, call the agent with it, and the agent's
`whoami` tool reports the principal the token authenticated. The same app runs on Auth0 or Okta by
swapping the configuration file.

## Supported providers

| Provider | `identity.provider.type` | Where to see it |
| --- | --- | --- |
| Keycloak | `oidc` | This example ([`config.yaml`](config.yaml)) |
| Auth0 | `oidc` | [`config.auth0.yaml`](config.auth0.yaml), below; also [`aws-serverless/openai-auth`](../../../aws-serverless/openai-auth) |
| Okta | `oidc` | [`config.okta.yaml`](config.okta.yaml), below |
| Any other OpenID Connect issuer | `oidc` | The same block with that issuer's values |
| Amazon Cognito | `cognito` | [Identity and access: Amazon Cognito](https://openagentkernel.ai/docs/advanced/identity-and-access#amazon-cognito-cognito) |
| Microsoft Entra ID | `entra` | [Identity and access: Microsoft Entra ID](https://openagentkernel.ai/docs/advanced/identity-and-access#microsoft-entra-id-entra) |
| Firebase Authentication | `firebase` | [Identity and access: Firebase Authentication](https://openagentkernel.ai/docs/advanced/identity-and-access#firebase-authentication-firebase) |
| Static credentials (development, tests, services) | `static` | [`../principal-in-tools`](../principal-in-tools) |
| A provider of your own | a dotted path | [`../custom-provider`](../custom-provider) |

## The Keycloak setup

[`docker-compose.yaml`](docker-compose.yaml) starts Keycloak in development mode and imports
[`keycloak/realm.json`](keycloak/realm.json):

- the realm `ak`, with the realm roles `ops` and `finance`;
- the client `ak-api`, which users sign in through. An audience mapper on it adds `ak-api` to the
  `aud` claim of its access tokens, which is how a token says it was issued for this API;
- the client `other-app`, with no such mapper: its tokens are valid tokens of the realm that are not
  for this API;
- the users `alice` (password `alice-password`, role `ops`) and `bob` (`bob-password`, `finance`).

[`config.yaml`](config.yaml) is all the app needs to trust that realm:

```yaml
identity:
  provider:
    type: oidc
    issuer: http://localhost:8080/realms/ak
    audience: ak-api
    claims:
      groups: realm_access.roles
  role_mapper:
    type: mapping
    mapping:
      ops: [admin]
      finance: [reader]
```

- `issuer` is compared with the token's `iss`, and is where the signing keys are discovered.
- `audience` must be among the token's `aud`. A token of the realm that was issued for something
  else is refused.
- `claims.groups` is a claim path. Keycloak puts realm roles in a nested claim,
  `realm_access.roles`, and the dotted path reaches into it. They arrive on the principal as
  `groups`: facts the issuer asserted.
- `role_mapper` turns those into roles of your own. The principal's `roles` come only from here.

The `oidc` provider needs the `auth` extra (`agentkernel[auth]`), which `pyproject.toml` declares.

## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Start Keycloak, then the app:

    docker compose up --detach      # the realm is ready when the next command answers
    curl -s http://localhost:8080/realms/ak/.well-known/openid-configuration

    export OPENAI_API_KEY=<OPENAI_API_KEY>
    python app.py

From another shell, sign in as alice and call the agent with her token:

    TOKEN=$(curl -s http://localhost:8080/realms/ak/protocol/openid-connect/token \
      -d grant_type=password -d client_id=ak-api -d username=alice -d password=alice-password \
      | python -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')

    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H "Authorization: Bearer $TOKEN" \
      -d '{"prompt": "Call the whoami tool.", "session_id": "s1", "agent": "assistant"}'

The answer names alice's subject (her Keycloak user id), the realm as her namespace, `ops` among her
groups and `admin` as her role. Stop Keycloak with `docker compose down --volumes`.

The password grant is used here because it needs no browser. A real client signs users in with the
authorization code flow; the token it ends up with is validated in exactly the same way.

## The same app on Auth0 or Okta

Select a configuration file with `AK_CONFIG_PATH_OVERRIDE`; `app.py` does not change.

    AK_CONFIG_PATH_OVERRIDE=config.auth0.yaml python app.py
    AK_CONFIG_PATH_OVERRIDE=config.okta.yaml python app.py

Both files carry placeholders for your own tenant. They are configurations to adapt: the test suite
in this directory runs against Keycloak only, since no Auth0 or Okta tenant exists for it to use.

**Auth0** ([`config.auth0.yaml`](config.auth0.yaml))

- `issuer` is the tenant domain as a URL **with its trailing slash** (`https://<tenant>.<region>.auth0.com/`),
  which is how Auth0 writes `iss`. A custom domain works the same way.
- `audience` is the Identifier of the API you registered in Auth0.
- Auth0 only adds custom claims that are namespaced, so `claims.groups` is a URL-shaped claim name
  such as `https://ak-api.example.com/roles`, set by an Action. A claim name with dots in it is read
  as one name first, so this works as written.
- Get a token to test with from the tenant's token endpoint, for example with the client credentials
  of a machine-to-machine application authorised for the API:

      curl -s --request POST https://<tenant>.<region>.auth0.com/oauth/token \
        -H 'content-type: application/json' \
        -d '{"client_id": "...", "client_secret": "...", "audience": "<API identifier>", "grant_type": "client_credentials"}'

**Okta** ([`config.okta.yaml`](config.okta.yaml))

- `issuer` is the issuer of the authorization server that issues the tokens, for example
  `https://<org>.okta.com/oauth2/default`.
- `audience` is that authorization server's Audience setting.
- `claims.groups` names a Groups claim you add to the access token on that authorization server.
- Get a token to test with from `<issuer>/v1/token`, for example with the client credentials of a
  service application and a custom scope you defined on the authorization server:

      curl -s --request POST https://<org>.okta.com/oauth2/default/v1/token \
        -u '<client id>:<client secret>' \
        -d grant_type=client_credentials -d scope=<your custom scope>

A token from a client-credentials flow is the application's own, not a user's: its subject is the
application, and it carries groups only if you add them for it.

## Tests

    uv run pytest -s

The suite starts Keycloak with `docker compose`, waits for the realm, starts `app.py`, and takes
tokens from the realm's token endpoint. It asserts that alice and bob each reach the tool as
themselves with the right groups and roles, and that three kinds of token are refused with a `401`:
one changed after it was signed, one from another realm of the same Keycloak, and one of this realm
that was not issued for this API.

It needs `OPENAI_API_KEY` exported and a running Docker daemon, and is skipped without Docker. If a
Keycloak already serves the realm on `localhost:8080`, the suite uses it and leaves it running.
