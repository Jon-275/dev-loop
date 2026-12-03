"""The error a devloop check raises when it cannot complete: its message says why.

It lives outside the review so the GitHub client (:mod:`devloop.github_client`) and the
review share it without one importing the other; :mod:`devloop.review.model` exports it.
"""

from __future__ import annotations


class ReviewError(RuntimeError):
    """The review could not be completed; the check fails with this message."""
