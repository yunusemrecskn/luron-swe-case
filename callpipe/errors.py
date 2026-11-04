"""How a pipeline step tells the worker what should happen next."""


class StepError(Exception):
    """Base class. The message is stored and shown, so it must never contain personal data."""


class TransientError(StepError):
    """A third party failed in a way that may heal: retry with backoff.

    counts_as_attempt=False is for rate limiting, which says nothing about the
    health of the request and must not use up the retry budget.
    """

    def __init__(self, message, retry_after=None, counts_as_attempt=True):
        super().__init__(message)
        self.retry_after = retry_after
        self.counts_as_attempt = counts_as_attempt


class PermanentError(StepError):
    """Retrying cannot help (for example a corrupt file): fail now, with this reason."""


class LeaseLost(Exception):
    """Another worker owns this recording now. Stop without writing anything."""
