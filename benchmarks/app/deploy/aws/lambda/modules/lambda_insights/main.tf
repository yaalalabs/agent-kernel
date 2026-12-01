# Lambda Insights layer ARNs per region: LambdaInsightsExtension 1.0.776.0, x86_64, copied 2026-11-29 from
# https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Lambda-Insights-extension-versionsx86-64.html
# The ARN differs per region (account and layer version) and AWS has no API to look it up.
# Shared by every Lambda deployment folder: module "insights" { source = "../modules/lambda_insights" ... }
variable "region" {
  type        = string
  description = "The deployment's AWS region"
}

variable "enabled" {
  type        = bool
  description = "host_settings.lambda.lambda_insights; false gives a null layer_arn"
}

output "layer_arn" {
  description = "The region's Lambda Insights layer ARN; null when not enabled"
  value       = var.enabled ? lookup(local.insights_layers, var.region, null) : null

  precondition {
    condition     = !var.enabled || contains(keys(local.insights_layers), var.region)
    error_message = "region ${var.region} has no Lambda Insights layer in benchmarks/app/deploy/aws/lambda/modules/lambda_insights/main.tf; set host_settings.lambda.lambda_insights: false to deploy without it."
  }
}

locals {
  insights_layers = {
    "us-east-1"      = "arn:aws:lambda:us-east-1:580247275435:layer:LambdaInsightsExtension:66"
    "us-east-2"      = "arn:aws:lambda:us-east-2:580247275435:layer:LambdaInsightsExtension:71"
    "us-west-1"      = "arn:aws:lambda:us-west-1:580247275435:layer:LambdaInsightsExtension:66"
    "us-west-2"      = "arn:aws:lambda:us-west-2:580247275435:layer:LambdaInsightsExtension:66"
    "af-south-1"     = "arn:aws:lambda:af-south-1:012438385374:layer:LambdaInsightsExtension:60"
    "ap-east-1"      = "arn:aws:lambda:ap-east-1:519774774795:layer:LambdaInsightsExtension:60"
    "ap-east-2"      = "arn:aws:lambda:ap-east-2:145023102084:layer:LambdaInsightsExtension:15"
    "ap-northeast-1" = "arn:aws:lambda:ap-northeast-1:580247275435:layer:LambdaInsightsExtension:102"
    "ap-northeast-2" = "arn:aws:lambda:ap-northeast-2:580247275435:layer:LambdaInsightsExtension:65"
    "ap-northeast-3" = "arn:aws:lambda:ap-northeast-3:194566237122:layer:LambdaInsightsExtension:46"
    "ap-south-1"     = "arn:aws:lambda:ap-south-1:580247275435:layer:LambdaInsightsExtension:64"
    "ap-south-2"     = "arn:aws:lambda:ap-south-2:891564319516:layer:LambdaInsightsExtension:42"
    "ap-southeast-1" = "arn:aws:lambda:ap-southeast-1:580247275435:layer:LambdaInsightsExtension:66"
    "ap-southeast-2" = "arn:aws:lambda:ap-southeast-2:580247275435:layer:LambdaInsightsExtension:66"
    "ap-southeast-3" = "arn:aws:lambda:ap-southeast-3:439286490199:layer:LambdaInsightsExtension:44"
    "ap-southeast-4" = "arn:aws:lambda:ap-southeast-4:158895979263:layer:LambdaInsightsExtension:37"
    "ap-southeast-5" = "arn:aws:lambda:ap-southeast-5:590183865173:layer:LambdaInsightsExtension:17"
    "ap-southeast-6" = "arn:aws:lambda:ap-southeast-6:727646510379:layer:LambdaInsightsExtension:8"
    "ap-southeast-7" = "arn:aws:lambda:ap-southeast-7:761018874580:layer:LambdaInsightsExtension:15"
    "ca-central-1"   = "arn:aws:lambda:ca-central-1:580247275435:layer:LambdaInsightsExtension:65"
    "ca-west-1"      = "arn:aws:lambda:ca-west-1:946466191631:layer:LambdaInsightsExtension:29"
    "cn-north-1"     = "arn:aws-cn:lambda:cn-north-1:488211338238:layer:LambdaInsightsExtension:53"
    "cn-northwest-1" = "arn:aws-cn:lambda:cn-northwest-1:488211338238:layer:LambdaInsightsExtension:53"
    "eu-central-1"   = "arn:aws:lambda:eu-central-1:580247275435:layer:LambdaInsightsExtension:66"
    "eu-central-2"   = "arn:aws:lambda:eu-central-2:033019950311:layer:LambdaInsightsExtension:43"
    "eu-north-1"     = "arn:aws:lambda:eu-north-1:580247275435:layer:LambdaInsightsExtension:63"
    "eu-south-1"     = "arn:aws:lambda:eu-south-1:339249233099:layer:LambdaInsightsExtension:60"
    "eu-south-2"     = "arn:aws:lambda:eu-south-2:352183217350:layer:LambdaInsightsExtension:44"
    "eu-west-1"      = "arn:aws:lambda:eu-west-1:580247275435:layer:LambdaInsightsExtension:66"
    "eu-west-2"      = "arn:aws:lambda:eu-west-2:580247275435:layer:LambdaInsightsExtension:66"
    "eu-west-3"      = "arn:aws:lambda:eu-west-3:580247275435:layer:LambdaInsightsExtension:65"
    "il-central-1"   = "arn:aws:lambda:il-central-1:459530977127:layer:LambdaInsightsExtension:37"
    "me-central-1"   = "arn:aws:lambda:me-central-1:732604637566:layer:LambdaInsightsExtension:39"
    "me-south-1"     = "arn:aws:lambda:me-south-1:285320876703:layer:LambdaInsightsExtension:56"
    "mx-central-1"   = "arn:aws:lambda:mx-central-1:879381266642:layer:LambdaInsightsExtension:15"
    "sa-east-1"      = "arn:aws:lambda:sa-east-1:580247275435:layer:LambdaInsightsExtension:65"
    "us-gov-east-1"  = "arn:aws-us-gov:lambda:us-gov-east-1:122132214140:layer:LambdaInsightsExtension:31"
    "us-gov-west-1"  = "arn:aws-us-gov:lambda:us-gov-west-1:751350123760:layer:LambdaInsightsExtension:31"
  }
}
