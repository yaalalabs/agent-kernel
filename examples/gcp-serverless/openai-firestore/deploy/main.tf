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
  product_display_name = "AK OpenAI Firestore Serverless Example"
  region               = var.region
  container_port       = 8000

  # Firestore for session storage (GCP equivalent of DynamoDB)
  create_firestore_database = true

  # Defining custom API endpoints
  gateway_endpoints = [
    {
      path           = "app"
      method         = "GET"
      overwrite_path = "/app"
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
}
