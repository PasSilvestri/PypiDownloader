"""
Custom exception hierarchy for pydl.

Provides distinct exception types for different failure modes,
enabling programmatic error handling and better diagnostics.
"""


class PydlError(Exception):
    """Base exception for all pydl errors."""
    pass


class HashVerificationError(PydlError):
    """Raised when a downloaded file's SHA-256 hash does not match the expected digest."""
    def __init__(self, filename: str, expected: str, actual: str):
        self.filename = filename
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"SHA-256 integrity verification failed for {filename}: "
            f"expected {expected}, got {actual}"
        )


class PackageNotFoundError(PydlError):
    """Raised when a package cannot be found on any configured index."""
    def __init__(self, package_name: str, indices: list[str] | None = None):
        self.package_name = package_name
        self.indices = indices or []
        indices_str = ", ".join(self.indices) if self.indices else "configured indices"
        super().__init__(
            f"Could not find a version that satisfies the requirement {package_name} "
            f"(from {indices_str})"
        )


class NetworkError(PydlError):
    """Raised on persistent network failures after exhausting retries."""
    def __init__(self, url: str, cause: Exception | None = None):
        self.url = url
        self.cause = cause
        msg = f"Network error fetching {url}"
        if cause:
            msg += f": {cause}"
        super().__init__(msg)


class SecurityError(PydlError):
    """Raised for security policy violations (missing hashes, unsafe paths, etc.)."""
    pass
