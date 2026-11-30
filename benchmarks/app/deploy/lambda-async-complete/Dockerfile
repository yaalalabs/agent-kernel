# The agent runner's image. deploy.sh copies this file into dist_agent_runner, next to the app and its installed
# packages; the module builds it for linux/amd64 and pushes it to the deployment's ECR repository.
FROM public.ecr.aws/lambda/python:3.12

COPY . ${LAMBDA_TASK_ROOT}

# Lambda doesn't attach layers to image functions, so Lambda Insights is installed here (AWS's container-image steps)
# when deploy.sh left the .lambda_insights marker (host_settings.lambda.lambda_insights, default true).
RUN if [ -f .lambda_insights ]; then \
	curl -fsSO https://lambda-insights-extension.s3-ap-northeast-1.amazonaws.com/amazon_linux/lambda-insights-extension.rpm && \
	rpm -U lambda-insights-extension.rpm && \
	rm -f lambda-insights-extension.rpm .lambda_insights; \
	fi

CMD ["agent_runner.handler"]
