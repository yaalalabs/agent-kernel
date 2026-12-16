"""Authorizer Lambda: authenticates the bearer token of every request through the identity provider.

There is no code to write. `config.yaml` names the provider, `cognito`, and Terraform passes the user pool's
region and id and the app client id to this Lambda as environment variables (deploy/main.tf). An access token
the pool issued for that app client yields an Allow policy whose context carries the principal, which the
request-handler Lambda puts on the request; anything else is a Deny.
"""

from agentkernel.aws import APIGatewayAuthorizer

handler = APIGatewayAuthorizer().handle
