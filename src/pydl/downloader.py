import os
import sys
import hashlib
import hmac
import asyncio
import threading
import logging
from typing import List, Dict, Optional
from tqdm import tqdm
import aiofiles
import httpx

from .client import HttpClient
from .state import DownloadTask
from .resolver import format_size
from .exceptions import HashVerificationError, SecurityError

logger = logging.getLogger("pydl")

class PackageDownloader:
    """Asynchronously downloads packages concurrently, verifying their hashes, with async file I/O.
    
    Issue #10: Download logic consolidated into a single _download_single_file method.
    Issue #20: Single semaphore for concurrency control (HttpClient no longer has one).
    """
    def __init__(self, http_client: HttpClient, output_dir: str, require_hashes: bool, 
                 verbose: bool, max_workers: int = 8):
        self.http_client = http_client
        self.output_dir = os.path.abspath(output_dir)
        self.require_hashes = require_hashes
        self.verbose = verbose
        self.max_workers = max_workers

        self.successful_downloads_count = 0
        self.failed_downloads_count = 0
        self.downloaded_filenames_summary: List[str] = []
        self.state_lock = asyncio.Lock()

    async def _download_single_file(
        self,
        filename: str,
        url: str,
        size: int,
        expected_sha: Optional[str],
        per_file_pbar: Optional[tqdm] = None,
        global_pbar: Optional[tqdm] = None,
        tqdm_lock: Optional[threading.Lock] = None,
    ):
        """Core download logic shared by both verbose and non-verbose paths.
        
        Issue #8: Partial files are cleaned up on any failure.
        Issue #22: Uses aiofiles for true async file I/O instead of asyncio.to_thread per chunk.
        """
        target_path = os.path.join(self.output_dir, filename)
        download_succeeded = False

        try:
            sha_hash_factory = hashlib.sha256()

            async with self.http_client.stream_async("GET", url) as res:
                if res.status_code not in (200, 206):
                    raise httpx.HTTPStatusError(
                        f"Unexpected status code {res.status_code}",
                        request=res.request, response=res
                    )
                
                async with aiofiles.open(target_path, "wb") as f:
                    async for chunk in res.aiter_bytes(chunk_size=65536):
                        if chunk:
                            await f.write(chunk)
                            sha_hash_factory.update(chunk)
                            if per_file_pbar is not None and tqdm_lock is not None:
                                with tqdm_lock:
                                    per_file_pbar.update(len(chunk))
                            elif global_pbar is not None and tqdm_lock is not None:
                                with tqdm_lock:
                                    global_pbar.update(len(chunk))

            # Hash verification
            if expected_sha:
                actual_hash = sha_hash_factory.hexdigest()
                if not hmac.compare_digest(actual_hash, expected_sha):
                    raise HashVerificationError(filename, expected_sha, actual_hash)

            download_succeeded = True
            async with self.state_lock:
                self.successful_downloads_count += 1
                self.downloaded_filenames_summary.append(filename)

            if self.verbose:
                tqdm.write(f"  Saved {filename} ({format_size(size)})")

        except HashVerificationError:
            # Hash failures always remove the file and re-raise
            if os.path.exists(target_path):
                os.remove(target_path)
            raise
        except Exception as e:
            logger.error(f"Error during download of {filename}: {e}")
            raise
        finally:
            # Issue #8: Clean up partial files on any failure
            if not download_succeeded and os.path.exists(target_path):
                try:
                    os.remove(target_path)
                except OSError:
                    pass

    async def download_all(self, download_queue: Dict[str, DownloadTask]) -> int:
        """Download all queued files. Returns the number of failed downloads.
        
        Issue #9: Failures from asyncio.gather are collected and counted instead of silently swallowed.
        Issue #16: require_hashes is checked upfront for ALL files before starting any downloads.
        """
        if not download_queue:
            return 0

        os.makedirs(self.output_dir, exist_ok=True)

        # Issue #16: Upfront require_hashes check — fail the entire run if any file lacks a hash
        if self.require_hashes:
            missing_hash_files = [
                fname for fname, task in download_queue.items()
                if not task.expected_sha
            ]
            if missing_hash_files:
                for fname in missing_hash_files:
                    logger.error(f"  Security Alert: Missing hash for {fname} and --require-hashes is enabled.")
                raise SecurityError(
                    f"--require-hashes is enabled but {len(missing_hash_files)} file(s) lack SHA-256 hashes: "
                    + ", ".join(missing_hash_files[:5])
                    + ("..." if len(missing_hash_files) > 5 else "")
                )

        actual_download_targets = {}
        # Deterministic download execution order (reproducible sorting)
        sorted_filenames = sorted(list(download_queue.keys()))
        for filename in sorted_filenames:
            task = download_queue[filename]
            target_path = os.path.join(self.output_dir, filename)
            if os.path.exists(target_path):
                logger.info(f"  {filename} already found in destination folder")
                async with self.state_lock:
                    self.downloaded_filenames_summary.append(filename)
            else:
                actual_download_targets[filename] = task

        if not actual_download_targets:
            return 0

        tqdm_lock = threading.Lock()
        sem = asyncio.Semaphore(self.max_workers)

        if self.verbose:
            available_slots = list(range(self.max_workers))
            for _ in range(self.max_workers):
                sys.stdout.write("\n")
            sys.stdout.flush()

            async def sem_worker(fname, task_url, task_size, task_sha):
                async with sem:
                    pos = None
                    pbar = None
                    try:
                        with tqdm_lock:
                            pos = available_slots.pop(0)
                        short_name = fname if len(fname) <= 30 else f"{fname[:14]}...{fname[-13:]}"
                        with tqdm_lock:
                            pbar = tqdm(
                                total=task_size if task_size > 0 else None,
                                position=pos,
                                desc=f" Fetching {short_name}",
                                unit="B",
                                unit_scale=True,
                                leave=False
                            )
                        await self._download_single_file(
                            fname, task_url, task_size, task_sha,
                            per_file_pbar=pbar, tqdm_lock=tqdm_lock
                        )
                    finally:
                        if pbar is not None:
                            with tqdm_lock:
                                pbar.close()
                        if pos is not None:
                            with tqdm_lock:
                                available_slots.append(pos)
                                available_slots.sort()

            tasks = [
                sem_worker(fname, task.url, task.size, task.expected_sha)
                for fname, task in actual_download_targets.items()
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            print("\n" * (self.max_workers - 1))

        else:
            total_bytes = sum(task.size for task in actual_download_targets.values() if task.size > 0)
            global_pbar = tqdm(
                total=total_bytes if total_bytes > 0 else None,
                desc="Downloading",
                unit="B",
                unit_scale=True
            )

            async def sem_worker_global(fname, task_url, task_size, task_sha):
                async with sem:
                    await self._download_single_file(
                        fname, task_url, task_size, task_sha,
                        global_pbar=global_pbar, tqdm_lock=tqdm_lock
                    )

            tasks = [
                sem_worker_global(fname, task.url, task.size, task.expected_sha)
                for fname, task in actual_download_targets.items()
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            global_pbar.close()

        # Issue #9: Collect and count failures instead of silently swallowing them
        failure_count = 0
        for result in results:
            if isinstance(result, Exception):
                failure_count += 1
                # Already logged inside _download_single_file, but log summary-level too
                logger.debug(f"Download task exception: {result}")

        async with self.state_lock:
            self.failed_downloads_count = failure_count

        return failure_count
