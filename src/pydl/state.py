from dataclasses import dataclass, field
from typing import Set, List, Dict, Tuple, Optional

@dataclass
class DownloadTask:
    url: str
    size: int
    expected_sha: Optional[str]

@dataclass
class ResolutionState:
    resolved_packages: Set[str] = field(default_factory=set)
    failed_packages: List[str] = field(default_factory=list)
    download_queue: Dict[str, DownloadTask] = field(default_factory=dict)
    enqueued_requirements: Set[str] = field(default_factory=set)
    
    # Caches
    resolution_cache: Dict[Tuple[str, str], str] = field(default_factory=dict)
    metadata_cache: Dict[Tuple[str, str], Optional[dict]] = field(default_factory=dict)

    # Track pending resolution keys to prevent TOCTOU races (#3)
    pending_resolutions: Set[Tuple[str, str]] = field(default_factory=set)
