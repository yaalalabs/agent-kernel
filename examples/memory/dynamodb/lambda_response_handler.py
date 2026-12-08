from agentkernel.aws import ResponseHandler

# Stores each reply the agent runner sends to the output queue, where the request handler waits for it.
handler = ResponseHandler.handle
