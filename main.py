import json
import re
import argparse
import time
import sys
from dataclasses import dataclass, asdict
from typing import Optional, List, Dict, Tuple, Any
from urllib.parse import urljoin, urlparse

try:
    import requests
    from bs4 import BeautifulSoup
except Exception as e:  # pragma: no cover
    raise SystemExit(
        "Falha ao importar dependências (requests/bs4).\n\n"
        "Isso geralmente acontece quando você roda com o Python global e as libs estão ausentes ou quebradas.\n"
        "Use o Python do venv do projeto ou reinstale as dependências:\n\n"
        "  - PowerShell (recomendado): .\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt\n"
        "  - Depois rode: .\\.venv\\Scripts\\python.exe main.py --url <URL> ...\n\n"
        f"Erro original: {type(e).__name__}: {e}"
    )

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0 Safari/537.36"
}
TIMEOUT = 25
SLEEP_BETWEEN_REQUESTS_SECONDS = 0.25


class ProgressBar:
    def __init__(self, *, enabled: bool = True, width: int = 28) -> None:
        self.enabled = enabled
        self.width = max(10, width)
        self.total = 0
        self.start_t = 0.0
        self.last_len = 0

    def start(self, total: int) -> None:
        self.total = max(0, int(total))
        self.start_t = time.monotonic()
        self._render(0, "")

    def update(self, current: int, message: str = "") -> None:
        self._render(current, message)

    def finish(self, message: str = "") -> None:
        if not self.enabled:
            return
        self._render(self.total, message)
        sys.stderr.write("\n")
        sys.stderr.flush()

    def _render(self, current: int, message: str) -> None:
        if not self.enabled:
            return

        cur = max(0, int(current))
        tot = self.total if self.total > 0 else 1
        frac = min(1.0, cur / tot)
        filled = int(round(frac * self.width))
        bar = "#" * filled + "-" * (self.width - filled)
        pct = int(frac * 100)

        elapsed = time.monotonic() - self.start_t if self.start_t else 0.0
        msg = normalize_space(message)
        line = f"[{bar}] {pct:3d}% {cur}/{self.total}  {elapsed:0.1f}s"
        if msg:
            line += f"  {msg}"

        # Clear previous longer line
        pad = max(0, self.last_len - len(line))
        sys.stderr.write("\r" + line + (" " * pad))
        sys.stderr.flush()
        self.last_len = len(line)


@dataclass
class Episode:
    title: str
    url: str
    cover: Optional[str] = None
    embed_url: Optional[str] = None


@dataclass
class ImportEpisode:
    number: Optional[int]
    title: str
    slug: str
    language: Optional[str]
    embed_url: str
    thumb_url: Optional[str] = None
    duration_seconds: Optional[int] = None
    is_free_preview: bool = False
    is_in_review: bool = False
    published_at: Optional[str] = None


@dataclass
class ImportSeason:
    number: int
    title: str
    image_url: Optional[str]
    episodes: List[ImportEpisode]


@dataclass
class ImportAnime:
    slug: str
    title: str
    description: Optional[str]
    year: Optional[int]
    rating: Optional[float]
    format: str
    cover_url: Optional[str]
    banner_url: Optional[str]
    is_published: bool
    genres: List[Any]
    seasons: List[ImportSeason]


@dataclass
class AnimeData:
    source_url: str
    title: str
    cover: Optional[str]
    episodes: List[Episode]


# ----------------------------
# HTTP / Parsing helpers
# ----------------------------

def fetch(url: str) -> str:
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.text


