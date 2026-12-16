# Firebase Authentication, as Identity Platform: users sign up and sign in with an email and a password, and
# get an id token the app's identity block validates.
resource "google_project_service" "identitytoolkit" {
  project            = var.project_id
  service            = "identitytoolkit.googleapis.com"
  disable_on_destroy = false # other apps of the project may sign their users in through it
}

# Identity Platform is enabled once per project and is never disabled: `terraform destroy` removes the
# configuration from the state and leaves it in the project. Where it is already enabled (any deployment
# after the first), set identity_platform_enabled = true, and Terraform imports it instead of creating it.
import {
  for_each = var.identity_platform_enabled ? toset(["config"]) : toset([])
  to       = google_identity_platform_config.auth
  id       = "projects/${var.project_id}/config"
}

# The project's sign-in settings, which Terraform owns from here on: email and password, nothing else.
resource "google_identity_platform_config" "auth" {
  project = var.project_id

  sign_in {
    allow_duplicate_emails = false
    email {
      enabled           = true
      password_required = true
    }
  }

  depends_on = [google_project_service.identitytoolkit]
}

module "containerized_agents" {
  source  = "open-agent-kernel/ak-containerized/google"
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
  product_display_name = "AK OpenAI Firebase Containerized Example"
  region               = var.region
  container_port       = 8000

  # Queue mode (the module's default): this service is the edge, and Pub/Sub pushes each request
  # to a second, private agent-runner service built from the same image.
  agent_runner = {
    command = ["python", "-c", "from app import runner; runner()"]
  }

  # Clients call the edge's Cloud Run URL (output service_url) with their Firebase id token. The module's API
  # Gateway calls Cloud Run with a token of its own and moves the caller's to X-Forwarded-Authorization, so
  # the firebase provider, which reads Authorization, is reached directly instead. The Cloud Run URL stays
  # public (the module's default) and every request is authenticated in the app.
  allow_unauthenticated_invocation = true

  # Passed to both services. The project fills in the identity block of config.yaml.
  environment_variables = {
    "OPENAI_API_KEY"                              = var.openai_api_key
    "AK_IDENTITY__PROVIDER__FIREBASE__PROJECT_ID" = var.project_id
  }
}
