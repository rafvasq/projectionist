"""
sources/letterboxd.py
Letterboxd film & list URL source with pagination, FlareSolverr Cloudflare fallback,
and normalized metadata extraction.
"""

from __future__ import annotations

import logging
import re
import time
import urllib.parse
from typing import List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

from projectionist.sources.base import ListPermissionError, ResolvedSource, SourceItem, SourceList

logger = logging.getLogger(__name__)

LETTERBOXD_URL_RE = re.compile(
    r"(https?://(?:www\.)?(?:letterboxd\.com/(?:[^/]+/list/[^/\s]+|film/[^/\s]+)|boxd\.it/[^\s]+))"
)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

FLARESOLVERR_ENDPOINTS = [
    "http://host.docker.internal:8191/v1",
    "http://localhost:8191/v1",
]
ALLOWED_LETTERBOXD_HOSTS = {"letterboxd.com", "www.letterboxd.com"}


def _is_allowed_letterboxd_url(url: str) -> bool:
    """Return True only for HTTPS URLs targeting Letterboxd."""
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in ALLOWED_LETTERBOXD_HOSTS


def fetch_letterboxd_html(
    url: str,
    session: Optional[requests.Session] = None,
    timeout: float = 15.0,
    flaresolverr_timeout: float = 130.0,
    flaresolverr_endpoints: Optional[List[str]] = None,
) -> Tuple[Optional[str], str]:
    """
    Fetch HTML for a Letterboxd URL, with retry and FlareSolverr fallback if Cloudflare blocks.
    Returns (html_content, resolved_url).
    """
    s = session or requests.Session()

    for attempt in range(2):
        try:
            resp = s.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
            if resp.status_code == 200:
                return resp.text, str(resp.url)
            logger.debug(
                "Direct request attempt %d for %s returned status %d",
                attempt + 1,
                url,
                resp.status_code,
            )
        except Exception as exc:
            logger.debug("Direct request attempt %d error for %s: %s", attempt + 1, url, exc)
        time.sleep(1)

    endpoints = flaresolverr_endpoints if flaresolverr_endpoints is not None else FLARESOLVERR_ENDPOINTS
    for host in endpoints:
        try:
            r = requests.post(
                host,
                json={"cmd": "request.get", "url": url, "maxTimeout": 120000},
                timeout=flaresolverr_timeout,
            )
            if r.status_code == 200:
                solution = r.json().get("solution", {})
                html = solution.get("response", "")
                final_url = solution.get("url", url)
                if html:
                    logger.info("Successfully fetched %s via FlareSolverr at %s", url, host)
                    return html, str(final_url)
            else:
                logger.warning(
                    "FlareSolverr at %s returned %d for %s: %s",
                    host,
                    r.status_code,
                    url,
                    r.json().get("message", ""),
                )
        except Exception as exc:
            logger.warning("FlareSolverr attempt failed at %s for %s: %s", host, url, exc)

    logger.warning("Failed to fetch HTML for %s via direct and FlareSolverr channels", url)
    return None, url


def scrape_letterboxd_list(
    url: str,
    session: Optional[requests.Session] = None,
    flaresolverr_endpoints: Optional[List[str]] = None,
) -> Tuple[str, List[str]]:
    """
    Scrape a Letterboxd list URL (handling redirects, OpenGraph metadata, and pagination).
    Returns (list_title, list_of_movie_titles).
    """
    s = session or requests.Session()
    current_url: Optional[str] = url
    titles: List[str] = []
    list_title: Optional[str] = None
    seen_urls: set[str] = set()

    while current_url and current_url not in seen_urls:
        seen_urls.add(current_url)
        kwargs = {"session": s}
        if flaresolverr_endpoints is not None:
            kwargs["flaresolverr_endpoints"] = flaresolverr_endpoints  # type: ignore[assignment]
        html, resolved_url = fetch_letterboxd_html(current_url, **kwargs)  # type: ignore[arg-type]
        if not html:
            break

        soup = BeautifulSoup(html, "html.parser")

        if not list_title:
            og_title = soup.find("meta", property="og:title")
            if og_title and og_title.get("content"):
                raw = str(og_title["content"])
                raw = re.sub(r"\s*•\s*Letterboxd$", "", raw)
                raw = re.sub(r",\s*a list of films by .*$", "", raw, flags=re.IGNORECASE)
                raw = re.sub(r",\s*a list by .*$", "", raw, flags=re.IGNORECASE)
                list_title = raw.strip()
            elif soup.find("h1"):
                h1_el = soup.find("h1")
                if h1_el:
                    list_title = h1_el.get_text(strip=True)
            if not list_title:
                list_title = "Letterboxd List"

        page_titles: List[str] = []
        lazy_posters = soup.select('.react-component[data-component-class="LazyPoster"], [data-item-name]')
        if lazy_posters:
            for comp in lazy_posters:
                raw_name = comp.get("data-item-name") or comp.get("data-item-full-display-name") or ""
                raw_name = str(raw_name).strip()
                if raw_name and raw_name not in titles and raw_name not in page_titles:
                    page_titles.append(raw_name)
        else:
            for img in soup.select(".poster img, .film-poster img"):
                alt = img.get("alt")
                if alt:
                    clean_alt = str(alt).strip()
                    if clean_alt and clean_alt not in titles and clean_alt not in page_titles:
                        page_titles.append(clean_alt)

        titles.extend(page_titles)

        next_link = soup.select_one("a.next")
        if next_link and next_link.get("href"):
            candidate_url = urllib.parse.urljoin(resolved_url, str(next_link["href"]))
            if _is_allowed_letterboxd_url(candidate_url):
                current_url = candidate_url
            else:
                logger.warning("Ignoring off-domain pagination link: %s", candidate_url)
                break
        else:
            break

    return list_title or "Letterboxd List", titles


