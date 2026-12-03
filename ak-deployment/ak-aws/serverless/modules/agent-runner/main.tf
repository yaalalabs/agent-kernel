locals {
  agent_runner_function_name            = var.agent_runner.function_name
  agent_runner_function_description     = var.agent_runner.function_description
  agent_runner_timeout                  = var.agent_runner.timeout
  agent_runner_memory_size              = var.agent_runner.memory_size
  agent_runner_package_path             = var.agent_runner.package_path
  agent_runner_package_type             = var.agent_runner.package_type
  agent_runner_handler_path             = var.agent_runner.handler_path
  agent_runner_layers                   = var.agent_runner.layers
  agent_runner_env_vars                 = var.agent_runner.environment_variables

  queue_input_arn                        = var.queue_config.input_queue_arn
  queue_output_arn                       = var.queue_config.output_queue_arn
  queue_output_url                       = var.queue_config.output_queue_url
  queue_batch_size                       = var.queue_config.batch_size
  queue_batching_window                  = var.queue_config.maximum_batching_window_in_seconds
  queue_input_consumer_max_receive_count = max(1, var.queue_config.input_queue_max_receive_count - 1)
}

resource "aws_iam_policy" "agent_runner_dynamodb_memory_policy" {
  count = var.create_dynamodb_memory_table == true ? 1 : 0
  name  = "${var.prefix}-${local.agent_runner_function_name}-dynamodb"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "dynamodb:DescribeTable",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Query",
          "dynamodb:Scan"
        ]
        Resource = var.dynamodb_memory_table_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agent_runner_dynamodb_memory_attachment" {
  count      = var.create_dynamodb_memory_table == true ? 1 : 0
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = aws_iam_policy.agent_runner_dynamodb_memory_policy[0].arn
}

resource "aws_iam_policy" "agent_runner_dynamodb_multimodal_policy" {
  count = var.create_dynamodb_multimodal_memory_table == true ? 1 : 0
  name  = "${var.prefix}-${local.agent_runner_function_name}-ddb-mm"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "dynamodb:DescribeTable",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Query",
          "dynamodb:Scan"
        ]
        Resource = [
          var.dynamodb_multimodal_memory_table_arn,
          "${var.dynamodb_multimodal_memory_table_arn}/index/*"
        ]
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agent_runner_dynamodb_multimodal_attachment" {
  count      = var.create_dynamodb_multimodal_memory_table == true ? 1 : 0
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = aws_iam_policy.agent_runner_dynamodb_multimodal_policy[0].arn
}

resource "aws_iam_policy" "agent_runner_dynamodb_thread_policy" {
  count = var.create_dynamodb_thread_table == true ? 1 : 0
  name  = "${var.prefix}-${local.agent_runner_function_name}-ddb-thread"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "dynamodb:DescribeTable",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Query",
          "dynamodb:Scan"
        ]
        # No /index/*: list_threads Scans, this table has no GSI.
        Resource = var.dynamodb_thread_table_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agent_runner_dynamodb_thread_attachment" {
  count      = var.create_dynamodb_thread_table == true ? 1 : 0
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = aws_iam_policy.agent_runner_dynamodb_thread_policy[0].arn
}

resource "aws_iam_policy" "agent_runner_dynamodb_cost_ledger_policy" {
  count = var.create_dynamodb_cost_ledger_table == true ? 1 : 0
  name  = "${var.prefix}-${local.agent_runner_function_name}-ddb-cost-ledger"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "dynamodb:DescribeTable",
          "dynamodb:GetItem",
          "dynamodb:PutItem"
        ]
        # One consistent GetItem and one conditional PutItem per user: no index, Query or Scan.
        Resource = var.dynamodb_cost_ledger_table_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agent_runner_dynamodb_cost_ledger_attachment" {
  count      = var.create_dynamodb_cost_ledger_table == true ? 1 : 0
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = aws_iam_policy.agent_runner_dynamodb_cost_ledger_policy[0].arn
}

resource "aws_signer_signing_job" "agent_runner_lambda_signing_job" {
  count = var.is_production && var.agent_runner.package_type == "S3Zip" ? 1 : 0

  profile_name = var.lambda_signer_profile_name

  source {
    s3 {
      bucket  = var.source_bucket
      key     = var.source_key
      version = var.source_version_id
    }
  }

  destination {
    s3 {
      bucket = var.source_bucket
      prefix = "${var.source_key}/signed"
    }
  }

  ignore_signing_job_failure = false
}

