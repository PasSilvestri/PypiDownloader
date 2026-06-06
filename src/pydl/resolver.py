import os
import sys
import io
import zipfile
import tarfile
import tempfile
import urllib.parse
import re
import email
import asyncio
import logging
import functools
from typing import List, Tuple, Set, Dict, Optional

import packaging.tags
from packaging.requirements import Requirement
from packaging.utils import parse_wheel_filename
from packaging.version import parse as parse_version

from .client import HttpClient, RemoteFileWrapper
from .cache import LocalMetadataCache
from .parser import HTMLIndexParser
from .state import ResolutionState, DownloadTask
from .exceptions import PackageNotFoundError

logger = logging.getLogger("pydl")

# --- Helper Utilities ---
def normalize_python_version(version_str: str) -> str:
    version_str = version_str.strip()
    if re.match(r"^(cp|py)\d+$", version_str):
        return version_str
    if re.match(r"^\d+\.\d+$", version_str):
        clean = version_str.replace(".", "")
        return f"cp{clean}"
    if re.match(r"^\d+$", version_str):
        return f"cp{version_str}"
    raise ValueError(f"Invalid Python version format: {version_str}")

def format_size(bytes_size: int) -> str:
    if bytes_size is None or bytes_size < 0:
        return "unknown size"
    elif bytes_size < 1024 * 1024:
        return f"{bytes_size / 1024:.1f} kB"
    return f"{bytes_size / (1024 * 1024):.1f} MB"

def format_req_for_cli(req: Requirement) -> str:
    extras_str = f"[{','.join(req.extras)}]" if req.extras else ""
    return f"{req.name}{extras_str}{req.specifier}"

def extract_version_from_filename(filename: str, package_name: str) -> Optional[str]:
    if filename.endswith(".whl"):
        try:
            _, version, _, _ = parse_wheel_filename(filename)
            return str(version)
        except Exception:
            return None
    else:
        base = filename
        for ext in [".tar.gz", ".zip", ".tgz", ".tar.bz2", ".tar.xz"]:
            if base.endswith(ext):
                base = base[:-len(ext)]
                break
        if base.lower().startswith(package_name.lower() + "-"):
            return base[len(package_name) + 1:]
        return None

def is_safe_path(path: str) -> bool:
    """Ensures paths resolved relative to the current directory do not escape it.
    
    Issue #1: Uses os.path.commonpath instead of startswith to prevent
    the classic prefix bypass (e.g. '/foobar/evil' passing for base '/foo').
    """
    base = os.path.abspath(".")
    target = os.path.abspath(os.path.join(base, path))
    try:
        return os.path.commonpath([base, target]) == base
    except ValueError:
        # On Windows, commonpath raises ValueError if paths are on different drives
        return False

# --- Dynamic Host Environment Discovery ---
try:
    host_tag = next(packaging.tags.sys_tags())
    DEFAULT_PY = host_tag.interpreter
    DEFAULT_ABI = host_tag.abi
    DEFAULT_PLAT = host_tag.platform
except Exception:
    DEFAULT_PY = f"cp{sys.version_info.major}{sys.version_info.minor}"
    DEFAULT_ABI = f"cp{sys.version_info.major}{sys.version_info.minor}"
    DEFAULT_PLAT = "any"

def get_python_version_from_tag(py_tag: str) -> Optional[Tuple[int, int]]:
    m = re.match(r"^(?:cp|py)(\d)(\d+)$", py_tag)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    m2 = re.match(r"^(?:cp|py)(\d)$", py_tag)
    if m2:
        return (int(m2.group(1)), 0)
    return None

@functools.lru_cache(maxsize=16)
def get_supported_tags(target_py: str, target_abi: str, target_plat: str) -> Tuple[packaging.tags.Tag, ...]:
    """Issue #25: Cached with lru_cache to avoid recomputing tag lists on every resolve() call.
    Returns a tuple (hashable) instead of list for cache compatibility.
    """
    from packaging.tags import cpython_tags, generic_tags, compatible_tags
    if target_py == DEFAULT_PY and target_abi == DEFAULT_ABI and target_plat == DEFAULT_PLAT:
        try:
            result = list(packaging.tags.sys_tags())
            # Deduplicate preserving order
            seen = set()
            unique_tags = []
            for tag in result:
                if tag not in seen:
                    seen.add(tag)
                    unique_tags.append(tag)
            return tuple(unique_tags)
        except Exception:
            pass

    py_version = get_python_version_from_tag(target_py)
    interp_name = "cp"
    if target_py.startswith("cp"):
        interp_name = "cp"
    elif target_py.startswith("py"):
        interp_name = "py"

    abis = [target_abi] if target_abi else None
    if abis and "none" not in abis:
        abis.append("none")

    platforms = [target_plat] if target_plat else None
    if platforms and "any" not in platforms:
        platforms.append("any")

    tags = []
    if interp_name == "cp" and py_version:
        tags.extend(cpython_tags(python_version=py_version, abis=abis, platforms=platforms))
    else:
        tags.extend(generic_tags(interpreter=target_py, abis=abis, platforms=platforms))

    tags.extend(compatible_tags(python_version=py_version, interpreter=target_py, platforms=platforms))

    # Deduplicate preserving order
    seen = set()
    unique_tags = []
    for tag in tags:
        if tag not in seen:
            seen.add(tag)
            unique_tags.append(tag)
    return tuple(unique_tags)


