# Open Agent Kernel on GCP Cloud Run with Firebase Authentication

This demo runs an agent built with the OpenAI Agents SDK on Cloud Run, in queue mode, for users signed
in with Firebase Authentication. A user signs in with an email and a password and calls the agent with
the id token Firebase issued. Open Agent Kernel's (OAK) `firebase` identity provider validates the
token at the edge, the principal travels with the request through Pub/Sub, and the agent's tool on the
runner sees the same user. An `authorization` block runs the agent for signed-in users only.

Terraform enables Firebase Authentication (as Identity Platform) in the project, with email and
password sign-in, next to the app.

## What it shows

| Piece | Where | What it does |
| --- | --- | --- |
| `identity.provider.type: firebase` | [`config.yaml`](config.yaml) | Validates a Firebase id token: its signature against Google's keys for Firebase, issuer, audience (the project) and expiry |
| The project as an environment variable | `environment_variables` in [`deploy/main.tf`](deploy/main.tf) | Fills in the identity block for both services, so `config.yaml` names no project |
| `authorization` with the subject `authenticated` | [`config.yaml`](config.yaml) | Runs the agent for any signed-in user, and for no one else |
| `ToolContext.get().principal` | the `whoami` tool in [`app.py`](app.py) | The user, inside a tool the agent calls on the runner |
| `request.state.principal` | the `whoami` route in [`app.py`](app.py) | The same user, in a route of the app's own on the edge |

## The configuration

```yaml
identity:
  provider:
    type: firebase

authorization:
  type: static
  static:
    grants:
      - subjects: [authenticated]
        agents: [assistant]
        level: write
```

The provider needs the project, which Terraform passes to both services as
`AK_IDENTITY__PROVIDER__FIREBASE__PROJECT_ID`; it fills in `identity.provider.firebase.project_id` when
the configuration loads. From the project, the provider derives the issuer
(`https://securetoken.google.com/<project>`), the audience (the project) and Google's key set for
Firebase tokens.

The principal's `subject` is the user's uid, its `namespace` the issuer, and every claim (`email`,
`email_verified`, `firebase.sign_in_provider`, custom claims) arrives in `claims`. Firebase has no
built-in role claim, so the groups are read from a `roles` custom claim when the application sets one
(with the Admin SDK's `set_custom_user_claims`). A refused, expired or changed token is answered 401;
the reason stays in the app's log.

The edge authenticates each request, and the request is queued with its principal: the runner trusts
what the edge established and does not see the token. A request with no token runs as the anonymous
principal. The `authorization` block grants the agent to `authenticated` callers only, so the edge
tells an anonymous caller the agent does not exist (404) before anything is queued. Anyone can sign up
with the project's web API key, so `authenticated` here means any user of the project; to admit only
some, grant by a group from the `roles` claim (`group:<role>`) instead.

`firebase` needs the `auth` extra (PyJWT, cryptography and httpx), which `pyproject.toml` declares.

## Call the Cloud Run URL, not the gateway

The Terraform module puts an API Gateway in front of the edge, but this app is called on the edge's
Cloud Run URL (the `service_url` output). The gateway calls Cloud Run with a token of its own in
`Authorization` and moves the caller's to `X-Forwarded-Authorization`. The `firebase` provider reads
`Authorization`, so through the gateway it would see the gateway's token and refuse it. The Cloud Run
URL stays public (`allow_unauthenticated_invocation = true`, the module's default), and the app
authenticates every request itself. The [`openai-auth`](../openai-auth) example shows the other way:
the gateway checks the caller and the app reads the forwarded header with a provider of its own.

## Identity Platform is enabled once per project

`google_identity_platform_config` cannot be deleted: `terraform destroy` removes it from the state and
leaves it in the project, and creating it again fails with "Identity Platform has already been enabled
for this project". So:

- the first deployment in a project creates it (`identity_platform_enabled = false`, the default);
- every later one imports it: set `identity_platform_enabled = true` (in `deploy/terraform.tfvars` or as
  `TF_VAR_identity_platform_enabled=true`).

From then on Terraform owns the project's sign-in settings: email and password, and nothing else. On a
project whose Firebase Authentication other apps use, read the plan before applying: a sign-in method
enabled there and absent here (anonymous, phone) would be turned off.

## Deployed resources

- Identity Platform (Firebase Authentication) with email and password sign-in, and the Identity Toolkit
  API enabled.
- The edge and the agent runner on Cloud Run, Pub/Sub topics between them, Memorystore Redis for
  replies and sessions, an API Gateway, a VPC and its connector, as in the
  [`openai-auth`](../openai-auth) example.

## Prerequisites

- The gcloud CLI signed in, with rights to create the resources above in an existing project with
  billing enabled (Identity Platform requires it).
- The Pub/Sub API (`pubsub.googleapis.com`) enabled in the project.
- Terraform `1.9.5` or higher, and Docker.

## Deploy

1. Edit `deploy/terraform.tfvars`: `project_id`, `region` and `prefix`. Set
   `identity_platform_enabled = true` if Identity Platform is already enabled in the project.

2. Deploy (`deploy.sh` passes `OPENAI_API_KEY` to Terraform):
    ```bash
    export OPENAI_API_KEY=<OPENAI_API_KEY>
    cd deploy && ./deploy.sh   # ./deploy.sh local to package a locally built agentkernel
    ```

## Call it

Sign a user up with the project's web API key, then call the agent and the route:

```bash
cd deploy
KEY=$(terraform output -raw firebase_api_key)
TOKEN=$(curl -s "https://identitytoolkit.googleapis.com/v1/accounts:signUp?key=$KEY" \
  -H 'content-type: application/json' \
  -d '{"email": "someone@example.com", "password": "a-long-password-1", "returnSecureToken": true}' \
  | python -c 'import json, sys; print(json.load(sys.stdin)["idToken"])')
URL=$(terraform output -raw service_url)

curl -s "$URL/api/v1/chat" -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"prompt": "Who am I?", "session_id": "s1", "agent": "assistant"}'

curl -s "$URL/custom/whoami" -H "Authorization: Bearer $TOKEN"
```

A user who already exists signs in with `accounts:signInWithPassword` and the same body. The agent
answers with the user's uid as the subject, `provider=firebase` and the email; the route answers the
same as JSON. A web or mobile app signs users in with the Firebase SDK and sends
`await user.getIdToken()` the same way.

## Tests

```bash
uv run pytest -s
```

The suite reads what it needs from the stack's Terraform outputs in `deploy/` (or from the environment:
`AK_TEST_FIREBASE_SERVICE_URL`, `AK_TEST_FIREBASE_PROJECT_ID`, `AK_TEST_FIREBASE_API_KEY`), and is
skipped when neither has them. It signs a user of its own up through the Identity Toolkit REST API,
deletes it at the end, and asserts:

- that the `whoami` route reports the user the token names: its uid, the project's issuer, its email,
  and `password` as the sign-in provider;
- that the agent's `whoami` tool, on the runner behind Pub/Sub, reports the same uid and email;
- that a request with no token runs as the anonymous principal and is told the agent does not exist;
- that a token changed after signing is answered 401.

Running it calls the deployed agent, which uses the OpenAI key passed to Cloud Run.

## Clean up

```bash
cd deploy && terraform destroy
```

Identity Platform stays enabled in the project, and the users signed up there stay; delete them in the
console (Authentication, Users) if you no longer need them.