def extract_letterboxd_film_metadata(html: str) -> Tuple[Optional[int], Optional[str]]:
    """
    Extract TMDB ID and movie title from a single Letterboxd film HTML page.
    Returns (tmdb_id, title).
    """
    soup = BeautifulSoup(html, "html.parser")
    og_type = soup.find("meta", property="og:type")
    if og_type and og_type.get("content") == "video.movie":
        body = soup.find("body")
        raw_tmdb_id = body.get("data-tmdb-id") if body else None
        tmdb_id: Optional[int] = None
        if raw_tmdb_id:
            try:
                tmdb_id = int(str(raw_tmdb_id).strip())
            except (ValueError, TypeError):
                tmdb_id = None

        meta_title = soup.find("meta", property="og:title")
        title = meta_title.get("content") if meta_title else None
        if title:
            title = re.sub(r"\s*•\s*Letterboxd$", "", str(title)).strip()
        return tmdb_id, title or "Unknown Film"

    return None, None


class LetterboxdSource:
    """Built-in source resolving Letterboxd film, short (`boxd.it`), and list URLs."""

    name = "letterboxd"
    label = "Letterboxd"

    def __init__(self, flaresolverr_url: Optional[str] = None) -> None:
        clean = (flaresolverr_url or "").strip()
        self.flaresolverr_endpoints: Optional[List[str]] = [clean] if clean else None

    @classmethod
    def from_config(cls, cfg: dict) -> LetterboxdSource:
        lb_cfg = ((cfg or {}).get("sources") or {}).get("letterboxd") or {}
        if not isinstance(lb_cfg, dict):
            lb_cfg = {}
        return cls(flaresolverr_url=lb_cfg.get("flaresolverr_url"))

    def match(self, text: str) -> Optional[str]:
        m = LETTERBOXD_URL_RE.search(text or "")
        return m.group(1) if m else None

    def resolve(self, url: str, allow_lists: bool = True) -> Optional[ResolvedSource]:
        list_url = url if "/list/" in url else None
        if list_url is None:
            fetch_kwargs = (
                {"flaresolverr_endpoints": self.flaresolverr_endpoints}
                if self.flaresolverr_endpoints is not None
                else {}
            )
            html, resolved_url = fetch_letterboxd_html(url, **fetch_kwargs)  # type: ignore[arg-type]
            if html and "/list/" not in resolved_url:
                tmdb_id, title = extract_letterboxd_film_metadata(html)
                return SourceItem(title=title or "Unknown Film", tmdb_id=tmdb_id, media_type="movie")
            list_url = resolved_url if html else url

        if not allow_lists:
            raise ListPermissionError("List imports require admin privileges.")

        scrape_kwargs = (
            {"flaresolverr_endpoints": self.flaresolverr_endpoints}
            if self.flaresolverr_endpoints is not None
            else {}
        )
        list_title, titles = scrape_letterboxd_list(list_url, **scrape_kwargs)  # type: ignore[arg-type]
        if not titles:
            return None
        return SourceList(title=list_title, items=list(titles), allow_tv=False)
