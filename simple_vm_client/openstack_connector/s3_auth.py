class S3AuthCredentials:
    def __init__(
        self,
        storage_url: str = None,
        auth_token: str = None,
        type: str = "swift",
    ):
        self.storage_url = storage_url
        self.auth_token = auth_token
        self.type = type