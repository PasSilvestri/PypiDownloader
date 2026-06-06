"""
Enterprise configuration plugin for pydl.

Provides support for:
  - Issue #15: Credential support for private package indexes (token, netrc, basic auth)
  - Issue #17: Custom SSL certificate bundles for enterprise PKI
  - Issue #31: HTTP/HTTPS proxy configuration
  - Issue #28: Structured telemetry and metrics counters

This module is intentionally separate from core pydl to keep the core lightweight.
Enterprise users import and wire up these features via CLI flags or environment variables.
"""

import os
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx

logger = logging.getLogger("pydl")


# ---------------------------------------------------------------------------
# Issue #15: Credential Support
# ---------------------------------------------------------------------------

def resolve_auth(token: Optional[str] = None) -> Optional[httpx.Auth]:
    """Resolve authentication for private package indexes.
    
    Priority order:
      1. Explicit --auth-token CLI flag value
      2. PYPI_TOKEN environment variable
      3. netrc file (~/.netrc or _netrc on Windows)
      4. None (no auth)
    
    Usage:
        auth = resolve_auth(args.auth_token)
        client = HttpClient(auth=auth)
    """
    # 1. Explicit token (Bearer auth)
    if token:
        logger.debug("Using explicit auth token for index authentication.")
        return httpx.Auth  # We use a custom header approach below
    
    # 2. Environment variable
    env_token = os.environ.get("PYPI_TOKEN")
    if env_token:
        logger.debug("Using PYPI_TOKEN environment variable for index authentication.")
        token = env_token

    if token:
        return _BearerAuth(token)

    # 3. netrc (httpx supports this natively via httpx.NetRCAuth)
    netrc_path = os.environ.get("NETRC")
    if not netrc_path:
        netrc_path = os.path.join(os.path.expanduser("~"), ".netrc")
        if os.name == "nt" and not os.path.exists(netrc_path):
            netrc_path = os.path.join(os.path.expanduser("~"), "_netrc")

    if os.path.exists(netrc_path):
        try:
            logger.debug(f"Using netrc file for authentication: {netrc_path}")
            return httpx.NetRCAuth(netrc_path)
        except Exception as e:
            logger.warning(f"Failed to parse netrc file {netrc_path}: {e}")

    return None


