"""What a check of something Protean runs (an MCP server, a headers command) reports when it fails."""


class Failure(Exception):
    """Something that did not pass: the field of its entry to point at, and what to tell the person."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message
