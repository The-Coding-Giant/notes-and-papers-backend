"""pyqonline.com: same kind of site as uoronline.com. Same rules apply (docs/projectflow.md 2.1)."""

from __future__ import annotations

from app.pipeline.adapters.generic_site import GenericSiteAdapter


class PyqonlineAdapter(GenericSiteAdapter):
    name = "pyqonline"
    default_paper_regex = r"/papers/[^/]+\.html$"
