# Open Agent Kernel on AWS Lambda with Amazon Cognito sign-in

This demo runs an agent built with the OpenAI Agents SDK on AWS Lambda, behind API Gateway, for the
users of an Amazon Cognito user pool. A user signs in to the pool and calls the agent with the access
token Cognito issued. The API Gateway authorizer validates that token with Open Agent Kernel's (OAK)
`cognito` identity provider, and the agent's tool and the app's own route see who is calling: the
user's subject, username and Cognito groups.

Terraform creates the user pool next to the app: an app client, a group `ops`, and a test user in it.

## What it shows

| Piece | Where | What it does |
| --- | --- | --- |
| `identity.provider.type: cognito` | [`config.yaml`](config.yaml) | Validates a Cognito access token: its signature against the pool's public keys, issuer, expiry, `token_use` and `client_id` |
| The pool's coordinates as environment variables | `local.identity_env` in [`deploy/main.tf`](deploy/main.tf) | Fill in the identity block for every Lambda, so `config.yaml` names no pool |
| The authorizer Lambda | [`lambda_auth.py`](lambda_auth.py) | `APIGatewayAuthorizer().handle`: no code of its own |
| `ToolContext.get().principal` | the `whoami` tool in [`lambda_agent_runner.py`](lambda_agent_runner.py) | The signed-in user, inside a tool the agent calls |
| `Lambda.principal(event)` | the `whoami` route in [`lambda_request_handler.py`](lambda_request_handler.py) | The same user, in a route of the app's own |

## The configuration

```yaml
identity:
  provider:
    type: cognito
    cognito:
      token_use: access   # the default; `id` accepts id tokens instead
```

The provider needs the pool's region and id and the app client id, which exist only once the pool is
created. Terraform passes them to the Lambdas as environment variables, which fill in the block when
the configuration loads:

| Variable | Setting | Value |
| --- | --- | --- |
| `AK_IDENTITY__PROVIDER__COGNITO__REGION` | `identity.provider.cognito.region` | the pool's region |
| `AK_IDENTITY__PROVIDER__COGNITO__USER_POOL_ID` | `identity.provider.cognito.user_pool_id` | the pool's id |
| `AK_IDENTITY__PROVIDER__AUDIENCE` | `identity.provider.audience` | the app client id |

They go to the request handler as well as to the authorizer: every Lambda loads `config.yaml`, and the
configuration refuses a `cognito` provider that names no pool.

From the token, the provider derives the issuer (`https://cognito-idp.<region>.amazonaws.com/<pool id>`)
and the pool's key set. A Cognito access token carries no `aud` claim: its `client_id` is checked
against the audience instead, and `token_use` must be `access`. So an id token of the same user,
signed with the same key, is refused. The principal's `subject` is the token's `sub`, its `namespace`
the issuer, its `groups` the `cognito:groups` claim, and every other claim (`username`, `client_id`,
`scope`, ...) arrives in `claims`. A refused, expired or changed token gets a 401 from API Gateway; a
request with no token is denied. The provider's reason stays in the authorizer's logs.

`cognito` needs the `auth` extra (PyJWT, cryptography and httpx), which `pyproject.toml` declares and
the authorizer package carries.

## Deployed resources

- The Cognito user pool `<prefix>-users`, its app client `<prefix>-api` (a public client with the
  `USER_PASSWORD_AUTH` flow), the group `ops`, and the user `test-user` in it with a generated
  password.
- Four Lambdas: the request handler, which puts each chat request on the SQS input queue; the agent runner,
  which runs the agent; the response handler, which stores each reply where the request handler waits for it;
  and the authorizer.
- The SQS input and output queues.
- An API Gateway with the chat route and `GET /api/v1/whoami`.
- The Redis cluster and the VPC of the `openai` example, shared: it holds the sessions and the replies.

## Prerequisites

- The AWS CLI configured with credentials that can create Lambda, API Gateway and Cognito resources.
- Terraform `1.9.5` or higher.
- The `openai` example deployed first: it creates the Redis cluster and the VPC this one uses.

## Deploy

1. Deploy the `openai` example, then read its network settings:
    ```bash
    cd ../openai/deploy && ./deploy.sh
    terraform output vpc_id
    terraform output private_subnet_ids
    terraform output request_handler_security_group_id
    ```

2. Store the OpenAI API key in SSM Parameter Store (`<prefix>` is `prefix` in `deploy/terraform.tfvars`)
   and set the network variables:
    ```bash
    aws ssm put-parameter --name "/ak/<prefix>/openai_api_key" \
        --type SecureString --value "$OPENAI_API_KEY" --overwrite
    export TF_VAR_vpc_id=<VPC_ID_FROM_OPENAI>
    export TF_VAR_private_subnet_ids='["<SUBNET_ID_1>", "<SUBNET_ID_2>"]'
    export TF_VAR_request_handler_security_group_id=<SG_FROM_OPENAI>   # optional
    ```

3. Deploy:
    ```bash
    cd deploy && ./deploy.sh   # ./deploy.sh local to package a locally built agentkernel
    ```

## Call it

Sign in as the test user and call the agent with the access token:

```bash
cd deploy
CLIENT_ID=$(terraform output -raw cognito_client_id)
TOKEN=$(aws cognito-idp initiate-auth --region "$(terraform output -raw cognito_region)" \
  --auth-flow USER_PASSWORD_AUTH --client-id "$CLIENT_ID" \
  --auth-parameters "USERNAME=test-user,PASSWORD=$(terraform output -raw test_password)" \
  --query AuthenticationResult.AccessToken --output text)
URL=$(terraform output -raw agent_invoke_url)

curl -s "$URL" -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"prompt": "Who am I?", "session_id": "s1", "agent": "assistant"}'

curl -s "${URL%/chat}/whoami" -H "Authorization: Bearer $TOKEN"
```

The agent answers with the user's subject, `provider=cognito`, `groups=ops` and `username=test-user`;
the route answers the same as JSON. To give more users access, add them to the pool (the console, or
`aws cognito-idp admin-create-user`), and to a group when the app should tell them apart.

The password flow is used here because it needs no browser. A real client signs users in with the
Cognito hosted UI or the authorization code flow; the access token it gets is handled the same way.

## Tests

```bash
uv run pytest -s
```

The suite reads what it needs from the stack's Terraform outputs in `deploy/` (or from the environment:
`AK_TEST_ENDPOINT`, `AK_TEST_COGNITO_REGION`, `AK_TEST_COGNITO_CLIENT_ID`, `AK_TEST_COGNITO_USERNAME`,
`AK_TEST_COGNITO_PASSWORD`), and is skipped when neither has them. It signs the test user in with
`InitiateAuth` and asserts:

- that the `whoami` route reports the user the token names: its `sub`, the pool's issuer, the group
  `ops`, the username and the app client;
- that the agent's `whoami` tool reports the same subject and group;
- that a request with no token is refused, and that the user's id token and an access token changed
  after signing are each answered 401.

Running it calls the deployed agent, which uses the OpenAI key stored in SSM.

## Clean up

```bash
cd deploy && terraform destroy
```
