# PyPI Downloader Engine (pydl)

[![Python Support](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

A high-performance, asynchronous, and platform-agnostic PyPI package downloader utility. `pydl` enables you to resolve, fetch, and verify Python packages and their complete recursive dependency trees for **any** target platform, Python version, or ABI—without requiring packages to be installed on your local host system.

---

## 🚀 Key Features

* **Platform-Targeted Resolution**: Resolve package dependency graphs for a custom target system (e.g., Python `3.10`, ABI `cp310`, Platform `manylinux2014_x86_64`) rather than relying on your host machine's specifications.
* **Asynchronous Concurrency**: Built on `asyncio`, utilizing connection-pooled `httpx` and non-blocking `aiofiles` I/O to maximize download speed and efficiency.
* **HTTP Range-Request Metadata Extraction**: Optimistically extracts wheel metadata using HTTP `Range` requests, skipping downloading full files during dependency resolution.
* **Reliability and Resilience**:
  * Multi-attempt HTTP retries with exponential backoff.
  * Thread-safe, WAL-enabled local SQLite metadata cache to prevent redundant API fetches.
  * Auto-cleanup of partial files on any download failure.
* **Robust Enterprise Security**:
  * Mandatory cryptographic SHA-256 integrity verification.
  * Path-traversal checks to prevent malicious archives from writing outside the target directories.
  * Strict mode (`--require-hashes`) that aborts execution if any index fails to provide file hashes.
  * Structured JSON logging option for integration with modern CI/CD pipelines.
* **Extensible Plugin Architecture**: Pre-configured plugins for lockfile generation (`lockfile.py`) and enterprise configurations (`enterprise.py` for proxies, custom CA bundles, bearer token auth, and structured telemetry).

---

## 🗺️ Architecture and Internals

`pydl` utilizes asynchronous HTTP connection pooling, persistent SQLite-backed metadata caching, and optimistic HTTP Range request metadata extraction. 

For a detailed look at how the resolution workflow behaves or to explore the repository file breakdown, see the [Architecture and Technical Details](ARCHITECTURE.md) document.

---

## 📥 Installation

Ensure you have **Python 3.9** or later installed.

1. Clone or download the repository:
   ```bash
   git clone https://github.com/PasSilvestri/pydl.git
   cd pydl
   ```

2. Create and activate a virtual environment:
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows use: venv\Scripts\activate
   ```

3. Install the package in editable mode:
   ```bash
   pip install -e .
   ```
   This will automatically install all core dependencies (`httpx`, `packaging`, `tqdm`, `aiofiles`) and register the `pydl` CLI command on your system path.

---

## 📖 CLI Usage

After installation, you can execute the utility using the `pydl` CLI command (or via `python -m pydl`). Run `pydl --help` to view all available options:

```text
usage: pydl [-h] [-r REQUIREMENTS] [--no-deps] [--index-url INDEX_URL] [--extra-index-url EXTRA_INDEX_URL]
            [--python PYTHON] [--abi ABI] [--platform PLATFORM] [--format {wheel,sdist}] [-o OUTPUT]
            [-w WORKERS] [--force-extract] [-v] [--log-json] [--require-hashes]
            [packages ...]

High-Speed Parallel PyPI Package Downloader Utility Engine.

positional arguments:
  packages              Space-separated list of target modules to fetch.

options:
  -h, --help            show this help message and exit
  -r REQUIREMENTS, --requirements REQUIREMENTS
                        Path location routing to an input requirements text manifest file.
  --no-deps             Deactivate nested down-tree dependency mapping crawls.
  --index-url INDEX_URL
                        Base URL of Python Package Index directory. (default: https://pypi.org/simple)
  --extra-index-url EXTRA_INDEX_URL
                        Extra URLs of package indexes to check concurrently.
  --python PYTHON       Target system platform Python version notation string.
  --abi ABI             Target application binary interface standard validation identifier tag.
  --platform PLATFORM   Target processing operating framework hardware system environment.
  --format {wheel,sdist}
                        Strict target archive extraction layout compression style. (default: wheel)
  -o OUTPUT, --output OUTPUT
                        Directory destination path for final downloaded files. (default: ./packages)
  -w WORKERS, --workers WORKERS
                        Number of concurrent download connection worker threads. (default: 8)
  --force-extract       Force full binary download lookahead metadata discovery, skipping HTTP Range requests.
  -v, --verbose         Expose deep target resolution source download paths tracking metrics links logs.
  --log-json            Format stdout as structured JSON for CI/CD log parsers.
  --require-hashes      Strict Mode: Fail immediately if a package index does not provide a verification hash.
```

### Examples

#### 1. Basic Package Downloader
Download `requests` and all its dependencies into the default `./packages` directory:
```bash
pydl requests
```

#### 2. Downloader using a Requirements File
Download all packages specified in a requirements manifest:
```bash
pydl -r requirements.txt
```

#### 3. Platform & Version Targeting
Download dependencies optimized for a production target environment running **Python 3.10 on 64-bit Linux**, regardless of what operating system `pydl` is currently running on. The `--python` argument accepts formats like `3.10`, `310`, or `cp310`:
```bash
pydl requests --python 3.10 --abi cp310 --platform manylinux2014_x86_64
```

#### 4. Strict Security Check & JSON Output
Enforce that all packages are downloaded only if they have valid verification hashes from the index, and format the logs as JSON for a CI system:
```bash
pydl fastapi --require-hashes --log-json
```

---

## 🔌 Plugins and Extensibility (Extras)

`pydl` features a modular, dependency-aware plugin architecture. The plugin files are included in the package, but their options and code are **automatically activated** only if the corresponding optional dependencies (extras) are installed. This keeps the core package loading extremely fast and dependency-free.

### Installing with Extras

* **Core Only** (Default lightweight setup):
  ```bash
  pip install pydl
  ```
  *(Plugins are disabled and their CLI arguments are hidden.)*

* **Enable Lockfile Generation** (Installs `jsonschema`):
  ```bash
  pip install pydl[lockfile]
  ```
  *(Activates the `--lockfile` CLI options.)*

* **Enable Enterprise Features** (Installs `cryptography`):
  ```bash
  pip install pydl[enterprise]
  ```
  *(Activates the `--proxy`, `--cert`, `--auth-token`, and `--telemetry` CLI options.)*

* **Enable Everything**:
  ```bash
  pip install pydl[lockfile,enterprise]
  ```

---

### Available Plugins

#### 1. Lockfile Plugin (`src/pydl/lockfile.py`)
Provides reproducible builds similar to `pip-compile` by generating a JSON lockfile recording exact URLs, sizes, and SHA-256 hashes (`pydl-lock.json`). Activated by installing `pydl[lockfile]`.

#### 2. Enterprise Configuration Plugin (`src/pydl/enterprise.py`)
Adds credentials support for private package indices (bearer tokens, `.netrc` lookup), custom SSL certificate bundles for enterprise PKI, proxies, and structured telemetry summaries. Activated by installing `pydl[enterprise]`.

---

## 🛡️ License

This project is licensed under the MIT License. See [LICENSE](LICENSE) or the header license fields for details.
