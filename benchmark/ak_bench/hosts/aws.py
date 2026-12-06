from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.aws.cost.cost_explorer import CostExplorerCostFetcher
from ak_bench.fetchers.aws.queue_depth.sqs import SqsQueueDepthFetcher
from ak_bench.fetchers.aws.resources.lambda_insights import LambdaInsightsResourceFetcher
from ak_bench.fetchers.aws.resources.lambda_report_memory import LambdaReportMemoryResourceFetcher
from ak_bench.fetchers.aws.scaling.cloudwatch_metric import CloudWatchMetricScalingInfoFetcher
from ak_bench.fetchers.aws.trace.cloudwatch_logs import CloudWatchLogsTraceFetcher
from ak_bench.fetchers.core.fetcher_schedule import FetcherSchedule
from ak_bench.hosts.host import Host

# One object per fetcher, shared by the lists (fetchers are stateless); no client is made until a fetcher runs
clients = AwsClients()
sqs = SqsQueueDepthFetcher(clients, settle_window_s=60)  # SQS approximate counts settle at least 1 min after the last send
traces = CloudWatchLogsTraceFetcher(clients)
concurrent = CloudWatchMetricScalingInfoFetcher(clients, "AWS/Lambda", "ConcurrentExecutions", "FunctionName")
lambda_insights = LambdaInsightsResourceFetcher(clients)
report_memory = LambdaReportMemoryResourceFetcher(clients)
cost = CostExplorerCostFetcher(clients)
# Written, not bound: LambdaLogStreamsScalingInfoFetcher(clients) can replace or join `concurrent` in after_all_steps once
# R1/R2 favour it.

HOSTS: dict[str, Host] = {
    "lambda": Host(
        platform="aws",
        fetchers=FetcherSchedule(
            during_step=[sqs],
            # no worker check: an SQS-fed invocation holds its message in flight until it returns, so empty queues mean 0 running
            cooldown_checks=[sqs],
            after_step=[],
            # read per step at the end of the run, once after_all_steps_wait_s; lambda_insights first: drawn first
            after_all_steps=[traces, concurrent, lambda_insights, report_memory],
            after_teardown=[cost],  # run by `ak-bench post-run`, about a day after finish
        ),
    ),
}
