# SQS queue depth: why it's polled live

The `sqs` fetcher (`benchmark/ak_bench/fetchers/aws/queue_depth/sqs.py`) is in the `lambda` host's `during_step` and
`cooldown_checks` lists, so it's polled every `poll_interval_s` while the step runs, not read once after it.

## Two sources, two update rates

- **SQS `GetQueueAttributes` (what `sqs` calls):** live. Each call returns the queue's counts at that moment, so a poll
  every 5 s gives a new value every 5 s. It has no history: it can't be asked for a past time range.
  - The counts are approximate (SQS is distributed) and are only consistent about 1 min after the producers stop
    ([GetQueueAttributes](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_GetQueueAttributes.html)).
    That's why the host sets `settle_window_s=60`. They are not limited to a per-minute update.
- **CloudWatch `AWS/SQS` metrics** (`ApproximateNumberOfMessagesVisible`, `ApproximateNumberOfMessagesNotVisible`, ...):
  have history and can be read for a time range, but SQS pushes them to CloudWatch once a minute and they arrive minutes
  late ([SQS CloudWatch metrics](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-available-cloudwatch-metrics.html)).
  Polling CloudWatch more often still gives one new value per minute.

## So

- **`during_step` (the queue graphs and `queue-depth.csv`):** the live poll gives a value every few seconds; CloudWatch
  would give one per minute, a point or two for a burst step. Live polling is the better source.
- **`cooldown_checks` (when the step ends):** needs the queue's current state; a minute-old, late metric would end the
  cool-down at the wrong time. Only the live API works here.
- A per-minute CloudWatch SQS fetcher could join `after_step` as a cross-check; not needed now.
