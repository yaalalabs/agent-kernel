from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.aws.cost.cost_explorer import CostExplorerCostFetcher
from ak_bench.fetchers.aws.queue_depth.sqs import SqsQueueDepthFetcher
from ak_bench.fetchers.aws.resources.lambda_insights import LambdaInsightsResourceFetcher
from ak_bench.fetchers.aws.scaling.lambda_invocations import LambdaInvocationsScalingInfoFetcher
from ak_bench.fetchers.aws.trace.cloudwatch_logs import CloudWatchLogsTraceFetcher
from ak_bench.fetchers.core.fetcher_schedule import FetcherSchedule
from ak_bench.hosts.host import Host

# One object per fetcher, shared by the lists (fetchers are stateless); no client is made until a fetcher runs
clients = AwsClients()
sqs = SqsQueueDepthFetcher(clients, settle_window_s=60)  # SQS approximate counts settle at least 1 min after the last send
traces = CloudWatchLogsTraceFetcher(clients)
invocations = LambdaInvocationsScalingInfoFetcher(clients)
lambda_insights = LambdaInsightsResourceFetcher(clients)
cost = CostExplorerCostFetcher(clients)
# Written, not bound (one fetcher per family): LambdaLogStreamsScalingInfoFetcher(clients) or
# CloudWatchMetricScalingInfoFetcher(clients, "AWS/Lambda", "ConcurrentExecutions", "FunctionName") can replace
# `invocations`, and LambdaReportMemoryResourceFetcher(clients) can replace `lambda_insights`, in after_all_steps.

HOSTS: dict[str, Host] = {
    "lambda": Host(
        platform="aws",
        fetchers=FetcherSchedule(
            during_step=[sqs],
            # no worker check: an SQS-fed invocation holds its message in flight until it returns, so empty queues mean 0 running
            cooldown_checks=[sqs],
            after_step=[],
            # read per step at the end of the run, once after_all_steps_wait_s
            after_all_steps=[traces, invocations, lambda_insights],
            after_teardown=[cost],  # run by `ak-bench post-run`, about a day after finish
        ),
    ),
}
