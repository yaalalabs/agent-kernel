#!/bin/sh
# Request-handler start script, run by the Lambda Web Adapter (AWS_LAMBDA_EXEC_WRAPPER=/opt/bootstrap)
cd /var/task
export PYTHONPATH="/var/task:${PYTHONPATH}"
exec python3 app_stream_server.py
