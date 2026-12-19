"""Error types shared across the project."""


class InputError(ValueError):
    """Raised when the user-supplied input is unusable (empty text, unreadable image).

    Subclasses ``ValueError`` so existing callers that catch ``ValueError`` keep
    working, while new callers can distinguish invalid input from a tool or
    verification failure that happens to raise ``ValueError`` as well.
    """

class VerdictParseError(RuntimeError):
    """The model answer could not be mapped to one of the allowed verdicts.

    Raised after the model's own retries are exhausted, so the run ends as
    "not verified" instead of silently guessing a verdict."""


class VerificationError(RuntimeError):
    """The fact-check could not be carried out (e.g. every search tool failed)."""


class ModelServiceError(VerificationError):
    """The provider could not serve a request. The message is safe to display."""
