locals {
  rest_service_environment = merge(
    var.rest_service.environment_variables,
    var.redis_url != null ? {
      AK_SESSION__REDIS__URL = var.redis_url
    } : {},
    var.valkey_url != null ? {
      AK_SESSION__VALKEY__URL = var.valkey_url
    } : {},
    var.dynamodb_memory_table_arn != null ? {
      AK_SESSION__DYNAMODB__TABLE_NAME = var.dynamodb_memory_table_name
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
      AK_SCHEDULE__PROVIDER__EVENTBRIDGE__QUEUE_ARN  = var.input_queue_arn
    } : {},
    var.create_dynamodb_schedule_table ? {
      AK_SCHEDULE__STORE__DYNAMODB__TABLE_NAME = var.dynamodb_schedule_table_name
    } : {},
    # Secret resolution scope; `secret.provider.type` comes from the app's config.yaml
    var.ssm_enabled ? {
      AK_SECRET__PREFIX = var.prefix
    } : {},
    # Queue mode — inject queue URLs and batch size
    var.queue_mode ? {
      AK_EXECUTION__QUEUES__INPUT__URL  = var.input_queue_url
      AK_EXECUTION__QUEUES__OUTPUT__URL = var.output_queue_url
      AK_EXECUTION__QUEUES__BATCH_SIZE  = tostring(var.queue_config.batch_size)
    } : {},
    # Response store is only used in REST queue modes (not WebSocket). Connection detail only:
    # AK_EXECUTION__RESPONSE_STORE__TYPE is never injected, so config.yaml picks the backend, exactly
    # like thread.type and schedule.store.type above.
    (var.queue_mode && !var.websocket_mode) ? merge(
      {
        AK_EXECUTION__RESPONSE_STORE__DYNAMODB__TABLE_NAME = var.response_store_table_name
      },
      # Skipped when the caller set the URL itself: rest_service.environment_variables is merged
      # first, so injecting here would silently redirect responses away from the store it chose.
      var.redis_url != null && !contains(keys(var.rest_service.environment_variables), "AK_EXECUTION__RESPONSE_STORE__REDIS__URL") ? {
        AK_EXECUTION__RESPONSE_STORE__REDIS__URL = var.redis_url
      } : {},
      var.valkey_url != null && !contains(keys(var.rest_service.environment_variables), "AK_EXECUTION__RESPONSE_STORE__VALKEY__URL") ? {
        AK_EXECUTION__RESPONSE_STORE__VALKEY__URL = var.valkey_url
      } : {},
    ) : {},
    # WebSocket mode (async) — push responses over the connection
    var.websocket_mode ? {
      AK_EXECUTION__MODE                             = var.execution_mode
      AK_WEBSOCKET_API__CONNECTION_TABLE__TABLE_NAME = var.websocket_connections_table_name
      AK_WEBSOCKET_API__ENDPOINT_URL                 = var.websocket_endpoint_url
    } : {},
    var.message_type != null ? {
      AK_EXECUTION__MESSAGE_TYPE = var.message_type
    } : {}
  )

  alb_security_group_id         = var.alb_security_group_id != null ? var.alb_security_group_id : aws_security_group.ecs_alb[0].id
  ecs_service_security_group_id = var.ecs_service_security_group_id != null ? var.ecs_service_security_group_id : aws_security_group.ecs_service[0].id
}

# Service Discovery

resource "aws_service_discovery_http_namespace" "this" {
  name        = var.prefix
  description = "CloudMap namespace for ${var.prefix}"
  tags        = var.tags
}

# IAM Policies

resource "aws_iam_policy" "dynamodb_policy" {
  count       = var.create_dynamodb_memory_table ? 1 : 0
  name        = "${var.prefix}-dynamodb-policy"
  description = "Policy for DynamoDB access"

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
          var.dynamodb_memory_table_arn,
          "${var.dynamodb_memory_table_arn}/index/*"
        ]
      }
    ]
  })

  tags = var.tags
}

