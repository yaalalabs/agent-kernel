data "aws_region" "current" {}

# ---------- SQS Input Queue ----------

module "input_queue" {
  source  = "open-agent-kernel/ak-common/aws//modules/sqs"
  version = "0.10.2"

  prefix     = var.prefix
  queue_name = var.queue_config.input_queue_name
  region     = data.aws_region.current.name

  fifo_queue                  = true
  content_based_deduplication = var.queue_config.input_queue_content_based_deduplication
  deduplication_scope         = "messageGroup"
  fifo_throughput_limit       = "perMessageGroupId"

  visibility_timeout_seconds    = var.queue_config.input_queue_visibility_timeout
  message_retention_seconds     = var.queue_config.input_queue_message_retention_seconds
  max_message_size              = var.queue_config.max_message_size
  receive_wait_time_seconds     = var.queue_config.receive_wait_time_seconds
  max_receive_count             = var.queue_config.input_queue_max_receive_count
  create_dlq                    = var.queue_config.input_queue_create_dlq
  dlq_message_retention_seconds = var.queue_config.input_queue_dlq_message_retention_seconds

  sqs_managed_sse_enabled = var.queue_config.sqs_managed_sse_enabled

  # IAM access is managed via ECS task role policies
  enable_producer_access = false
  enable_consumer_access = false

  tags = merge(var.tags, { Type = "InputQueue" })
}

# ---------- SQS Output Queue ----------

module "output_queue" {
  source  = "open-agent-kernel/ak-common/aws//modules/sqs"
  version = "0.10.2"

  prefix     = var.prefix
  queue_name = var.queue_config.output_queue_name
  region     = data.aws_region.current.name

  fifo_queue                  = true
  content_based_deduplication = false
  deduplication_scope         = "messageGroup"
  fifo_throughput_limit       = "perMessageGroupId"

  visibility_timeout_seconds    = var.queue_config.output_queue_visibility_timeout
  message_retention_seconds     = var.queue_config.output_queue_message_retention_seconds
  max_message_size              = var.queue_config.max_message_size
  receive_wait_time_seconds     = var.queue_config.receive_wait_time_seconds
  max_receive_count             = var.queue_config.output_queue_max_receive_count
  create_dlq                    = var.queue_config.output_queue_create_dlq
  dlq_message_retention_seconds = var.queue_config.output_queue_dlq_message_retention_seconds

  sqs_managed_sse_enabled = var.queue_config.sqs_managed_sse_enabled

  enable_producer_access = false
  enable_consumer_access = false

  tags = merge(var.tags, { Type = "OutputQueue" })
}
