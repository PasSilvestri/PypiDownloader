# Architecture and Technical Details

This document provides a deep dive into the inner workings, workflow, and codebase structure of the `pydl` utility. It is intended for developers, contributors, or anyone wishing to customize or fork the project.

---

## 🗺️ How it Works

The flowchart below demonstrates the path of package resolution and downloading in the `pydl` engine:

```mermaid
graph TD
    A[Start: CLI Input packages/manifest] --> B[Initialize HttpClient, Cache, and ResolutionState]
    B --> C[Fetch Metadata from Configured Indexes simple/JSON API]
    C --> D{Check Cache?}
    D -- Hit --> E[Read Cached Files List]
    D -- Miss --> F[Perform Concurrently HTTP Requests & Save Cache]
    E --> G[Filter Versions by Specifiers & PEP 425 Tags]
    F --> G
    G --> H[Select Best Match]
    H --> I{Extract Dependencies?}
    I -- HTTP Range Request --> J[Zip Range Lookup for dist-info/METADATA]
    I -- Fallback --> K[Download Archive to Temp Directory & Extract]
    J --> L[Parse PEP 508 Markers / Add deps to Queue]
    K --> L
    L --> M{More Packages in Queue?}
    M -- Yes --> C
    M -- No --> N[Start Concurrent Downloads via Semaphore]
    N --> O[Write Files asynchronously with aiofiles]
    O --> P[Calculate & Verify SHA-256 Hashes]
    P --> Q{Success?}
    Q -- Yes --> R[Save to Output Directory]
    Q -- No --> S[Clean up Partial File & Raise Error]
    R --> T[End: Write Lockfile / Logs]
    S --> T
```

---

## 🛠️ Architecture and Components

The codebase is organized as an installable Python package under the `src/` directory:

| Module | Purpose |
| :--- | :--- |
| **[__init__.py](src/pydl/__init__.py)** | Package Initializer: Declares the package version. |
| **[__main__.py](src/pydl/__main__.py)** | Execution Entrypoint: Enables executing the package directory directly. |
| **[pydl.py](src/pydl/pydl.py)** | CLI script: Coordinates argument parsing, logging setup, and runtime execution. |
| **[client.py](src/pydl/client.py)** | HTTP Client: Manages persistent connections, retries, and the custom `RemoteFileWrapper` for HTTP Range requests. |
| **[resolver.py](src/pydl/resolver.py)** | Package Resolver: Resolves versions, filters by platform compatibility tags, and evaluates PEP 508 environment markers. |
| **[downloader.py](src/pydl/downloader.py)** | Package Downloader: Orchestrates concurrent package downloading, progress indicators, hash checks, and file writes. |
| **[cache.py](src/pydl/cache.py)** | Metadata Cache: SQLite persistent database in WAL-mode for caching package release information. |
| **[parser.py](src/pydl/parser.py)** | HTML parser to read PEP 503 HTML Simple Directory structures. |
| **[exceptions.py](src/pydl/exceptions.py)** | Exception class hierarchy mapping network, hash, package, and security errors. |
| **[state.py](src/pydl/state.py)** | Data structures containing runtime dependency mapping and download queues. |
| **[lockfile.py](src/pydl/lockfile.py)** | Lockfile plugin for creating reproducible, pinned dependency locks (`pydl-lock.json`). |
| **[enterprise.py](src/pydl/enterprise.py)** | Enterprise plugin adding support for proxy settings, custom CA certificates, telemetry reporting, and bearer token/netrc auth. |
