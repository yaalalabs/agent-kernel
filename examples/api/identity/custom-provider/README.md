# Open Agent Kernel: a bring-your-own identity provider

This demo authenticates callers with a provider that Open Agent Kernel (OAK) does not ship: signed
API keys for services. The provider is one class in [`provider.py`](provider.py), selected by its
dotted path in `config.yaml`. Every surface then authenticates through it, and `app.py` contains no
authentication code.

Reach for this when your callers hold a credential no built-in provider validates. An issuer that
speaks OpenID Connect (Auth0, Keycloak, Okta, Google) needs no class at all: it is a configuration of
the built-in `oidc` provider, shown in [`../oidc-keycloak`](../oidc-keycloak).

## How it works

```yaml
identity:
  provider:
    type: provider.ApiKeyProvider           # a dotted path: OAK imports provider.py and builds the class
    signing_secret: API_KEY_SIGNING_SECRET  # the provider's own settings follow; OAK passes them through
    key_issuer: acme-keys
    keys:
      reporting: {tier: gold}
      nightly-sync: {tier: standard}
  role_mapper:
    type: mapping
    claims: [tier]
    mapping:
      gold: [priority]
      standard: [batch]
```

- **The contract.** `ApiKeyProvider` subclasses `IdentityProvider`, sets a `name`, and implements
  `authenticate(credential, context)`: return a `Principal` for a credential it accepts, raise
  `AuthenticationError` for any other. The reason it gives is written to the server's log, and the
  caller is told only `Unauthorized`.
- **Its settings.** The class is built with the whole `identity.provider` block and reads the keys
  OAK does not define (`signing_secret`, `key_issuer`, `keys`) from `config.model_extra`.
- **The credential.** A key is `ak_<key id>_<signature>`, an HMAC-SHA256 of the key id under a
  signing secret. The secret is resolved through OAK's secret capability when the app starts, so it
  is never written in `config.yaml`, and a missing one stops the app before it serves a request. A
  key is revoked by removing its id from `keys`.
- **How a key travels.** As the bearer token of the request (`Authorization: Bearer ak_...`). That
  header is the one credential every OAK surface reads, so the provider keeps the default bearer
  security scheme, which is also what an A2A agent card of this app would advertise.
- **What it vouches for.** A `kind: service` principal: the key id as `subject`, the key issuer as
  `namespace`, and the key's facts as `claims`. It never sets `roles`. The configured `role_mapper`
  derives them, here from the `tier` claim.

## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Start the app with a signing secret, and mint a key for one of the listed key ids:

    export OPENAI_API_KEY=<OPENAI_API_KEY>
    export API_KEY_SIGNING_SECRET=<a long random value>
    python app.py

    # in another shell, with the same API_KEY_SIGNING_SECRET exported
    KEY=$(python provider.py reporting)
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H "Authorization: Bearer $KEY" \
      -d '{"prompt": "Call the whoami tool.", "session_id": "s1", "agent": "assistant"}'

The agent answers with the service principal the key authenticated, with the role its tier grants.

## Tests

    uv run pytest -s

`app_test.py` checks the provider at two levels. `TestApiKeyProviderContract` runs it through
`agentkernel.identity.provider.testing.IdentityProviderContract`, the conformance suite OAK ships
for any provider: subclass it, supply a provider, a credential it accepts and some it must refuse.
Those tests need no app and no model. The remaining tests start `app.py` and send keys over HTTP;
they need `OPENAI_API_KEY` exported.
