"""Why a command could not be carried out."""

from http import HTTPStatus


class CommandError(Exception):
    """A command that cannot be carried out; `status` is the HTTP status."""

    def __init__(self, message: str, status: int = HTTPStatus.CONFLICT) -> None:
        super().__init__(message)
        self.status: int = status