def build_marker_environment(target_py: str, target_plat: str, extra: str) -> dict:
    """Dynamically builds a complete PEP 508 environment dictionary based on resolution targets."""
    py_version = get_python_version_from_tag(target_py)
    if py_version:
        major, minor = py_version
        python_version_str = f"{major}.{minor}"
        python_full_version_str = f"{major}.{minor}.0"
    else:
        python_version_str = "3.10"
        python_full_version_str = "3.10.0"

    if target_py.startswith("cp"):
        impl_name = "cpython"
        impl_version = python_full_version_str
        impl_plat = "CPython"
    elif target_py.startswith("pp"):
        impl_name = "pypy"
        impl_version = python_full_version_str
        impl_plat = "PyPy"
    else:
        impl_name = "cpython"
        impl_version = python_full_version_str
        impl_plat = "CPython"

    plat_lower = target_plat.lower()
    if "win" in plat_lower:
        sys_plat = "win32"
        os_name = "nt"
        plat_system = "Windows"
        plat_machine = "AMD64" if "amd64" in plat_lower else "x86"
    elif "linux" in plat_lower:
        sys_plat = "linux"
        os_name = "posix"
        plat_system = "Linux"
        plat_machine = "x86_64" if "x86_64" in plat_lower else "i686" if "i686" in plat_lower else "aarch64" if "aarch64" in plat_lower else "armv7l"
    elif "macos" in plat_lower or "darwin" in plat_lower:
        sys_plat = "darwin"
        os_name = "posix"
        plat_system = "Darwin"
        plat_machine = "x86_64" if "x86_64" in plat_lower else "arm64"
    else:
        sys_plat = sys.platform
        os_name = os.name
        plat_system = "Linux" if os_name == "posix" else "Windows"
        plat_machine = "x86_64"

    return {
        "implementation_name": impl_name,
        "implementation_version": impl_version,
        "os_name": os_name,
        "platform_machine": plat_machine,
        "platform_release": "",
        "platform_system": plat_system,
        "platform_version": "",
        "python_full_version": python_full_version_str,
        "platform_python_implementation": impl_plat,
        "python_version": python_version_str,
        "sys_platform": sys_plat,
        "extra": extra
    }


