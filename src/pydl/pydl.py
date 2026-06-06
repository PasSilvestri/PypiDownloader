import os
import sys
import argparse
import logging
import json
import asyncio

# Issue #26: Python 3.9+ enforcement (asyncio.to_thread requires 3.9+)
if sys.version_info < (3, 9):
    sys.stderr.write(
        f"Error: pydl requires Python 3.9 or later. "
        f"Current version: {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}\n"
    )
    sys.exit(1)

from .client import HttpClient
from .cache import LocalMetadataCache
from .state import ResolutionState
from .resolver import PackageResolver, DEFAULT_PY, DEFAULT_ABI, DEFAULT_PLAT
from .downloader import PackageDownloader
from .exceptions import PydlError, SecurityError

# --- Dynamic Plugin Feature Checks ---
HAS_ENTERPRISE = False
try:
    import cryptography
    from . import enterprise
    HAS_ENTERPRISE = True
except ImportError:
    pass

HAS_LOCKFILE = False
try:
    import jsonschema
    from . import lockfile
    HAS_LOCKFILE = True
except ImportError:
    pass

# --- 1. User Interface Logging Config ---
logger = logging.getLogger("pydl")

class JSONFormatter(logging.Formatter):
    """Outputs structured JSON logs for enterprise CI/CD integration."""
    def format(self, record):
        log_record = {
            "level": record.levelname,
            "message": record.getMessage(),
            "time": self.formatTime(record, self.datefmt)
        }
        if record.exc_info:
            log_record["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(log_record)

def setup_ui_logging(verbose: bool, json_logs: bool = False):
    """Configures CLI output streams.
    
    Issue #27: INFO/DEBUG to stdout, WARNING+ to stderr, so piped output stays clean.
    """
    # Stdout handler for normal output (INFO and below)
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.addFilter(lambda record: record.levelno < logging.WARNING)
    
    # Stderr handler for warnings and errors
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.WARNING)

    if json_logs:
        formatter = JSONFormatter()
    else:
        formatter = logging.Formatter(fmt="%(message)s")
    
    stdout_handler.setFormatter(formatter)
    stderr_handler.setFormatter(formatter)
    
    logger.addHandler(stdout_handler)
    logger.addHandler(stderr_handler)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)

