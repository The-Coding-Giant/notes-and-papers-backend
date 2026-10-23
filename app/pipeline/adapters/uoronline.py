"""uoronline.com layout: /papers/<slug>.html <-> /papers/<slug>.pdf.

Rule 2.1 (docs/projectflow.md): we do not own this site and its robots.txt disallows bots. The adapter is
disabled by default, ships with respect_robots=true and rights_status=link_only. An admin may enable it only
after confirming written permission (stored in sources.permission_note).
"""

from __future__ import annotations

from app.pipeline.adapters.generic_site import GenericSiteAdapter


class UoronlineAdapter(GenericSiteAdapter):
    name = "uoronline"
    default_paper_regex = r"/papers/[^/]+\.html$"