class PackageResolver:
    """Asynchronously resolves dependency packages and gathers download metadata using non-blocking I/O."""
    def __init__(self, http_client: HttpClient, cache: LocalMetadataCache, state: ResolutionState,
                 target_py: str, target_abi: str, target_plat: str, pkg_format: str, 
                 index_url: str, extra_index_urls: List[str], force_extract: bool):
        self.http_client = http_client
        self.cache = cache
        self.state = state
        self.target_py = normalize_python_version(target_py)
        self.target_abi = target_abi
        self.target_plat = target_plat
        self.pkg_format = pkg_format
        self.index_url = index_url
        self.extra_index_urls = extra_index_urls
        self.force_extract = force_extract

        self.queue = asyncio.Queue()
        # Issue #19: Lock managed by resolver, not by the state dataclass
        self.lock = asyncio.Lock()

    def match_release_files(self, urls: List[dict], supported_tags) -> Optional[dict]:
        valid_wheels = []
        sdists = []

        for file_info in urls:
            filename = file_info["filename"]
            if filename.endswith(".whl"):
                try:
                    _, _, _, tags = parse_wheel_filename(filename)
                    # Rank wheel by the first matching tag index
                    priority = float("inf")
                    for idx, tag in enumerate(supported_tags):
                        if tag in tags:
                            priority = idx
                            break
                    
                    if priority != float("inf"):
                        valid_wheels.append((priority, file_info))
                except Exception:
                    continue
            elif filename.endswith((".tar.gz", ".zip", ".tgz", ".tar.bz2", ".tar.xz")):
                sdists.append(file_info)

        # Sort wheels by priority (ascending)
        valid_wheels.sort(key=lambda x: x[0])

        if self.pkg_format == "wheel":
            if valid_wheels:
                return valid_wheels[0][1]
            elif sdists:
                return sdists[0]
        elif self.pkg_format == "sdist" and sdists:
            return sdists[0]

        if valid_wheels:
            return valid_wheels[0][1]
        elif sdists:
            return sdists[0]
        return None

    def extract_metadata_from_archive(self, file_path: str) -> List[str]:
        metadata_content = ""
        try:
            if zipfile.is_zipfile(file_path):
                with zipfile.ZipFile(file_path) as z:
                    for name in z.namelist():
                        if not is_safe_path(name):
                            continue
                        if name.endswith(".dist-info/METADATA"):
                            metadata_content = z.read(name).decode("utf-8", errors="ignore")
                            break
            elif file_path.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
                # Issue #4: Use "r:*" for auto-detection of compression format
                with tarfile.open(file_path, "r:*") as t:
                    for member in t.getmembers():
                        if not is_safe_path(member.name):
                            continue
                        if member.name.endswith(("PKG-INFO", ".dist-info/METADATA")):
                            f = t.extractfile(member)
                            if f:
                                metadata_content = f.read().decode("utf-8", errors="ignore")
                                break
        except Exception as e:
            logger.debug(f"Failed extracting archive {file_path}: {e}")

        msg = email.message_from_string(metadata_content)
        return msg.get_all("Requires-Dist", []) or []

    async def fetch_files_from_index(self, index_url: str, package_name: str) -> List[dict]:
        files = []
        index_url_clean = index_url.rstrip("/")
        json_url = (
            f"{index_url_clean}/{package_name}/json"
            if "pypi.org" not in index_url_clean
            else f"https://pypi.org/pypi/{package_name}/json"
        )

        # 1. Warehouse JSON API Lookup
        try:
            response = await self.http_client.request_async("GET", json_url, timeout=5.0)
            if response.status_code == 200:
                data = response.json()
                releases = data.get("releases", {})
                
                # Issue #5: Extract requires_dist from per-version release data
                # data["info"]["requires_dist"] only reflects the latest version.
                # For each version, check if that version's files contain requires_python
                # metadata, but requires_dist must come from per-version JSON.
                latest_version = data.get("info", {}).get("version")
                latest_requires_dist = data.get("info", {}).get("requires_dist")
                
                for version, file_list in releases.items():
                    # requires_dist from the top-level info is only valid for the latest version
                    version_requires_dist = latest_requires_dist if version == latest_version else None
                    
                    for f_info in file_list:
                        files.append({
                            "filename": f_info["filename"],
                            "url": f_info["url"],
                            "size": f_info.get("size", -1),
                            "version": version,
                            "sha256": f_info.get("digests", {}).get("sha256"),
                            "yanked": f_info.get("yanked", False),
                            "requires_dist": version_requires_dist,
                        })
                if files:
                    return files
        except Exception as e:
            logger.debug(f"Warehouse JSON fetch failed for {package_name} on {index_url}: {e}")

        # 2. PEP 691 JSON Simple API
        simple_url = f"{index_url_clean}/{package_name}/"
        headers = {
            "Accept": "application/vnd.pypi.simple.v1+json, application/vnd.pypi.simple.v1+html;q=0.1"
        }
        try:
            response = await self.http_client.request_async("GET", simple_url, headers=headers)
            if response.status_code == 200:
                content_type = response.headers.get("content-type", "")
                if "application/vnd.pypi.simple.v1+json" in content_type:
                    data = response.json()
                    for f_info in data.get("files", []):
                        expected_sha = f_info.get("hashes", {}).get("sha256")
                        version = extract_version_from_filename(f_info["filename"], package_name)
                        if version:
                            files.append({
                                "filename": f_info["filename"],
                                "url": f_info["url"],
                                "size": f_info.get("size", -1),
                                "version": version,
                                "sha256": expected_sha,
                                "yanked": f_info.get("yanked", False),
                                "requires_dist": None,
                            })
                    return files

                # 3. Fallback Channel: Parse PEP 503 HTML Simple Directory in Thread Pool
                def parse_html():
                    parser = HTMLIndexParser()
                    parser.feed(response.text)
                    return parser.links

                parsed_links = await asyncio.to_thread(parse_html)

                for href, text, yanked_info in parsed_links:
                    filename = text.strip()
                    if not filename.endswith((".whl", ".tar.gz", ".zip", ".tgz", ".tar.bz2", ".tar.xz")):
                        filename = href.split("/")[-1].split("#")[0]

                    full_url = urllib.parse.urljoin(simple_url, href)
                    version = extract_version_from_filename(filename, package_name)
                    sha256_match = re.search(r"#sha256=([a-fA-F0-9]+)", href)
                    expected_sha = sha256_match.group(1) if sha256_match else None

                    # Issue #21: Use data-yanked attribute from the HTML parser
                    is_yanked = yanked_info is not None

                    if version:
                        files.append({
                            "filename": filename,
                            "url": full_url,
                            "size": -1,
                            "version": version,
                            "sha256": expected_sha,
                            "yanked": is_yanked,
                            "requires_dist": None,
                        })
        except Exception as e:
            logger.debug(f"Simple API fetch failed for {package_name} on {index_url}: {e}")

        return files

    async def fetch_pypi_json_cached(self, name: str, version: str) -> Optional[dict]:
        key = (name.lower(), version)
        async with self.lock:
            if key in self.state.metadata_cache:
                return self.state.metadata_cache[key]
        
        url = f"https://pypi.org/pypi/{name}/{version}/json"
        data = None
        try:
            response = await self.http_client.request_async("GET", url)
            if response.status_code == 200:
                data = response.json()
        except Exception as e:
            logger.debug(f"Failed to fetch PyPI JSON from {url}: {e}")

        async with self.lock:
            self.state.metadata_cache[key] = data
        return data

    async def _resolve_worker(self, resolve_deps: bool, supported_tags):
        while True:
            task = await self.queue.get()
            if task is None:
                self.queue.task_done()
                break

            req_str, parent_extras, is_root = task
            try:
                await self._execute_single_package_resolution(req_str, resolve_deps, parent_extras, is_root, supported_tags)
            except Exception as e:
                logger.debug(f"Error handling task node {req_str}: {e}", exc_info=True)
            finally:
                self.queue.task_done()

    async def _execute_single_package_resolution(self, req_str: str, resolve_deps: bool, parent_extras, is_root: bool, supported_tags):
        try:
            req = Requirement(req_str)
        except Exception as e:
            logger.error(f"  Invalid requirement format: {req_str} - {e}")
            if is_root:
                async with self.lock:
                    self.state.failed_packages.append(req_str)
            return

        # Issue #3: TOCTOU fix — use pending_resolutions set to claim the key atomically
        cache_key = (req.name.lower(), str(req.specifier))
        async with self.lock:
            if cache_key in self.state.resolution_cache:
                return
            if cache_key in self.state.pending_resolutions:
                return
            self.state.pending_resolutions.add(cache_key)

        cache_lookup_name = req.name.lower()
        logger.info(f"Collecting {format_req_for_cli(req)}")

        all_files = await self.cache.get(cache_lookup_name)

        if not all_files:
            all_files = []
            configured_indices = [self.index_url] + self.extra_index_urls
            
            tasks = [self.fetch_files_from_index(index, req.name) for index in configured_indices]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for res in results:
                if isinstance(res, Exception):
                    logger.debug(f"Index fetch task raised exception: {res}")
                elif res:
                    all_files.extend(res)

            if all_files:
                await self.cache.set(cache_lookup_name, all_files)

        if not all_files:
            logger.error(f"  Could not find a version that satisfies the requirement {req.name}")
            if is_root:
                async with self.lock:
                    self.state.failed_packages.append(req_str)
            return

        matching_versions = []
        for f in all_files:
            try:
                # Filter out yanked versions
                if f.get("yanked", False):
                    continue

                ver = parse_version(f["version"])
                
                # Filter out pre-releases unless requested
                if ver.is_prerelease and not req.specifier.prereleases:
                    allow_prereleases = False
                    for spec in req.specifier:
                        if parse_version(spec.version).is_prerelease:
                            allow_prereleases = True
                            break
                    if not allow_prereleases:
                        continue

                if ver in req.specifier:
                    matching_versions.append(ver)
            except Exception:
                continue

        # Issue #23: Use max() instead of sorted()[-1] — O(n) vs O(n log n)
        if not matching_versions:
            logger.error(f"  No matching distributions found for constraints: {req.name}")
            if is_root:
                async with self.lock:
                    self.state.failed_packages.append(req_str)
            return

        selected_version = max(matching_versions)
        normalized_identifier = f"{req.name}=={selected_version}"

        async with self.lock:
            self.state.resolution_cache[cache_key] = str(selected_version)
            if normalized_identifier in self.state.resolved_packages:
                return
            self.state.resolved_packages.add(normalized_identifier)

        version_files = [f for f in all_files if f["version"] == str(selected_version)]
        chosen_file = self.match_release_files(version_files, supported_tags)

        if not chosen_file:
            logger.warning(f"  Skipping {req.name}: No compatible distribution variants found.")
            if is_root:
                async with self.lock:
                    self.state.failed_packages.append(req_str)
            return

        filename = chosen_file["filename"]
        download_url = chosen_file["url"]
        file_size = chosen_file.get("size", -1)
        expected_sha = chosen_file.get("sha256")

        async with self.lock:
            self.state.download_queue[filename] = DownloadTask(download_url, file_size, expected_sha)

        if not resolve_deps:
            return

        raw_requires_dist = chosen_file.get("requires_dist")

        if raw_requires_dist is None and "pypi.org" in download_url:
            version_data = await self.fetch_pypi_json_cached(req.name, str(selected_version))
            if version_data:
                raw_requires_dist = version_data.get("info", {}).get("requires_dist")

        if raw_requires_dist is None and not self.force_extract and filename.endswith(".whl"):
            try:
                head = await self.http_client.request_async("HEAD", download_url)
                cl = int(head.headers.get("Content-Length", 0))
                if cl > 0:
                    def extract_range_metadata():
                        remote_file = RemoteFileWrapper(self.http_client, download_url, cl)
                        with zipfile.ZipFile(remote_file) as z:
                            for name in z.namelist():
                                if not is_safe_path(name):
                                    continue
                                if name.endswith(".dist-info/METADATA"):
                                    metadata_content = z.read(name).decode("utf-8", errors="ignore")
                                    msg = email.message_from_string(metadata_content)
                                    return msg.get_all("Requires-Dist", [])
                        return None
                    raw_requires_dist = await asyncio.to_thread(extract_range_metadata)
            except Exception as e:
                logger.debug(f"Range-request metadata extraction failed for {filename}: {e}")

        if raw_requires_dist is None:
            def download_and_extract_metadata():
                with tempfile.TemporaryDirectory() as temp_dir:
                    temp_file_path = os.path.join(temp_dir, filename)
                    try:
                        res = self.http_client.request_sync("GET", download_url)
                        with open(temp_file_path, "wb") as f:
                            f.write(res.content)
                        return self.extract_metadata_from_archive(temp_file_path)
                    except Exception as e:
                        logger.debug(f"Full download metadata extraction failed for {filename}: {e}")
                        return None
            raw_requires_dist = await asyncio.to_thread(download_and_extract_metadata)
            if raw_requires_dist:
                chosen_file["requires_dist"] = raw_requires_dist

        if raw_requires_dist:
            current_extras = req.extras if req.extras else (parent_extras if parent_extras else set())

            for dep_raw in raw_requires_dist:
                try:
                    dep_req = Requirement(dep_raw)
                    if dep_req.marker:
                        extras_to_check = list(current_extras) if current_extras else [""]
                        matched = False
                        for ext in extras_to_check:
                            env_marker_context = build_marker_environment(self.target_py, self.target_plat, ext)
                            if dep_req.marker.evaluate(env_marker_context):
                                matched = True
                                break
                        if not matched:
                            continue

                    # Issue #2: Track by (name, specifier) instead of just name
                    # This prevents silently dropping constraints when different parents
                    # require the same package with different version specifiers.
                    dep_key = (dep_req.name.lower(), str(dep_req.specifier))
                    async with self.lock:
                        if dep_key in self.state.enqueued_requirements:
                            continue
                        self.state.enqueued_requirements.add(dep_key)

                    await self.queue.put((str(dep_req), current_extras, False))
                except Exception as e:
                    logger.debug(f"Skipping unparseable requirement: {dep_raw} - {e}")

    async def resolve(self, targets: List[str], resolve_deps: bool, max_workers: int = 8):
        supported_tags = get_supported_tags(self.target_py, self.target_abi, self.target_plat)

        for target in targets:
            try:
                req = Requirement(target)
                # Issue #2: Use (name, specifier) tuple for deduplication
                req_key = (req.name.lower(), str(req.specifier))
                async with self.lock:
                    if req_key not in self.state.enqueued_requirements:
                        self.state.enqueued_requirements.add(req_key)
                        await self.queue.put((target, None, True))
            except Exception:
                await self.queue.put((target, None, True))

        workers_count = min(max_workers, 16)
        workers = [
            asyncio.create_task(self._resolve_worker(resolve_deps, supported_tags))
            for _ in range(workers_count)
        ]

        await self.queue.join()

        for _ in range(workers_count):
            await self.queue.put(None)

        await asyncio.gather(*workers)