class _BearerAuth(httpx.Auth):
    """Bearer token authentication for PyPI-compatible indexes."""
    def __init__(self, token: str):
        self._token = token

    def auth_flow(self, request: httpx.Request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request


# ---------------------------------------------------------------------------
# Issue #17: Custom SSL Certificates
# ---------------------------------------------------------------------------

def resolve_ssl_verify(cert_path: Optional[str] = None) -> bool | str:
    """Resolve SSL verification configuration.
    
    Priority order:
      1. Explicit --cert CLI flag path
      2. SSL_CERT_FILE environment variable
      3. REQUESTS_CA_BUNDLE environment variable (pip compatibility)
      4. CURL_CA_BUNDLE environment variable
      5. True (default system verification)
    
    Usage:
        verify = resolve_ssl_verify(args.cert)
        client = HttpClient(verify=verify)
    """
    # 1. Explicit CLI flag
    if cert_path:
        if not os.path.exists(cert_path):
            logger.warning(f"Specified certificate file not found: {cert_path}")
            return True
        logger.debug(f"Using custom CA bundle: {cert_path}")
        return cert_path

    # 2-4. Environment variables
    for env_var in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        env_path = os.environ.get(env_var)
        if env_path and os.path.exists(env_path):
            logger.debug(f"Using CA bundle from {env_var}: {env_path}")
            return env_path

    return True


# ---------------------------------------------------------------------------
# Issue #31: Proxy Support
# ---------------------------------------------------------------------------

def resolve_proxy(proxy_url: Optional[str] = None) -> Optional[str]:
    """Resolve proxy configuration.
    
    Priority order:
      1. Explicit --proxy CLI flag
      2. HTTPS_PROXY environment variable
      3. HTTP_PROXY environment variable (fallback)
      4. None (no proxy, httpx will also check env vars itself)
    
    Usage:
        proxy = resolve_proxy(args.proxy)
        client = HttpClient(proxy=proxy)
    """
    if proxy_url:
        logger.debug(f"Using explicit proxy: {proxy_url}")
        return proxy_url

    for env_var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        env_proxy = os.environ.get(env_var)
        if env_proxy:
            logger.debug(f"Using proxy from {env_var}: {env_proxy}")
            return env_proxy

    return None


# ---------------------------------------------------------------------------
# Issue #28: Structured Telemetry & Metrics
# ---------------------------------------------------------------------------

@dataclass
class DownloadMetrics:
    """Collects operational metrics for monitoring and diagnostics.
    
    Usage:
        metrics = DownloadMetrics()
        metrics.record_retry("https://pypi.org/...")
        metrics.record_cache_hit()
        # At end of run:
        metrics.log_summary()
    """
    total_requests: int = 0
    retry_attempts: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    bytes_downloaded: int = 0
    download_duration_seconds: float = 0.0
    _start_time: Optional[float] = field(default=None, repr=False)

    def start_timer(self):
        """Mark the start of the download phase."""
        self._start_time = time.monotonic()

    def stop_timer(self):
        """Mark the end of the download phase."""
        if self._start_time is not None:
            self.download_duration_seconds = time.monotonic() - self._start_time

    def record_request(self):
        self.total_requests += 1

    def record_retry(self, url: str):
        self.retry_attempts += 1
        logger.debug(f"Retry recorded for: {url}")

    def record_cache_hit(self):
        self.cache_hits += 1

    def record_cache_miss(self):
        self.cache_misses += 1

    def record_bytes(self, count: int):
        self.bytes_downloaded += count

    @property
    def cache_hit_rate(self) -> float:
        total = self.cache_hits + self.cache_misses
        return (self.cache_hits / total * 100) if total > 0 else 0.0

    @property
    def throughput_mbps(self) -> float:
        if self.download_duration_seconds > 0:
            return (self.bytes_downloaded / (1024 * 1024)) / self.download_duration_seconds
        return 0.0

    def log_summary(self):
        """Log a human-readable metrics summary."""
        logger.info(f"--- Telemetry Summary ---")
        logger.info(f"  Total HTTP requests: {self.total_requests}")
        logger.info(f"  Retry attempts: {self.retry_attempts}")
        logger.info(f"  Cache hit rate: {self.cache_hit_rate:.1f}% ({self.cache_hits}/{self.cache_hits + self.cache_misses})")
        logger.info(f"  Total downloaded: {self.bytes_downloaded / (1024*1024):.1f} MB")
        logger.info(f"  Download duration: {self.download_duration_seconds:.1f}s")
        logger.info(f"  Throughput: {self.throughput_mbps:.1f} MB/s")

    def to_dict(self) -> dict:
        """Export metrics as a dictionary for JSON logging."""
        return {
            "total_requests": self.total_requests,
            "retry_attempts": self.retry_attempts,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_hit_rate_pct": round(self.cache_hit_rate, 2),
            "bytes_downloaded": self.bytes_downloaded,
            "download_duration_seconds": round(self.download_duration_seconds, 2),
            "throughput_mbps": round(self.throughput_mbps, 2),
        }


def add_enterprise_cli_args(parser):
    """Add enterprise-specific CLI arguments to an argparse parser.
    
    Call this from pydl.py's parse_args() to register enterprise flags
    without cluttering the core CLI module.
    
    Usage:
        from enterprise import add_enterprise_cli_args, apply_enterprise_config
        add_enterprise_cli_args(parser)
        ...
        config = apply_enterprise_config(args)
        client = HttpClient(**config)
    """
    enterprise_group = parser.add_argument_group("Enterprise Options")
    enterprise_group.add_argument(
        "--auth-token", default=None,
        help="Bearer token for authenticating with private package indexes. "
             "Can also be set via PYPI_TOKEN env var."
    )
    enterprise_group.add_argument(
        "--cert", default=None,
        help="Path to a custom CA certificate bundle for SSL verification. "
             "Can also be set via SSL_CERT_FILE or REQUESTS_CA_BUNDLE env vars."
    )
    enterprise_group.add_argument(
        "--proxy", default=None,
        help="HTTP/HTTPS proxy URL. Can also be set via HTTPS_PROXY env var."
    )
    enterprise_group.add_argument(
        "--telemetry", action="store_true",
        help="Enable operational telemetry summary at end of run."
    )


def apply_enterprise_config(args) -> dict:
    """Process enterprise CLI args and return HttpClient constructor kwargs.
    
    Returns a dict with keys: auth, verify, proxy (ready to pass to HttpClient).
    """
    return {
        "auth": resolve_auth(getattr(args, "auth_token", None)),
        "verify": resolve_ssl_verify(getattr(args, "cert", None)),
        "proxy": resolve_proxy(getattr(args, "proxy", None)),
    }
