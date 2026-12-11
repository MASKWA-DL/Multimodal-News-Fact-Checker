"""Error types shared across the project."""


class InputError(ValueError):
    """Raised when the user-supplied input is unusable (empty text, unreadable image).

    Subclasses ``ValueError`` so existing callers that catch ``ValueError`` keep
    working, while new callers can distinguish invalid input from a tool or
    verification failure that happens to raise ``ValueError`` as well.
    """
