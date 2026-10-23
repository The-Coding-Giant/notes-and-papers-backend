"""Scrapers for the two source sites (uoronline.com and pyqonline.com).

Both sites are owned by the project owner. Instead of crawling thousands of paper pages, the scrapers read the
*listing* pages (course pages, exam pages): each one already contains every paper link grouped under a section
heading. A site scrape is therefore a few hundred requests, and each record knows its course/exam and section.

Output format: see data/README.md (written by `python -m app.cli scrape`).
"""