# --- 2. CLI Interface Configuration ---
def parse_args():
    parser = argparse.ArgumentParser(
        description="High-Speed Parallel PyPI Package Downloader Utility Engine.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )

    parser.add_argument("packages", nargs="*", help="Space-separated list of target modules to fetch.")
    parser.add_argument("-r", "--requirements", help="Path location routing to an input requirements text manifest file.")
    parser.add_argument("--no-deps", action="store_true", help="Deactivate nested down-tree dependency mapping crawls.")

    parser.add_argument("--index-url", default="https://pypi.org/simple", help="Base URL of Python Package Index directory.")
    # Issue #12: Use default=None instead of default=[] to avoid mutable default footgun
    parser.add_argument("--extra-index-url", action="append", default=None, help="Extra URLs of package indexes to check concurrently.")

    parser.add_argument("--python", default=DEFAULT_PY, help="Target system platform Python version notation string.")
    parser.add_argument("--abi", default=DEFAULT_ABI, help="Target application binary interface standard validation identifier tag.")
    parser.add_argument("--platform", default=DEFAULT_PLAT, help="Target processing operating framework hardware system environment.")
    parser.add_argument("--format", default="wheel", choices=["wheel", "sdist"], help="Strict target archive extraction layout compression style.")

    parser.add_argument("-o", "--output", default="./packages", help="Directory destination path for final downloaded files.")
    parser.add_argument("-w", "--workers", type=int, default=8, help="Number of concurrent download connection worker threads.")

    parser.add_argument("--force-extract", action="store_true", help="Force full binary download lookahead metadata discovery, skipping HTTP Range requests.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Expose deep target resolution source download paths tracking metrics links logs.")

    # Enterprise Additions
    parser.add_argument("--log-json", action="store_true", help="Format stdout as structured JSON for CI/CD log parsers.")
    parser.add_argument("--require-hashes", action="store_true", help="Strict Mode: Fail immediately if a package index does not provide a verification hash.")

    if HAS_ENTERPRISE:
        enterprise.add_enterprise_cli_args(parser)

    if HAS_LOCKFILE:
        lockfile.add_lockfile_cli_args(parser)

    args = parser.parse_args()

    # Issue #12: Normalize None to empty list after parsing
    if args.extra_index_url is None:
        args.extra_index_url = []

    # Issue #30: Validate --workers >= 1 to prevent Semaphore(0) deadlock
    if args.workers < 1:
        parser.error("--workers must be at least 1")

    return args

async def async_main():
    args = parse_args()
    setup_ui_logging(args.verbose, args.log_json)

    if not args.packages and not args.requirements:
        logger.error("ERROR: Please specify at least one target package name position string or link a file using '-r'.")
        sys.exit(1)

    targets = list(args.packages)
    if args.requirements:
        if not os.path.exists(args.requirements):
            logger.error(f"ERROR: Requirements file target missing: '{args.requirements}'")
            sys.exit(1)
        with open(args.requirements, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    targets.append(line)

    ent_config = {}
    if HAS_ENTERPRISE:
        ent_config = enterprise.apply_enterprise_config(args)

    http_client = HttpClient(max_connections=100, **ent_config)
    cache = LocalMetadataCache()
    state = ResolutionState()

    resolver = PackageResolver(
        http_client=http_client,
        cache=cache,
        state=state,
        target_py=args.python,
        target_abi=args.abi,
        target_plat=args.platform,
        pkg_format=args.format,
        index_url=args.index_url,
        extra_index_urls=args.extra_index_url,
        force_extract=args.force_extract
    )

    resolve_dependencies = not args.no_deps
    downloader = None
    download_failures = 0
    
    try:
        await resolver.resolve(targets, resolve_deps=resolve_dependencies, max_workers=args.workers)

        downloader = PackageDownloader(
            http_client=http_client,
            output_dir=args.output,
            require_hashes=args.require_hashes,
            verbose=args.verbose,
            max_workers=args.workers
        )

        download_failures = await downloader.download_all(state.download_queue)
        
    except asyncio.CancelledError:
        logger.warning("\nExecution was cancelled by the user. Cleaning up...")
        raise
    except SecurityError as e:
        logger.error(str(e))
        sys.exit(1)
    except PydlError as e:
        logger.error(str(e))
        sys.exit(1)
    finally:
        await http_client.close()
        cache.close()

    # --- Post-Execution Summary Block ---
    if downloader and downloader.successful_downloads_count > 0:
        logger.info(f"Successfully downloaded {downloader.successful_downloads_count} files to {downloader.output_dir}")
    elif downloader:
        if state.download_queue:
            logger.info(f"All requested packages are already up-to-date in {downloader.output_dir}")

    if downloader and downloader.downloaded_filenames_summary:
        downloader.downloaded_filenames_summary.sort()
        logger.info(f"Downloaded packages: {', '.join(downloader.downloaded_filenames_summary)}")

    if state.failed_packages:
        logger.error("Summary of Failures:")
        for failed in state.failed_packages:
            logger.error(f"  Could not find a version that satisfies the requirement {failed}")

    # Generate lockfile if requested and plugin available
    if HAS_LOCKFILE and getattr(args, "lockfile", None):
        lockfile.generate_lockfile(
            download_queue=state.download_queue,
            resolved_packages=state.resolved_packages,
            target_py=args.python,
            target_abi=args.abi,
            target_plat=args.platform,
            index_url=args.index_url,
            output_path=args.lockfile
        )

    # Issue #11: Exit with code 1 on resolution failures or download failures
    if state.failed_packages or download_failures > 0:
        sys.exit(1)

def main():
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        logger.error("Download cancelled by user.")
        sys.exit(130)

if __name__ == "__main__":
    main()