def soupify(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def abs_url(base: str, maybe: Optional[str]) -> Optional[str]:
    if not maybe:
        return None
    return urljoin(base, maybe)


def same_site(a: str, b: str) -> bool:
    return urlparse(a).netloc == urlparse(b).netloc


def netloc(u: str) -> str:
    return urlparse(u).netloc.lower()


def normalize_space(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def is_allowed(url: str, allowed_netlocs: Optional[List[str]]) -> bool:
    if not allowed_netlocs:
        return False
    n = netloc(url)
    return any(n == a or n.endswith("." + a) for a in allowed_netlocs)


def is_allowed_netloc(n: str, allowed_netlocs: Optional[List[str]]) -> bool:
    if not allowed_netlocs:
        return False
    n = (n or "").lower()
    return any(n == a or n.endswith("." + a) for a in allowed_netlocs)


# ----------------------------
# Robust title/cover extraction
# ----------------------------

def get_meta(soup: BeautifulSoup, prop: str, attr_name: str = "property") -> Optional[str]:
    tag = soup.find("meta", attrs={attr_name: prop})
    if tag and tag.get("content"):
        return normalize_space(tag["content"])
    return None


def extract_page_title_and_cover(page_url: str, soup: BeautifulSoup) -> Tuple[str, Optional[str]]:
    # Title: og:title -> twitter:title -> <h1> -> <title>
    title = (
        get_meta(soup, "og:title") or
        get_meta(soup, "twitter:title", attr_name="name")
    )
    if not title:
        h1 = soup.find("h1")
        if h1:
            title = normalize_space(h1.get_text(" ", strip=True))
    if not title:
        if soup.title and soup.title.string:
            title = normalize_space(soup.title.string)
    if not title:
        title = "UNKNOWN_TITLE"

    # Cover: og:image -> twitter:image -> first meaningful <img>
    cover = (
        get_meta(soup, "og:image") or
        get_meta(soup, "twitter:image", attr_name="name")
    )
    if cover:
        cover = abs_url(page_url, cover)

    if not cover:
        # pick a likely poster image: biggest-looking img by heuristics
        imgs = soup.find_all("img")
        best = None
        for img in imgs:
            src = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
            if not src:
                continue
            src_abs = abs_url(page_url, src)
            alt = normalize_space(img.get("alt", ""))
            cls = " ".join(img.get("class", []))
            score = 0
            if alt:
                score += 1
            if re.search(r"cover|poster|capa|thumb|image", cls, re.I):
                score += 2
            if src_abs and re.search(r"cover|poster|capa|thumb", src_abs, re.I):
                score += 2
            # prefer non-svg
            if src_abs and not src_abs.lower().endswith(".svg"):
                score += 1
            if best is None or score > best[0]:
                best = (score, src_abs)
        if best:
            cover = best[1]

    return title, cover


def extract_description(soup: BeautifulSoup) -> Optional[str]:
    return (
        get_meta(soup, "og:description") or
        get_meta(soup, "twitter:description", attr_name="name") or
        get_meta(soup, "description", attr_name="name")
    )


# ----------------------------
# Episode link discovery (heuristics)
# ----------------------------

EP_KEYWORDS = [
    "episodio", "episódio", "episode", "ep-", "ep_", "/ep", "capitulo", "capítulo"
]

def looks_like_episode_link(anime_url: str, href: str) -> bool:
    if not href:
        return False
    u = abs_url(anime_url, href)
    if not u:
        return False
    # keep within same site
    if not same_site(anime_url, u):
        return False

    path = urlparse(u).path.lower()

    # Avoid generic index pages like '/episodio/' which are not a specific episode.
    if path.rstrip("/") in ("/episodio", "/episodios"):
        return False
    # heuristic keywords
    if any(k in path for k in EP_KEYWORDS):
        return True
    # numeric patterns (e.g. /1/, -01, episodio-12)
    if re.search(r"(\bep\b|\bepisod|\bcap)[^\d]{0,6}\d{1,4}", path):
        return True
    if re.search(r"[-_/]\d{1,4}([-/_.]|$)", path):
        return True
    return False


def discover_episode_urls(anime_url: str, soup: BeautifulSoup) -> List[str]:
    urls = []
    for a in soup.find_all("a", href=True):
        href = a.get("href")
        if looks_like_episode_link(anime_url, href):
            urls.append(abs_url(anime_url, href))

    # de-dup while preserving order
    seen = set()
    out = []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def extract_link_text(a_tag) -> str:
    txt = normalize_space(a_tag.get_text(" ", strip=True))
    if txt:
        return txt
    # fallback to title/aria-label
    for k in ("title", "aria-label"):
        if a_tag.get(k):
            return normalize_space(a_tag.get(k))
    return ""


def title_from_url(u: str) -> str:
    path = urlparse(u).path.rstrip("/").split("/")[-1]
    return normalize_space(re.sub(r"[-_]+", " ", path)) or u


def slug_from_url(u: str) -> str:
    return urlparse(u).path.rstrip("/").split("/")[-1]


def normalize_language(label: str) -> Optional[str]:
    t = normalize_space(label).lower()
    if not t:
        return None
    if "dub" in t or "dubl" in t:
        return "dublado"
    if "leg" in t or "legend" in t:
        return "legendado"
    return None


def parse_episode_number_from_slug(slug: str) -> Optional[int]:
    m = re.search(r"\bepisod(?:io|io)?-(\d{1,4})\b", slug, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"\bep\D{0,8}(\d{1,4})\b", slug, re.I)
    if m:
        return int(m.group(1))
    return None


def infer_season_number_from_slug(slug: str) -> int:
    # Common on this site: "<anime>-2-episodio-1" to indicate season 2.
    m = re.search(r"-(\d{1,2})-episod(?:io|io)?-\d{1,4}\b", slug, re.I)
    if m:
        try:
            n = int(m.group(1))
            if 1 <= n <= 50:
                return n
        except ValueError:
            pass
    return 1


# ----------------------------
# Episode page parsing (title/thumb only)
# ----------------------------

def extract_episode_info(ep_url: str) -> Episode:
    html = fetch(ep_url)
    soup = soupify(html)

    title, cover = extract_page_title_and_cover(ep_url, soup)

    # Sometimes episode title is too verbose; try to narrow
    h1 = soup.find("h1")
    if h1:
        h1t = normalize_space(h1.get_text(" ", strip=True))
        if len(h1t) >= 3:
            title = h1t

    return Episode(title=title, url=ep_url, cover=cover, embed_url=None)


def extract_embed_url(
    page_url: str,
    soup: BeautifulSoup,
    *,
    allowed_embed_netlocs: Optional[List[str]] = None,
    allow_cross_site: bool = False,
) -> Optional[str]:
    """Extract an embed/player URL from static HTML.

    Notes:
    - This does not execute JavaScript.
    - Intended for sites where you have rights/permission to ingest embeds.
    """

    # Keep candidate URLs with a bonus score so we can prefer the selected/visible option.
    candidates: List[Tuple[str, int]] = []

    def add_candidate(raw: Optional[str], bonus: int = 0) -> None:
        raw = (raw or "").strip()
        if not raw:
            return
        if raw.startswith("javascript:"):
            return
        candidates.append((raw, bonus))

    def preferred_option_ids() -> List[str]:
        ids: List[str] = []

        # If the UI marks a selected option, prioritize that one.
        selected = soup.select_one('a.options.selected[href^="#option-"]')
        if selected and selected.get("href"):
            frag = selected.get("href").strip()
            if frag.startswith("#"):
                ids.append(frag[1:])

        # Otherwise (or additionally), prioritize any option that is visibly displayed.
        for tag in soup.find_all(id=re.compile(r"^option-\d+$", re.I)):
            style = (tag.get("style") or "").lower()
            if "display" in style and "block" in style:
                ids.append(tag.get("id"))

        # De-dup while preserving order.
        seen = set()
        out: List[str] = []
        for i in ids:
            if i and i not in seen:
                seen.add(i)
                out.append(i)
        return out

    # First, try to pull iframe/player URLs from the selected/visible option container.
    for opt_id in preferred_option_ids():
        box = soup.find(id=opt_id)
        if not box:
            continue
        for iframe in box.find_all("iframe"):
            add_candidate(iframe.get("src") or iframe.get("data-src"), bonus=8)
        for tag in box.find_all(attrs={"data-src": True}):
            add_candidate(tag.get("data-src"), bonus=6)
        for tag in box.find_all(attrs={"data-embed": True}):
            add_candidate(tag.get("data-embed"), bonus=6)
        for tag in box.find_all(attrs={"data-player": True}):
            add_candidate(tag.get("data-player"), bonus=6)

    # Common pattern on some sites: elements named option-xx, or <option value="...">
    for tag in soup.find_all(id=re.compile(r"^option-\d+$", re.I)):
        for attr in ("href", "data-src", "data-embed", "data-player", "value"):
            if tag.get(attr):
                add_candidate(tag.get(attr), bonus=2)
    for tag in soup.find_all(class_=re.compile(r"\boption-\d+\b", re.I)):
        for attr in ("href", "data-src", "data-embed", "data-player", "value"):
            if tag.get(attr):
                add_candidate(tag.get(attr), bonus=2)

    for opt in soup.find_all("option"):
        v = opt.get("value")
        if v:
            add_candidate(v)
        for attr in ("data-src", "data-embed", "data-player"):
            if opt.get(attr):
                add_candidate(opt.get(attr))

    # Common: <iframe src="...">
    for iframe in soup.find_all("iframe"):
        src = iframe.get("src") or iframe.get("data-src")
        if src:
            add_candidate(src)

    # Common: <video src> / <source src>
    for video in soup.find_all("video"):
        src = video.get("src")
        if src:
            add_candidate(src)
    for source in soup.find_all("source"):
        src = source.get("src")
        if src:
            add_candidate(src)

    # Some sites store player URLs in data attributes
    for tag in soup.find_all(attrs={"data-src": True}):
        add_candidate(tag.get("data-src"))
    for tag in soup.find_all(attrs={"data-embed": True}):
        add_candidate(tag.get("data-embed"))
    for tag in soup.find_all(attrs={"data-player": True}):
        add_candidate(tag.get("data-player"))

    # Normalize / absolute / filter junk
    normalized: List[Tuple[str, int]] = []
    for raw, bonus in candidates:
        normalized.append((abs_url(page_url, raw) or raw, bonus))

    # Safety: by default, only allow embeds from the same site as the episode page.
    # If you own/control a separate embed host, pass --allow-embed-domain.
    if not allow_cross_site:
        normalized = [(u, b) for (u, b) in normalized if same_site(page_url, u)]
    else:
        # If cross-site is allowed, still enforce an allowlist when provided.
        if allowed_embed_netlocs:
            filtered: List[Tuple[str, int]] = []
            for u, b in normalized:
                n = netloc(u)
                if same_site(page_url, u) or is_allowed_netloc(n, allowed_embed_netlocs):
                    filtered.append((u, b))
            normalized = filtered

    # Prefer https and known embed-ish paths
    def score(u: str, bonus: int) -> int:
        s = bonus
        if u.startswith("https://"):
            s += 2
        if re.search(r"embed|player|iframe", u, re.I):
            s += 2
        if re.search(r"blogger\.com/video\.g\?token=", u, re.I):
            s += 2
        if re.search(r"\.m3u8($|\?)|\.mpd($|\?)|\.mp4($|\?)", u, re.I):
            s += 1
        return s

    normalized = [(u, b) for (u, b) in normalized if u]
    if not normalized:
        return None

    normalized.sort(key=lambda ub: score(ub[0], ub[1]), reverse=True)
    return normalized[0][0]


def extract_embed_variants(
    page_url: str,
    soup: BeautifulSoup,
    *,
    allowed_embed_netlocs: Optional[List[str]] = None,
    allow_cross_site: bool = False,
) -> List[Tuple[str, Optional[str]]]:
    """Return one best embed URL per available language/option (e.g., dublado/legendado).

    If the page doesn't expose options, returns at most one (url, None).
    """

    def allow_url(u: str) -> bool:
        if not u:
            return False
        if not allow_cross_site:
            return same_site(page_url, u)
        if not allowed_embed_netlocs:
            return True
        return same_site(page_url, u) or is_allowed_netloc(netloc(u), allowed_embed_netlocs)

    def score(u: str) -> int:
        s = 0
        if u.startswith("https://"):
            s += 2
        if re.search(r"embed|player|iframe", u, re.I):
            s += 2
        if re.search(r"blogger\.com/video\.g\?token=", u, re.I):
            s += 2
        if re.search(r"\.m3u8($|\?)|\.mpd($|\?)|\.mp4($|\?)", u, re.I):
            s += 1
        return s

    def best_from_container(container: BeautifulSoup) -> Optional[str]:
        urls: List[str] = []
        for iframe in container.find_all("iframe"):
            raw = (iframe.get("src") or iframe.get("data-src") or "").strip()
            if raw and not raw.startswith("javascript:"):
                urls.append(abs_url(page_url, raw) or raw)
        for tag in container.find_all(attrs={"data-src": True}):
            raw = (tag.get("data-src") or "").strip()
            if raw:
                urls.append(abs_url(page_url, raw) or raw)

        urls = [u for u in urls if u and allow_url(u)]
        if not urls:
            return None
        urls.sort(key=score, reverse=True)
        return urls[0]

    variants: List[Tuple[str, Optional[str]]] = []

    # Option tabs pattern: <a class="options" href="#option-1">Dublado</a>
    option_links = soup.select('a.options[href^="#option-"]')
    seen_urls: set[str] = set()
    for a in option_links:
        href = (a.get("href") or "").strip()
        if not href.startswith("#"):
            continue
        opt_id = href[1:]
        container = soup.find(id=opt_id)
        if not container:
            continue
        lang = normalize_language(a.get_text(" ", strip=True))
        best = best_from_container(container)
        if best and best not in seen_urls:
            variants.append((best, lang))
            seen_urls.add(best)

    if variants:
        return variants

    # Fallback: single best from whole page.
    best = extract_embed_url(
        page_url,
        soup,
        allowed_embed_netlocs=allowed_embed_netlocs,
        allow_cross_site=allow_cross_site,
    )
    return [(best, None)] if best else []


def extract_episode_info_with_embed(
    ep_url: str,
    allowed_netlocs: Optional[List[str]],
    allowed_embed_netlocs: Optional[List[str]],
    extract_embed: bool,
) -> Episode:
    html = fetch(ep_url)
    soup = soupify(html)

    title, cover = extract_page_title_and_cover(ep_url, soup)
    h1 = soup.find("h1")
    if h1:
        h1t = normalize_space(h1.get_text(" ", strip=True))
        if len(h1t) >= 3:
            title = h1t

    embed_url = None
    if extract_embed:
        # Safety: only extract embeds when domain explicitly allowed
        if not is_allowed(ep_url, allowed_netlocs):
            raise ValueError(
                f"Embed extraction blocked for domain '{netloc(ep_url)}'. "
                f"Pass --allow-domain {netloc(ep_url)} to enable for domains you own/control."
            )
        embed_url = extract_embed_url(
            ep_url,
            soup,
            allowed_embed_netlocs=allowed_embed_netlocs,
            allow_cross_site=bool(allowed_embed_netlocs),
        )

    return Episode(title=title, url=ep_url, cover=cover, embed_url=embed_url)


def extract_episode_import_records(
    ep_url: str,
    allowed_netlocs: Optional[List[str]],
    allowed_embed_netlocs: Optional[List[str]],
    extract_embed: bool,
) -> List[ImportEpisode]:
    html = fetch(ep_url)
    soup = soupify(html)

    title, thumb_url = extract_page_title_and_cover(ep_url, soup)
    h1 = soup.find("h1")
    if h1:
        h1t = normalize_space(h1.get_text(" ", strip=True))
        if len(h1t) >= 3:
            title = h1t

    if not extract_embed:
        return []

    if not is_allowed(ep_url, allowed_netlocs):
        # Keep behavior safe: if not allowed, skip embeds rather than crash import build.
        return []

    variants = extract_embed_variants(
        ep_url,
        soup,
        allowed_embed_netlocs=allowed_embed_netlocs,
        allow_cross_site=bool(allowed_embed_netlocs),
    )

    slug = slug_from_url(ep_url)
    ep_number = parse_episode_number_from_slug(slug)
    out: List[ImportEpisode] = []
    for embed_url, lang in variants:
        if not embed_url:
            continue
        ep_slug = slug
        if lang:
            ep_slug = f"{slug}-{lang}"
        out.append(
            ImportEpisode(
                number=ep_number,
                title=title,
                slug=ep_slug,
                language=lang,
                embed_url=embed_url,
                thumb_url=thumb_url,
                duration_seconds=None,
                is_free_preview=False,
                is_in_review=False,
                published_at=None,
            )
        )

    # Rule: if no embed_url, don't include the episode.
    return [e for e in out if e.embed_url]


# ----------------------------
# Main build
# ----------------------------

def build_anime_json(
    anime_url: str,
    max_episodes: Optional[int] = None,
    *,
    allowed_netlocs: Optional[List[str]] = None,
    allowed_embed_netlocs: Optional[List[str]] = None,
    extract_embed: bool = False,
    progress: Optional[ProgressBar] = None,
) -> Dict:
    html = fetch(anime_url)
    soup = soupify(html)

    anime_title, anime_cover = extract_page_title_and_cover(anime_url, soup)
    ep_urls = discover_episode_urls(anime_url, soup)

    if max_episodes is not None:
        ep_urls = ep_urls[:max_episodes]

    episodes: List[Episode] = []
    if progress:
        progress.start(len(ep_urls))
    for u in ep_urls:
        try:
            if progress:
                progress.update(len(episodes), f"Episódio: {title_from_url(u)}")
            episodes.append(
                extract_episode_info_with_embed(
                    u,
                    allowed_netlocs=allowed_netlocs,
                    allowed_embed_netlocs=allowed_embed_netlocs,
                    extract_embed=extract_embed,
                )
            )
        except Exception:
            # keep going even if an episode fails
            episodes.append(Episode(title=title_from_url(u), url=u))

        if progress:
            progress.update(len(episodes), "")

        if SLEEP_BETWEEN_REQUESTS_SECONDS:
            time.sleep(SLEEP_BETWEEN_REQUESTS_SECONDS)

    if progress:
        progress.finish("Concluído")

    data = AnimeData(
        source_url=anime_url,
        title=anime_title,
        cover=anime_cover,
        episodes=episodes
    )
    return asdict(data)


def parse_genres(args: argparse.Namespace) -> List[Any]:
    genres: List[Any] = []
    for g in (getattr(args, "genre", None) or []):
        if g and g.strip():
            genres.append(g.strip())
    for raw in (getattr(args, "genre_json", None) or []):
        raw = (raw or "").strip()
        if not raw:
            continue

        def parse_ps_brace_map(s: str) -> Optional[Dict[str, str]]:
            # PowerShell sometimes passes something like: {name:Aventura,slug:aventura}
            # (quotes stripped). Support this simple "key:value" comma-separated form.
            if not (s.startswith("{") and s.endswith("}")):
                return None
            inner = s[1:-1].strip()
            if not inner or ":" not in inner:
                return None
            out: Dict[str, str] = {}
            for part in inner.split(","):
                if ":" not in part:
                    continue
                k, v = part.split(":", 1)
                k = normalize_space(k).strip('"\'')
                v = normalize_space(v).strip('"\'')
                if k:
                    out[k] = v
            return out or None

        try:
            genres.append(json.loads(raw))
        except json.JSONDecodeError:
            repaired = parse_ps_brace_map(raw)
            if repaired is not None:
                genres.append(repaired)
    return genres


def build_anime_import(
    anime_url: str,
    max_episodes: Optional[int] = None,
    *,
    allowed_netlocs: Optional[List[str]] = None,
    allowed_embed_netlocs: Optional[List[str]] = None,
    extract_embed: bool = False,
    default_format: str = "series",
    default_year: Optional[int] = None,
    default_rating: Optional[float] = None,
    default_description: Optional[str] = None,
    is_published: bool = True,
    genres: Optional[List[Any]] = None,
    progress: Optional[ProgressBar] = None,
) -> Dict:
    html = fetch(anime_url)
    soup = soupify(html)

    anime_title, anime_cover = extract_page_title_and_cover(anime_url, soup)
    anime_description = default_description or extract_description(soup)
    anime_slug = slug_from_url(anime_url)
    banner_url = anime_cover

    ep_urls = discover_episode_urls(anime_url, soup)
    if max_episodes is not None:
        ep_urls = ep_urls[:max_episodes]

    season_map: Dict[int, List[ImportEpisode]] = {}
    if progress:
        progress.start(len(ep_urls))
    for idx, u in enumerate(ep_urls, start=1):
        try:
            slug = slug_from_url(u)
            season_n = infer_season_number_from_slug(slug)
            if progress:
                progress.update(idx - 1, f"Episódio: {slug}")
            records = extract_episode_import_records(
                u,
                allowed_netlocs=allowed_netlocs,
                allowed_embed_netlocs=allowed_embed_netlocs,
                extract_embed=extract_embed,
            )
            if not records:
                continue
            season_map.setdefault(season_n, []).extend(records)
        except Exception:
            # For import payload, skip broken episodes instead of adding null embeds.
            pass

        if progress:
            progress.update(idx, "")

        if SLEEP_BETWEEN_REQUESTS_SECONDS:
            time.sleep(SLEEP_BETWEEN_REQUESTS_SECONDS)

    # If we got here and progress is enabled, force-finish.
    if progress:
        progress.finish("Concluído")

    seasons: List[ImportSeason] = []
    for season_n in sorted(season_map.keys()):
        eps = season_map[season_n]
        eps.sort(key=lambda e: ((e.number or 10**9), (e.language or ""), e.slug))
        seasons.append(
            ImportSeason(
                number=season_n,
                title=f"Temporada {season_n}",
                image_url=anime_cover,
                episodes=eps,
            )
        )

    data = ImportAnime(
        slug=anime_slug,
        title=anime_title,
        description=anime_description,
        year=default_year,
        rating=default_rating,
        format=default_format,
        cover_url=anime_cover,
        banner_url=banner_url,
        is_published=is_published,
        genres=genres or [],
        seasons=seasons,
    )
    return asdict(data)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Scrape anime metadata and emit JSON for batch API ingest")
    p.add_argument("--url", action="append", default=[], help="Anime page URL (repeatable)")
    p.add_argument("--urls-file", help="Text file with one anime URL per line")
    p.add_argument("--out", default="anime.json", help="Output JSON file")
    p.add_argument("--max-episodes", type=int, default=None, help="Limit episodes per anime")
    p.add_argument(
        "--schema",
        choices=["legacy", "import"],
        default="legacy",
        help="Output schema: 'legacy' (current) or 'import' (batch ingest)",
    )

    p.add_argument(
        "--progress",
        dest="progress",
        action="store_true",
        default=None,
        help="Show progress bar in terminal",
    )
    p.add_argument(
        "--no-progress",
        dest="progress",
        action="store_false",
        help="Disable progress bar",
    )
    p.add_argument(
        "--extract-embed",
        action="store_true",
        help="Also try to extract embed/player URL from episode pages (static HTML only)",
    )
    p.add_argument(
        "--allow-domain",
        action="append",
        default=[],
        help="Allowed domain for embed extraction (repeatable). Example: example.com",
    )
    p.add_argument(
        "--allow-embed-domain",
        action="append",
        default=[],
        help="Allowed embed host domain (repeatable). Use only for domains you own/control.",
    )

    # Import schema defaults/overrides
    p.add_argument("--format", default="series", help="Anime format for import schema (default: series)")
    p.add_argument("--year", type=int, default=None, help="Anime year (import schema)")
    p.add_argument("--rating", type=float, default=None, help="Anime rating (import schema)")
    p.add_argument("--description", default=None, help="Anime description override (import schema)")
    p.add_argument(
        "--published",
        dest="is_published",
        action="store_true",
        default=True,
        help="Mark anime as published (import schema)",
    )
    p.add_argument(
        "--draft",
        dest="is_published",
        action="store_false",
        help="Mark anime as draft/unpublished (import schema)",
    )
    p.add_argument(
        "--genre",
        action="append",
        default=[],
        help="Add a genre as string (repeatable). Example: --genre acao",
    )
    p.add_argument(
        "--genre-json",
        action="append",
        default=[],
        help="Add a genre as JSON object (repeatable). Example: --genre-json '{""name"":""Aventura"",""slug"":""aventura""}'",
    )
    return p.parse_args()


def load_urls_from_file(path: str) -> List[str]:
    urls: List[str] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            u = line.strip()
            if not u or u.startswith("#"):
                continue
            urls.append(u)
    return urls


if __name__ == "__main__":
    args = parse_args()
    urls: List[str] = []
    urls.extend(args.url or [])
    if args.urls_file:
        urls.extend(load_urls_from_file(args.urls_file))

    # If user didn't provide anything, fail fast with a helpful message.
    if not urls:
        raise SystemExit(
            "Nenhuma URL fornecida. Use --url <URL> (repetível) ou --urls-file <arquivo>."
        )

    allowed = [d.strip().lower() for d in (args.allow_domain or []) if d.strip()]
    allowed_embed = [d.strip().lower() for d in (args.allow_embed_domain or []) if d.strip()]
    payload: List[Dict] = []
    genres = parse_genres(args)

    progress_enabled = bool(args.progress) if args.progress is not None else bool(getattr(sys.stderr, "isatty", lambda: False)())
    for u in urls:
        bar = ProgressBar(enabled=progress_enabled)
        if args.schema == "import":
            payload.append(
                build_anime_import(
                    u,
                    max_episodes=args.max_episodes,
                    allowed_netlocs=allowed,
                    allowed_embed_netlocs=allowed_embed,
                    extract_embed=bool(args.extract_embed),
                    default_format=args.format,
                    default_year=args.year,
                    default_rating=args.rating,
                    default_description=args.description,
                    is_published=bool(args.is_published),
                    genres=genres,
                    progress=bar,
                )
            )
        else:
            payload.append(
                build_anime_json(
                    u,
                    max_episodes=args.max_episodes,
                    allowed_netlocs=allowed,
                    allowed_embed_netlocs=allowed_embed,
                    extract_embed=bool(args.extract_embed),
                    progress=bar,
                )
            )

    # Import schema expects list even for single URL.
    out_data: object = payload if args.schema == "import" else (payload[0] if len(payload) == 1 else payload)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out_data, f, ensure_ascii=False, indent=2)

    print(f"Gerado: {args.out}")