resource "aws_iam_policy" "dynamodb_thread_policy" {
  count       = var.create_dynamodb_thread_table ? 1 : 0
  name        = "${var.prefix}-dynamodb-thread-policy"
  description = "Policy for DynamoDB conversation thread table access"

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
        # No /index/* unlike the session policy: list_threads Scans, this table has no GSI.
        Resource = var.dynamodb_thread_table_arn
      }
    ]
  })

  tags = var.tags
}

resource "aws_iam_policy" "dynamodb_cost_ledger_policy" {
  count       = var.create_dynamodb_cost_ledger_table ? 1 : 0
  name        = "${var.prefix}-dynamodb-cost-ledger-policy"
  description = "Policy for DynamoDB cost spend-ledger table access"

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

  tags = var.tags
}

resource "aws_iam_policy" "dynamodb_schedule_policy" {
  count       = var.create_dynamodb_schedule_table ? 1 : 0
  name        = "${var.prefix}-dynamodb-schedule-policy"
  description = "Policy for DynamoDB scheduled-task store access"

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
        # No /index/* : listings Scan, this table has no GSI.
        Resource = var.dynamodb_schedule_table_arn
      }
    ]
  })

  tags = var.tags
}

# Secret resolution: read-only access to this deployment's SSM parameters (AWSSMSecretProvider)
resource "aws_iam_policy" "ssm_secret_policy" {
  count       = var.ssm_enabled ? 1 : 0
  name        = "${var.prefix}-rest-service-ssm-secret"
  description = "Policy for SSM Parameter Store secret resolution"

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

  tags = var.tags
}

# Security Groups

resource "aws_security_group" "ecs_alb" {
  count       = var.alb_security_group_id == null ? 1 : 0
  name        = "${var.prefix}-ecs-alb-sg"
  description = "ALB SG for ECS"
  vpc_id      = var.vpc_id
  ingress {
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = var.tags
}

resource "aws_security_group" "ecs_service" {
  count       = var.ecs_service_security_group_id == null ? 1 : 0
  name        = "${var.prefix}-ecs-svc-sg"
  description = "ECS service SG"
  vpc_id      = var.vpc_id
  ingress {
    from_port       = var.rest_service.container_port
    to_port         = var.rest_service.container_port
    protocol        = "tcp"
    security_groups = [local.alb_security_group_id]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = var.tags
}

# Load Balancer

resource "aws_lb" "app" {
  name               = "${var.prefix}-alb"
  internal           = true
  load_balancer_type = "application"
  subnets            = var.subnet_ids
  security_groups    = [local.alb_security_group_id]
  idle_timeout       = var.alb_idle_timeout

  tags = var.tags
}

resource "aws_lb_target_group" "app" {
  name        = "${var.prefix}-tg"
  port        = var.rest_service.container_port
  protocol    = "HTTP"
  vpc_id      = var.vpc_id
  target_type = "ip"
  health_check {
    path                = var.rest_service.health_check_endpoint
    healthy_threshold   = 2
    unhealthy_threshold = 2
    timeout             = 5
    interval            = 30
    matcher             = "200-399"
  }

  tags = var.tags
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.app.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app.arn
  }

  tags = var.tags
}

# Network Load Balancer (WebSocket private integration)
# WebSocket needs VPC Link V1 (NLB-only); NLB fronts the existing ALB. WebSocket mode only.
resource "aws_lb" "nlb" {
  count              = var.websocket_mode ? 1 : 0
  name               = "${var.prefix}-nlb"
  internal           = true
  load_balancer_type = "network"
  subnets            = var.subnet_ids

  tags = var.tags
}

resource "aws_lb_target_group" "nlb_to_alb" {
  count       = var.websocket_mode ? 1 : 0
  name        = "${var.prefix}-nlb-tg"
  port        = 80
  protocol    = "TCP"
  vpc_id      = var.vpc_id
  target_type = "alb"

  health_check {
    protocol            = "HTTP"
    path                = var.rest_service.health_check_endpoint
    healthy_threshold   = 2
    unhealthy_threshold = 2
    interval            = 30
    matcher             = "200-399"
  }

  tags = var.tags
}

resource "aws_lb_target_group_attachment" "nlb_to_alb" {
  count            = var.websocket_mode ? 1 : 0
  target_group_arn = aws_lb_target_group.nlb_to_alb[0].arn
  target_id        = aws_lb.app.arn
  port             = 80

  # The ALB must have its listener up before it can be registered as an NLB target.
  depends_on = [aws_lb_listener.http]
}

resource "aws_lb_listener" "nlb" {
  count             = var.websocket_mode ? 1 : 0
  load_balancer_arn = aws_lb.nlb[0].arn
  port              = 80
  protocol          = "TCP"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.nlb_to_alb[0].arn
  }

  tags = var.tags
}