data "aws_s3_object" "signed_component_code" {
  count = var.is_production && var.agent_runner.package_type == "S3Zip" ? 1 : 0

  bucket = aws_signer_signing_job.agent_runner_lambda_signing_job[0].signed_object[0].s3[0].bucket
  key    = aws_signer_signing_job.agent_runner_lambda_signing_job[0].signed_object[0].s3[0].key

  depends_on = [aws_signer_signing_job.agent_runner_lambda_signing_job[0]]
}

resource "aws_iam_role" "agent_runner_lambda_role" {
  name = "${var.prefix}-${local.agent_runner_function_name}-lambda-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Action = "sts:AssumeRole"
        Effect = "Allow"
        Principal = {
          Service = "lambda.amazonaws.com"
        }
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agent_runner_basic_execution" {
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "agent_runner_vpc_execution" {
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_iam_policy" "agent_runner_sqs_policy" {
  name = "${var.prefix}-${local.agent_runner_function_name}-sqs"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "sqs:ReceiveMessage",
          "sqs:DeleteMessage",
          "sqs:GetQueueAttributes",
          "sqs:ChangeMessageVisibility"
        ]
        Resource = local.queue_input_arn
      },
      {
        Effect = "Allow"
        Action = [
          "sqs:SendMessage",
          "sqs:GetQueueAttributes"
        ]
        Resource = local.queue_output_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agent_runner_sqs_attachment" {
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = aws_iam_policy.agent_runner_sqs_policy.arn
}

# Scheduling permissions (the create_schedule/update_schedule/delete_schedule agent tools)
resource "aws_iam_policy" "agent_runner_scheduler_policy" {
  count = var.enable_scheduling ? 1 : 0
  name  = "${var.prefix}-${local.agent_runner_function_name}-scheduler"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "ManageSchedules"
        Effect = "Allow"
        Action = [
          "scheduler:CreateSchedule",
          "scheduler:UpdateSchedule",
          "scheduler:DeleteSchedule",
          "scheduler:GetSchedule"
        ]
        Resource = "arn:aws:scheduler:*:${var.account_id}:schedule/${var.schedule_group_name}/*"
      },
      {
        # Scheduler assumes the execution role, so registering a schedule passes it.
        Sid      = "PassSchedulerExecutionRole"
        Effect   = "Allow"
        Action   = ["iam:PassRole"]
        Resource = var.scheduler_execution_role_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agent_runner_scheduler_attachment" {
  count      = var.enable_scheduling ? 1 : 0
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = aws_iam_policy.agent_runner_scheduler_policy[0].arn
}

# Secret resolution: read-only access to this deployment's SSM parameters (AWSSMSecretProvider)
resource "aws_iam_policy" "ssm_secret_policy" {
  count = var.ssm_enabled ? 1 : 0
  name  = "${var.prefix}-${local.agent_runner_function_name}-ssm-secret"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadAKSecrets"
        Effect   = "Allow"
        Action   = ["ssm:GetParameter"]
        Resource = "arn:aws:ssm:${var.region}:${var.account_id}:parameter/ak/${var.prefix}/*"
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "ssm_secret_attachment" {
  count      = var.ssm_enabled ? 1 : 0
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = aws_iam_policy.ssm_secret_policy[0].arn
}

resource "aws_iam_policy" "agent_runner_schedule_store_policy" {
  count = var.create_dynamodb_schedule_table ? 1 : 0
  name  = "${var.prefix}-${local.agent_runner_function_name}-schedule-store"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "dynamodb:DescribeTable",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
        "dynamodb:Scan"
      ]
      # No /index/* : listings Scan, this table has no GSI.
      Resource = var.dynamodb_schedule_table_arn
    }]
  })
}

resource "aws_iam_role_policy_attachment" "agent_runner_schedule_store_attachment" {
  count      = var.create_dynamodb_schedule_table ? 1 : 0
  role       = aws_iam_role.agent_runner_lambda_role.name
  policy_arn = aws_iam_policy.agent_runner_schedule_store_policy[0].arn
}

