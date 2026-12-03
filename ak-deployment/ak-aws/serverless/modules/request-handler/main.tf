resource "aws_iam_role" "lambda_role" {
  name = "${var.prefix}-${var.function_name}-lambda-role"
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

resource "aws_iam_role_policy_attachment" "lambda_role_attachment" {
  role       = aws_iam_role.lambda_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaRole"
}

resource "aws_iam_role_policy_attachment" "lambda_basic_execution_role_attachment" {
  role       = aws_iam_role.lambda_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "lambda_vpc_execution_role_attachment" {
  role       = aws_iam_role.lambda_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_iam_policy" "lambda_dynamodb_describe_policy" {
  count = var.create_dynamodb_memory_table == true ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-dynamodb"
  policy = jsonencode({
    Version = "2012-10-17",
    Statement = [
      {
        Effect = "Allow",
        Action = [
          "dynamodb:DescribeTable",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Query",
          "dynamodb:Scan"
        ],
        Resource = var.dynamodb_memory_table_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_dynamodb_describe_attachment" {
  count      = var.create_dynamodb_memory_table == true ? 1 : 0
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.lambda_dynamodb_describe_policy[0].arn
}

resource "aws_iam_policy" "lambda_dynamodb_multimodal_describe_policy" {
  count = var.create_dynamodb_multimodal_memory_table == true ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-ddb-mm"
  policy = jsonencode({
    Version = "2012-10-17",
    Statement = [
      {
        Effect = "Allow",
        Action = [
          "dynamodb:DescribeTable",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Query",
          "dynamodb:Scan"
        ],
        Resource = [
          var.dynamodb_multimodal_memory_table_arn,
          "${var.dynamodb_multimodal_memory_table_arn}/index/*"
        ]
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_dynamodb_multimodal_describe_attachment" {
  count      = var.create_dynamodb_multimodal_memory_table == true ? 1 : 0
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.lambda_dynamodb_multimodal_describe_policy[0].arn
}

resource "aws_iam_policy" "lambda_dynamodb_thread_policy" {
  count = var.create_dynamodb_thread_table == true ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-ddb-thread"
  policy = jsonencode({
    Version = "2012-10-17",
    Statement = [
      {
        Effect = "Allow",
        Action = [
          "dynamodb:DescribeTable",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Query",
          "dynamodb:Scan"
        ],
        # No /index/*: list_threads Scans, this table has no GSI.
        Resource = var.dynamodb_thread_table_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_dynamodb_thread_attachment" {
  count      = var.create_dynamodb_thread_table == true ? 1 : 0
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.lambda_dynamodb_thread_policy[0].arn
}

resource "aws_iam_policy" "lambda_dynamodb_cost_ledger_policy" {
  count = var.create_dynamodb_cost_ledger_table == true ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-ddb-cost-ledger"
  policy = jsonencode({
    Version = "2012-10-17",
    Statement = [
      {
        Effect = "Allow",
        Action = [
          "dynamodb:DescribeTable",
          "dynamodb:GetItem",
          "dynamodb:PutItem"
        ],
        # One consistent GetItem and one conditional PutItem per user: no index, Query or Scan.
        Resource = var.dynamodb_cost_ledger_table_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_dynamodb_cost_ledger_attachment" {
  count      = var.create_dynamodb_cost_ledger_table == true ? 1 : 0
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.lambda_dynamodb_cost_ledger_policy[0].arn
}

# Response store DynamoDB permissions
resource "aws_iam_policy" "lambda_response_store_dynamodb_policy" {
  count = var.response_store_dynamodb != null ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-response-store-ddb"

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
          var.response_store_dynamodb.table_arn,
          "${var.response_store_dynamodb.table_arn}/index/*"
        ]
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_response_store_dynamodb_attachment" {
  count      = var.response_store_dynamodb != null ? 1 : 0
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.lambda_response_store_dynamodb_policy[0].arn
}

# Websocket connections DynamoDB permissions
resource "aws_iam_policy" "lambda_websocket_connections_dynamodb_policy" {
  count = var.websocket_connections_dynamodb != null ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-websocket-connections-ddb"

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
          var.websocket_connections_dynamodb.table_arn,
          "${var.websocket_connections_dynamodb.table_arn}/index/*"
        ]
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_websocket_connections_dynamodb_attachment" {
  count      = var.websocket_connections_dynamodb != null ? 1 : 0
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.lambda_websocket_connections_dynamodb_policy[0].arn
}

# SQS permissions for RequestHandler Lambda (conditional on queue_mode)
resource "aws_iam_policy" "lambda_sqs_policy" {
  count = var.queue_mode ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-sqs"
  
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "sqs:SendMessage",
          "sqs:GetQueueAttributes"
        ]
        Resource = var.input_queue_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_sqs_attachment" {
  count      = var.queue_mode ? 1 : 0
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.lambda_sqs_policy[0].arn
}

# Scheduling permissions (management routes: amend/cancel reach EventBridge Scheduler)
resource "aws_iam_policy" "lambda_scheduler_policy" {
  count = var.enable_scheduling ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-scheduler"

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

resource "aws_iam_role_policy_attachment" "lambda_scheduler_attachment" {
  count      = var.enable_scheduling ? 1 : 0
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.lambda_scheduler_policy[0].arn
}

# Secret resolution: read-only access to this deployment's SSM parameters (AWSSMSecretProvider)
resource "aws_iam_policy" "ssm_secret_policy" {
  count = var.ssm_enabled ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-ssm-secret"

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
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.ssm_secret_policy[0].arn
}

resource "aws_iam_policy" "lambda_schedule_store_policy" {
  count = var.create_dynamodb_schedule_table ? 1 : 0
  name  = "${var.prefix}-${var.function_name}-schedule-store"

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

resource "aws_iam_role_policy_attachment" "lambda_schedule_store_attachment" {
  count      = var.create_dynamodb_schedule_table ? 1 : 0
  role       = aws_iam_role.lambda_role.name
  policy_arn = aws_iam_policy.lambda_schedule_store_policy[0].arn
}

resource "aws_signer_signing_job" "handler_lambda_signing_job" {
  count = var.is_production && var.package_type == "S3Zip" ? 1 : 0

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
  count = var.is_production && var.package_type == "S3Zip" ? 1 : 0

  bucket = aws_signer_signing_job.handler_lambda_signing_job[0].signed_object[0].s3[0].bucket
  key    = aws_signer_signing_job.handler_lambda_signing_job[0].signed_object[0].s3[0].key

  depends_on = [
    aws_signer_signing_job.handler_lambda_signing_job[0]
  ]
}

module "lambda_deployment" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "8.0.1"

  function_name          = "${var.prefix}-${var.function_name}"
  description            = var.function_description
  handler                = var.handler_path
  runtime                = var.module_type == "nodejs" ? "nodejs22.x" : "python3.12"
  create_role            = false
  lambda_role            = aws_iam_role.lambda_role.arn
  image_uri              = var.package_type == "Image" ? var.docker_image_uri : null
  local_existing_package = var.package_type == "LocalZip" ? var.package_path : null
  create_package         = false
  package_type           = var.package_type == "Image" ? "Image" : "Zip"
  create_layer = false # to control creation of the Lambda Layer and related resources
  layers                 = var.layers

  use_existing_cloudwatch_log_group = false
  cloudwatch_logs_retention_in_days = var.cloudwatch_logs_retention_in_days
  attach_cloudwatch_logs_policy     = true
  attach_dead_letter_policy         = false
  attach_network_policy             = false
  attach_tracing_policy             = false
  attach_async_event_policy         = false

  vpc_subnet_ids          = var.subnet_ids
  vpc_security_group_ids = var.security_group_id != "" ? [var.security_group_id] : []
  code_signing_config_arn = (var.package_type == "S3Zip" && var.is_production == true) ? var.lambda_signing_config_arn : null

  s3_existing_package = var.is_production && var.package_type == "S3Zip" ? {
    bucket     = data.aws_s3_object.signed_component_code[0].bucket
    key        = data.aws_s3_object.signed_component_code[0].key
    version_id = try(data.aws_s3_object.signed_component_code[0].version_id, null)
  } : var.s3_existing_package

  environment_variables = merge(var.environment_variables, {
      API_BASE_PATH = var.api_base_path
      API_VERSION = var.api_version
      AGENT_ENDPOINT = var.agent_endpoint
    },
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
    # `schedule.store.type` are deliberately never injected — the application declares them in
    # its committed config.yaml, exactly like `thread.type`.
    var.enable_scheduling ? {
      AK_SCHEDULE__PROVIDER__EVENTBRIDGE__GROUP_NAME = var.schedule_group_name
      AK_SCHEDULE__PROVIDER__EVENTBRIDGE__ROLE_ARN   = var.scheduler_execution_role_arn
      AK_SCHEDULE__PROVIDER__EVENTBRIDGE__QUEUE_ARN  = var.input_queue_arn
    } : {},
    var.dynamodb_schedule_table_arn != null ? {
      AK_SCHEDULE__STORE__DYNAMODB__TABLE_NAME = var.dynamodb_schedule_table_name
    } : {},
    # Secret resolution scope; `secret.provider.type` comes from the app's config.yaml
    var.ssm_enabled ? {
      AK_SECRET__PREFIX = var.prefix
    } : {},
      var.response_store_redis != null ? {
      AK_EXECUTION__RESPONSE_STORE__REDIS__URL = var.response_store_redis.url
    } : {},
      var.response_store_valkey != null ? {
      AK_EXECUTION__RESPONSE_STORE__VALKEY__URL = var.response_store_valkey.url
    } : {},
      var.response_store_dynamodb != null ? {
      AK_EXECUTION__RESPONSE_STORE__DYNAMODB__TABLE_NAME = var.response_store_dynamodb.table_name
    } : {},
      var.input_queue_url != null ? {
      AK_EXECUTION__QUEUES__INPUT__URL = var.input_queue_url
    } : {},
      var.output_queue_url != null ? {
      AK_EXECUTION__QUEUES__OUTPUT__URL = var.output_queue_url
    } : {},
      var.websocket_connections_dynamodb != null ? {
      AK_WEBSOCKET_API__CONNECTION_TABLE__TABLE_NAME = var.websocket_connections_dynamodb.table_name
    } : {}
  )
  event_source_mapping = var.event_source_mapping

  timeout     = var.timeout
  memory_size = var.memory_size

  kms_key_arn                = var.lambda_kms_key_arn != null ? var.lambda_kms_key_arn : null
  cloudwatch_logs_kms_key_id = var.cloudwatch_kms_key_arn != null ? var.cloudwatch_kms_key_arn : null
}
