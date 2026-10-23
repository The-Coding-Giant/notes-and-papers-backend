from __future__ import annotations

from app.pipeline.adapters.base import SourceAdapter
from app.pipeline.adapters.generic_site import GenericSiteAdapter
from app.pipeline.adapters.pyqonline import PyqonlineAdapter
from app.pipeline.adapters.uniraj import UniRajAdapter
from app.pipeline.adapters.uoronline import UoronlineAdapter
from app.pipeline.adapters.uploads import UploadsAdapter

ADAPTERS: dict[str, type] = {
    "generic_site": GenericSiteAdapter,
    "uniraj": UniRajAdapter,
    "uploads": UploadsAdapter,
    "uoronline": UoronlineAdapter,
    "pyqonline": PyqonlineAdapter,
}


def get_adapter(name: str) -> SourceAdapter:
    try:
        return ADAPTERS[name]()
    except KeyError:
        raise ValueError(f"unknown adapter {name!r}; known: {', '.join(sorted(ADAPTERS))}") from None
