from agentkernel.aws import AWSWebsocketAPI

if __name__ == "__main__":
    # $connect authentication, the chat route into the input queue, and the output queue consumer pushing replies
    AWSWebsocketAPI.run()