module "agent_runner_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "8.0.1"

  function_name          = "${var.prefix}-${local.agent_runner_function_name}"
  description            = local.agent_runner_function_description
  handler                = local.agent_runner_handler_path
  runtime                = var.module_type == "nodejs" ? "nodejs22.x" : "python3.12"
  create_role            = false
  lambda_role            = aws_iam_role.agent_runner_lambda_role.arn
  image_uri              = var.agent_runner.package_type == "Image" ? var.docker_image_uri : null
  local_existing_package = var.agent_runner.package_type == "LocalZip" ? local.agent_runner_package_path : null
  create_package         = false
  package_type           = local.agent_runner_package_type == "Image" ? "Image" : "Zip"
  create_layer           = false
  layers                 = local.agent_runner_layers

  s3_existing_package = var.is_production && var.agent_runner.package_type == "S3Zip" ? {
    bucket     = data.aws_s3_object.signed_component_code[0].bucket
    key        = data.aws_s3_object.signed_component_code[0].key
    version_id = try(data.aws_s3_object.signed_component_code[0].version_id, null)
  } : var.s3_existing_package

  code_signing_config_arn = (var.agent_runner.package_type == "S3Zip" && var.is_production) ? var.lambda_signing_config_arn : null

  use_existing_cloudwatch_log_group = false
  cloudwatch_logs_retention_in_days = var.agent_runner.cloudwatch_logs_retention_in_days
  attach_cloudwatch_logs_policy     = true

  vpc_subnet_ids         = var.subnet_ids
  vpc_security_group_ids = var.security_group_id != "" ? [var.security_group_id] : []

  environment_variables = merge(
    local.agent_runner_env_vars,
    var.redis_url != null ? {
      AK_SESSION__REDIS__URL = var.redis_url
    } : {},
    var.valkey_url != null ? {
      AK_SESSION__VALKEY__URL = var.valkey_url
    } : {},
    var.dynamodb_memory_table_arn != null ? {
      AK_SESSION__DYNAMODB__TABLE_NAME = var.dynamodb_memory_table_name
    } : {},
    var.dynamodb_multimodal_memory_table_arn != null ? {
      AK_MULTIMODAL__DYNAMODB__TABLE_NAME = var.dynamodb_multimodal_memory_table_name
    } : {},
    var.dynamodb_thread_table_arn != null ? {
      AK_THREAD__DYNAMODB__TABLE_NAME = var.dynamodb_thread_table_name
    } : {},
    # Table name only: `cost.budgets.ledger.type` comes from the app's config.yaml, like `thread.type`.
    var.dynamodb_cost_ledger_table_arn != null ? {
      AK_COST__BUDGETS__LEDGER__DYNAMODB__TABLE_NAME = var.dynamodb_cost_ledger_table_name
    } : {},
    # Scheduling: the group/role/queue coordinates only. `schedule.provider.type` and
    # `schedule.store.type` are deliberately never injected — the application declares them in its
    # committed config.yaml, exactly like `thread.type`.
    var.enable_scheduling ? {
      AK_SCHEDULE__PROVIDER__EVENTBRIDGE__GROUP_NAME = var.schedule_group_name
      AK_SCHEDULE__PROVIDER__EVENTBRIDGE__ROLE_ARN   = var.scheduler_execution_role_arn
      AK_SCHEDULE__PROVIDER__EVENTBRIDGE__QUEUE_ARN  = local.queue_input_arn
    } : {},
    var.dynamodb_schedule_table_arn != null ? {
      AK_SCHEDULE__STORE__DYNAMODB__TABLE_NAME = var.dynamodb_schedule_table_name
    } : {},
    # Secret resolution scope; `secret.provider.type` comes from the app's config.yaml
    var.ssm_enabled ? {
      AK_SECRET__PREFIX = var.prefix
    } : {},
    {
      AK_EXECUTION__QUEUES__INPUT__MAX_RECEIVE_COUNT = tostring(local.queue_input_consumer_max_receive_count)
      AK_EXECUTION__QUEUES__OUTPUT__URL              = local.queue_output_url
    }
  )

  timeout     = local.agent_runner_timeout
  memory_size = local.agent_runner_memory_size

  kms_key_arn                = var.lambda_kms_key_arn
  cloudwatch_logs_kms_key_id = var.cloudwatch_kms_key_arn
}

resource "aws_lambda_event_source_mapping" "agent_runner_input_queue" {
  event_source_arn                   = local.queue_input_arn
  function_name                      = module.agent_runner_lambda.lambda_function_name
  batch_size                         = local.queue_batch_size
  maximum_batching_window_in_seconds = local.queue_batching_window
  function_response_types            = ["ReportBatchItemFailures"]
}
