"""Safe domain errors; HTTP adapters translate these without exposing internals."""


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 400, *, code: str | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code

    def payload(self):
        data = {"ok": False, "error": self.message}
        if self.code is not None:
            data["error_code"] = self.code
        return data
