class S3AuthCredentials:
    def __init__(
        self,

        endpoint_url: str = None,
        access_key: str = None,
        secret_key: str = None,
        region: str = "us-east-1",

        method: str = "copy",
        tool: str = "rclone",

    ):
        self.endpoint_url = endpoint_url
        self.access_key = access_key,
        self.secret_key = secret_key,
        self.region = region

        self.method = method
        self.tool = tool