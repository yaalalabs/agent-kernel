# The agent runner's image. deploy.sh copies this file into dist_agent_runner, next to the app and its installed
# packages; the module builds it for linux/amd64 and pushes it to the deployment's ECR repository.
# Lambda doesn't attach layers to image functions, so deploy.sh unzips the Lambda Insights layer (the zips' pinned
# version) into insights_layer, empty when it's off. The first stage moves it out, so it lands only in /opt.
FROM public.ecr.aws/lambda/python:3.12 AS dist
COPY . /dist
RUN mv /dist/insights_layer /layer

FROM public.ecr.aws/lambda/python:3.12
COPY --from=dist /layer/ /opt/
COPY --from=dist /dist/ ${LAMBDA_TASK_ROOT}

CMD ["agent_runner.handler"]
