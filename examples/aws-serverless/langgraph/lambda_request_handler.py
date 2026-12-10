from agentkernel.aws import Lambda

# Accepts each chat request and puts it on the SQS input queue; the agent runner Lambda runs the agent.
handler = Lambda.handler
