# #914 Research

Supporting research behind [design.md](../design.md). Not requirements: where a file and the design disagree, the
design wins. External facts link their official source; repo facts name the file. The wider research is in
`docs/specs/786-benchmark-system/research/`.

| File | Takeaway | Status |
|---|---|---|
| [sqs-queue-depth.md](sqs-queue-depth.md) | Why `sqs` polls the live SQS API during the step instead of reading CloudWatch history after it | Noted 2026-12-05 |
