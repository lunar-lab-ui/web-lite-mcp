class Refused(Exception):
    """A short message that is safe to show to the model. `code` is safe to log."""

    def __init__(self, code: str, message: str):
        super().__init__(code)
        self.code = code
        self.message = message
