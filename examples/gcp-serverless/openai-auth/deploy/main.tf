module "serverless_agents" {
  source  = "open-agent-kernel/ak-serverless/google"
  version = "0.10.2"

  providers = { google = google, google-beta = google-beta, docker = docker }
  # Basic Cloud Run configuration
  project_id           = var.project_id
  prefix               = var.prefix
  package_path         = "../dist"
  memory               = "512Mi"
  timeout              = 120
  backend_deadline     = 110
  create_redis_cluster = true
  product_display_name = "AK OpenAI Auth Serverless Example"
  region               = var.region
  container_port       = 8000

  # Custom API endpoints. `overwrite_path` is the path on Cloud Run, where the routes app.py adds with
  # RESTAPI.add are served under the custom router prefix, `/custom` by default (api.custom_router_prefix).
  gateway_endpoints = [
    {
      path           = "app"
      method         = "GET"
      overwrite_path = "/custom/app"
    },
    {
      path           = "app_info"
      method         = "POST"
      overwrite_path = "/custom/app_info"
    },
    {
      path           = "whoami"
      method         = "GET"
      overwrite_path = "/custom/whoami"
    }
  ]

  # Queue mode (the module's default): this service is the edge, and Pub/Sub pushes each request
  # to a second, private agent-runner service built from the same image.
  agent_runner = {
    command = ["python", "-c", "from app import runner; runner()"]
  }

  # Environment variables passed to Cloud Run
  environment_variables = {
    "OPENAI_API_KEY" = var.openai_api_key
  }

  # Block direct Cloud Run access — all traffic must go through the API Gateway.
  # The gateway_invoker IAM binding is created automatically to keep the gateway working.
  allow_unauthenticated_invocation = false

  # JWT authorizer — GCP equivalent of AWS Lambda Authorizer.
  # API Gateway (ESPv2) validates Google Identity Tokens before forwarding to Cloud Run.
  # Clients must pass: Authorization: Bearer $(gcloud auth print-identity-token --audiences=<service_url>)
  authorizer = {
    issuer   = "https://accounts.google.com"
    jwks_uri = "https://www.googleapis.com/oauth2/v3/certs"
    # User identity tokens from `gcloud auth print-identity-token` use the gcloud SDK client ID as audience.
    # For service-to-service auth (service account tokens), use the Cloud Run service URL instead.
    audiences = ["32555940559.apps.googleusercontent.com"]
  }
  # The gateway then calls Cloud Run with a token of its own and forwards the caller's header as
  # X-Forwarded-Authorization. The identity block of config.yaml names the same issuer and audience, and
  # checks that forwarded token again in the app (provider.py), so the app knows who is calling.

}
