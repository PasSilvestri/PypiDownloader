"""
Lockfile generation plugin for pydl.

Issue #29: Produces a reproducible lockfile after resolution, similar to pip-compile.
The lockfile records exact versions, hashes, and download URLs so that
re-running with --lockfile produces identical results regardless of PyPI changes.

This module is intentionally separate from core pydl.
"""

import json
import logging
from datetime import datetime, timezone
from typing import Dict, Optional

from .state import DownloadTask

logger = logging.getLogger("pydl")

LOCKFILE_VERSION = "1.0"


def generate_lockfile(
    download_queue: Dict[str, DownloadTask],
    resolved_packages: set,
    target_py: str,
    target_abi: str,
    target_plat: str,
    index_url: str,
    output_path: str = "pydl-lock.json",
) -> str:
    """Generate a JSON lockfile from resolved download state.
    
    Args:
        download_queue: The resolved filename → DownloadTask mapping.
        resolved_packages: Set of "name==version" strings from resolution.
        target_py: Target Python interpreter tag.
        target_abi: Target ABI tag.
        target_plat: Target platform tag.
        index_url: Primary index URL used for resolution.
        output_path: Path to write the lockfile.
    
    Returns:
        The path to the written lockfile.
    """
    packages = {}
    for filename, task in sorted(download_queue.items()):
        packages[filename] = {
            "url": task.url,
            "size": task.size,
            "sha256": task.expected_sha,
        }

    lockfile_data = {
        "lockfile_version": LOCKFILE_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generator": "pydl",
        "resolution_target": {
            "python": target_py,
            "abi": target_abi,
            "platform": target_plat,
            "index_url": index_url,
        },
        "resolved": sorted(list(resolved_packages)),
        "files": packages,
    }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(lockfile_data, f, indent=2, ensure_ascii=False)
        f.write("\n")

    logger.info(f"Lockfile written to: {output_path}")
    return output_path


def load_lockfile(lockfile_path: str) -> Optional[dict]:
    """Load and validate a pydl lockfile.
    
    Returns the parsed lockfile dict, or None if the file is invalid.
    """
    try:
        with open(lockfile_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        
        if data.get("lockfile_version") != LOCKFILE_VERSION:
            logger.warning(
                f"Lockfile version mismatch: expected {LOCKFILE_VERSION}, "
                f"got {data.get('lockfile_version')}"
            )
            return None
        
        if "files" not in data:
            logger.warning("Lockfile missing 'files' section.")
            return None
        
        return data
    
    except (json.JSONDecodeError, OSError) as e:
        logger.error(f"Failed to load lockfile {lockfile_path}: {e}")
        return None


def add_lockfile_cli_args(parser):
    """Add lockfile-related CLI arguments.
    
    Usage:
        from lockfile import add_lockfile_cli_args
        add_lockfile_cli_args(parser)
    """
    lockfile_group = parser.add_argument_group("Lockfile Options")
    lockfile_group.add_argument(
        "--lockfile", default=None, metavar="PATH",
        help="Write a JSON lockfile to the specified path after resolution. "
             "Enables reproducible builds."
    )