# ECS Service

module "ecs_service" {
  source  = "terraform-aws-modules/ecs/aws//modules/service"
  version = "6.10.0"

  name               = var.service_name
  cluster_arn        = var.ecs_cluster_arn
  cpu                = var.rest_service.cpu
  memory             = var.rest_service.memory
  desired_count      = var.rest_service.desired_count
  launch_type        = "FARGATE"
  platform_version   = "LATEST"
  subnet_ids         = var.subnet_ids
  security_group_ids = [local.ecs_service_security_group_id]

  # The service security group above (provided or created by this module) carries all the rules; skip the upstream module's own empty one
  create_security_group = false

  health_check_grace_period_seconds = var.rest_service.health_check_grace_period_seconds

  load_balancer = {
    service = {
      target_group_arn = aws_lb_target_group.app.arn
      container_name   = var.container_name
      container_port   = var.rest_service.container_port
    }
  }

  service_connect_configuration = {
    namespace = aws_service_discovery_http_namespace.this.arn
    service = [
      {
        client_alias = {
          port     = var.rest_service.container_port
          dns_name = var.container_name
        }
        port_name      = var.container_name
        discovery_name = var.container_name
      }
    ]
  }

  # Attach DynamoDB access to the task role for whichever tables exist, plus SSM secret reads
  create_tasks_iam_role = true
  tasks_iam_role_policies = merge(
    var.create_dynamodb_memory_table ? {
      DynamoDB = aws_iam_policy.dynamodb_policy[0].arn
    } : {},
    var.create_dynamodb_thread_table ? {
      DynamoDBThread = aws_iam_policy.dynamodb_thread_policy[0].arn
    } : {},
    var.create_dynamodb_cost_ledger_table ? {
      DynamoDBCostLedger = aws_iam_policy.dynamodb_cost_ledger_policy[0].arn
    } : {},
    var.create_dynamodb_schedule_table ? {
      DynamoDBSchedule = aws_iam_policy.dynamodb_schedule_policy[0].arn
    } : {},
    var.ssm_enabled ? {
      SSMSecret = aws_iam_policy.ssm_secret_policy[0].arn
    } : {}
  )

  container_definitions = {
    (var.container_name) = {
      cpu                    = var.rest_service.cpu
      memory                 = var.rest_service.memory
      image                  = var.rest_service.image_uri
      essential              = true
      readonlyRootFilesystem = false

      # Command override - if provided, replaces the Docker image's CMD
      command = var.rest_service.command

      portMappings = [
        {
          name          = var.container_name,
          containerPort = var.rest_service.container_port,
          hostPort      = var.rest_service.container_port,
          protocol      = "tcp",
        }
      ]
      enable_cloudwatch_logging = true
      environment = [
        for k, v in local.rest_service_environment : {
          name  = k
          value = v
        }
      ]

      health_check = {
        command     = ["CMD-SHELL", "curl -sf http://localhost:${var.rest_service.container_port}${var.rest_service.health_check_endpoint} || exit 1"],
        interval    = 30,
        timeout     = 5,
        retries     = 3,
        startPeriod = 10
      }
      log_configuration = {
        logDriver = "awslogs",
        options = {
          awslogs-group         = "/ecs/${var.prefix}",
          awslogs-region        = var.region,
          awslogs-stream-prefix = "ecs"
        }
      }
    }
  }

  tags = var.tags
}
