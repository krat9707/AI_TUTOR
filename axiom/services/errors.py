"""Safe domain errors; HTTP adapters translate these without exposing internals."""


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status
