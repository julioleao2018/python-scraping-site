import json
import re
import argparse
import time
import sys
from pathlib import Path
import mimetypes
from datetime import datetime
from dataclasses import dataclass, asdict
from typing import Optional, List, Dict, Tuple, Any
from urllib.parse import urljoin, urlparse
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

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


def path_to_posix(p: Path) -> str:
    return p.as_posix()


def guess_ext_from_url_or_type(url: str, content_type: Optional[str]) -> str:
    path = urlparse(url).path
    m = re.search(r"\.(jpg|jpeg|png|webp|gif)(?:$|\?)", path, re.I)
    if m:
        ext = m.group(1).lower()
        return ".jpg" if ext == "jpeg" else f".{ext}"

    if content_type:
        ctype = content_type.split(";", 1)[0].strip().lower()
        ext = mimetypes.guess_extension(ctype) or ""
        if ext.lower() == ".jpe":
            return ".jpg"
        if ext:
            return ext

    return ".jpg"


def download_image(url: str, dest_base: Path) -> Path:
    """Download an image URL into dest_base (without extension), returns the final path."""

    # dest_base is a path like assets/slug/cover (no suffix yet)
    dest_base.parent.mkdir(parents=True, exist_ok=True)

    # If any existing file matches dest_base.*, keep it.
    for ext in (".jpg", ".png", ".webp", ".gif"):
        candidate = dest_base.with_suffix(ext)
        if candidate.exists() and candidate.stat().st_size > 0:
            return candidate

    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT, stream=True)
    r.raise_for_status()
    ext = guess_ext_from_url_or_type(url, r.headers.get("content-type"))
    dest = dest_base.with_suffix(ext)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with open(tmp, "wb") as f:
        for chunk in r.iter_content(chunk_size=1024 * 64):
            if not chunk:
                continue
            f.write(chunk)
    tmp.replace(dest)
    return dest


def localize_assets_in_payload(payload: List[Dict[str, Any]], assets_dir: str) -> None:
    """Download images and replace URLs by local asset paths in-place."""

    assets_root = Path(assets_dir)
    url_cache: Dict[str, str] = {}

    def localize_url(anime_slug: str, kind: str, url: Optional[str]) -> Optional[str]:
        if not url:
            return None
        if not isinstance(url, str):
            return url
        if url.startswith("assets/"):
            return url
        if url in url_cache:
            return url_cache[url]

        # save under assets/<anime_slug>/<kind>/*
        safe_kind = re.sub(r"[^a-zA-Z0-9_-]+", "_", kind).strip("_") or "file"
        dest_base = assets_root / anime_slug / safe_kind
        dest_path = download_image(url, dest_base)
        rel = path_to_posix(dest_path)
        url_cache[url] = rel
        return rel

    for anime in payload:
        anime_slug = anime.get("slug") or "anime"

        # Anime-level images
        if "cover_url" in anime:
            anime["cover_url"] = localize_url(anime_slug, "cover", anime.get("cover_url"))
        if "banner_url" in anime:
            anime["banner_url"] = localize_url(anime_slug, "banner", anime.get("banner_url"))

        # Legacy schema
        if "cover" in anime and "episodes" in anime:
            anime["cover"] = localize_url(anime_slug, "cover", anime.get("cover"))
            episodes = anime.get("episodes") or []
            for i, ep in enumerate(episodes, start=1):
                if not isinstance(ep, dict):
                    continue
                ep_cover = ep.get("cover")
                if ep_cover:
                    ep["cover"] = localize_url(anime_slug, f"episodes/ep_{i:03d}", ep_cover)

        # Import schema
        seasons = anime.get("seasons") or []
        for s in seasons:
            if not isinstance(s, dict):
                continue
            season_n = s.get("number")
            if "image_url" in s and s.get("image_url"):
                sn = int(season_n) if isinstance(season_n, int) else 0
                s["image_url"] = localize_url(anime_slug, f"season_{sn:02d}", s.get("image_url"))

            episodes = s.get("episodes") or []
            for ep in episodes:
                if not isinstance(ep, dict):
                    continue
                thumb = ep.get("thumb_url")
                if thumb:
                    sn = int(season_n) if isinstance(season_n, int) else 0
                    num = ep.get("number")
                    lang = ep.get("language")
                    if isinstance(num, int):
                        base = f"thumbs/s{sn:02d}e{num:04d}"
                    else:
                        base = f"thumbs/s{sn:02d}_{ep.get('slug') or 'ep'}"
                    if isinstance(lang, str) and lang:
                        base = f"{base}_{lang}"
                    ep["thumb_url"] = localize_url(anime_slug, base, thumb)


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


def canonicalize_url(u: str) -> str:
    """Normalize URLs for de-duplication (drop query/fragment; normalize trailing slash)."""
    p = urlparse(u)
    path = p.path or "/"
    if not path.endswith("/"):
        path = path + "/"
    return p._replace(query="", fragment="", path=path).geturl()


def normalize_list_page_url(u: str) -> str:
    """Normalize list/pagination URLs without dropping query params."""
    p = urlparse(u)
    path = p.path or "/"
    if not path.endswith("/"):
        path = path + "/"
    return p._replace(fragment="", path=path).geturl()


def same_site(a: str, b: str) -> bool:
    return urlparse(a).netloc == urlparse(b).netloc


def sanitize_embed_url(u: str) -> str:
    """Normalize embed URLs by dropping non-essential query params.

    Example: Blogger embeds sometimes include an `img=` param that points to a poster image.
    That param is not required for playback and makes embed URLs noisy.
    """

    u = (u or "").strip()
    if not u:
        return u

    try:
        p = urlsplit(u)
    except Exception:
        return u

    host = (p.netloc or "").lower()
    path = (p.path or "").lower()

    # Blogger: https://www.blogger.com/video.g?token=...&img=... -> drop img
    if host.endswith("blogger.com") and path.endswith("/video.g"):
        q = [(k, v) for (k, v) in parse_qsl(p.query, keep_blank_values=True) if k.lower() != "img"]
        new_query = urlencode(q, doseq=True)
        return urlunsplit((p.scheme, p.netloc, p.path, new_query, p.fragment))

    return u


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

    # Site-specific cleanup (avoid leaking site branding into JSON titles)
    title = sanitize_title(page_url, title)
    return title, cover


def sanitize_title(page_url: str, title: str) -> str:
    t = normalize_space(title)
    if not t:
        return t

    host = netloc(page_url)

    # TOPANIMES: drop trailing "- TopAnimes.net" / "- TOPANIMES.NET"
    if host.endswith("topanimes.net"):
        t = re.sub(r"\s*-\s*topanimes\.net\s*$", "", t, flags=re.I)

    return normalize_space(t)


def extract_description(soup: BeautifulSoup) -> Optional[str]:
    # Prefer on-page synopsis blocks when present (more complete than meta description)
    best: Optional[str] = None

    # TOPANIMES pattern: <div class="sbox"><h2>Sinopse...</h2><div class="wp-content">...</div>
    for h2 in soup.find_all("h2"):
        h2t = normalize_space(h2.get_text(" ", strip=True)).lower()
        if not h2t:
            continue
        if "sinopse" not in h2t:
            continue
        box = h2.find_parent("div") or h2.parent
        if not box:
            continue
        content = box.find("div", class_=re.compile(r"\bwp-content\b", re.I))
        if not content:
            continue
        txt = normalize_space(content.get_text(" ", strip=True))
        if txt and (best is None or len(txt) > len(best)):
            best = txt

    if best:
        return best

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
            u = abs_url(anime_url, href)
            if u:
                urls.append(canonicalize_url(u))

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


def parse_episode_date_to_published_at(text: str) -> Optional[str]:
    t = normalize_space(text)
    if not t:
        return None
    # Examples: "Sep. 20, 2020" / "Oct. 09, 2020" (sometimes without dot)
    for fmt in ("%b. %d, %Y", "%b %d, %Y"):
        try:
            dt = datetime.strptime(t, fmt)
            return dt.strftime("%Y-%m-%d 00:00:00")
        except ValueError:
            pass
    return None


def parse_isoish_datetime_to_published_at(text: str) -> Optional[str]:
    """Parse common datetime strings into 'YYYY-MM-DD HH:MM:SS'.

    Examples seen in the wild:
    - 2023-07-19 12:48:12
    - 2025-04-05T14:14:52-03:00
    - 2025-04-05T14:14:52
    """
    t = normalize_space(text)
    if not t:
        return None

    m = re.search(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", t)
    if not m:
        return None
    candidate = m.group(0).replace("T", " ")

    # Keep it simple/robust: return the normalized 19-char stamp.
    return candidate[:19]


def extract_published_at_from_episode_page(soup: BeautifulSoup) -> Optional[str]:
    """Extract published/upload date from episode page HTML (schema.org / JSON-LD)."""

    # Schema.org meta within VideoObject
    meta = soup.find("meta", attrs={"itemprop": re.compile(r"^uploadDate$", re.I)})
    if meta and meta.get("content"):
        out = parse_isoish_datetime_to_published_at(meta.get("content"))
        if out:
            return out

    # Some pages use og:updated_time
    og_updated = get_meta(soup, "og:updated_time")
    if og_updated:
        out = parse_isoish_datetime_to_published_at(og_updated)
        if out:
            return out

    # JSON-LD VideoObject
    for script in soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)}):
        raw = (script.string or script.get_text(" ", strip=True) or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue

        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("@type") or "").lower() not in ("videoobject", "episode", "video"):
                # still allow if it has uploadDate
                if "uploadDate" not in item:
                    continue
            upload = item.get("uploadDate")
            if isinstance(upload, str):
                out = parse_isoish_datetime_to_published_at(upload)
                if out:
                    return out

    return None


def discover_episode_entries(anime_url: str, soup: BeautifulSoup) -> List[Dict[str, Any]]:
    """Discover episode URLs + metadata from the anime page episode list."""

    def parse_episode_li(li, *, season_number: Optional[int]) -> Optional[Dict[str, Any]]:
        a = li.select_one(".episodiotitle a[href]") or li.find("a", href=True)
        if not a or not a.get("href"):
            return None

        url = abs_url(anime_url, a.get("href"))
        if not url:
            return None
        url = canonicalize_url(url)

        num: Optional[int] = None
        num_tag = li.find(class_=re.compile(r"\bnumerando\b", re.I))
        if num_tag:
            m = re.search(r"(\d{1,4})", normalize_space(num_tag.get_text(" ", strip=True)))
            if m:
                try:
                    num = int(m.group(1))
                except ValueError:
                    num = None

        # TOPANIMES-like markup: <div class="epnumber">1</div>
        if num is None:
            epn = li.find("div", class_=re.compile(r"\bepnumber\b", re.I))
            if epn:
                m = re.search(r"\b(\d{1,4})\b", normalize_space(epn.get_text(" ", strip=True)))
                if m:
                    try:
                        num = int(m.group(1))
                    except ValueError:
                        num = None

        # Sometimes the anchor text itself is just the episode number.
        if num is None and a:
            at = normalize_space(a.get_text(" ", strip=True))
            if at.isdigit():
                try:
                    num = int(at)
                except ValueError:
                    num = None

        published_at = None
        date_tag = li.find("span", class_=re.compile(r"\bdate\b", re.I))
        if date_tag:
            published_at = parse_episode_date_to_published_at(date_tag.get_text(" ", strip=True))

        thumb_url = None
        img = li.select_one(".imagen img") or li.find("img")
        if img:
            thumb = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
            if thumb:
                thumb_url = abs_url(anime_url, thumb)

        return {
            "url": url,
            "number": num,
            "thumb_url": thumb_url,
            "published_at": published_at,
            "season": season_number,
        }

    # Preferred structure on this site: <div id="seasons"><div class="se-c"> ... <ul class="episodios">...
    entries: List[Dict[str, Any]] = []
    seasons_root = soup.find(id="seasons")
    if seasons_root:
        for se_c in seasons_root.select(".se-c"):
            season_number: Optional[int] = None
            se_t = se_c.select_one(".se-q .se-t")
            if se_t:
                m = re.search(r"(\d{1,2})", normalize_space(se_t.get_text(" ", strip=True)))
                if m:
                    try:
                        season_number = int(m.group(1))
                    except ValueError:
                        season_number = None

            if season_number is None:
                title = se_c.select_one(".se-q .title")
                if title:
                    m = re.search(r"\b(?:temporada|season)\s*(\d{1,2})\b", normalize_space(title.get_text(" ", strip=True)), re.I)
                    if m:
                        try:
                            season_number = int(m.group(1))
                        except ValueError:
                            season_number = None

            for ul in se_c.select(".se-a ul.episodios"):
                for li in ul.find_all("li", recursive=False):
                    item = parse_episode_li(li, season_number=season_number)
                    if item:
                        entries.append(item)

        if entries:
            # De-dup by canonical URL preserving order
            seen: set[str] = set()
            out: List[Dict[str, Any]] = []
            for e in entries:
                u = e.get("url")
                if not u or u in seen:
                    continue
                seen.add(u)
                out.append(e)
            return out

    # Fallback: first <ul class="episodios"> (older HTML)
    ul = soup.find("ul", class_=re.compile(r"\bepisodios\b", re.I))
    if not ul:
        return []

    current_season: Optional[int] = None
    for li in ul.find_all("li", recursive=False):
        li_text = normalize_space(li.get_text(" ", strip=True))
        if li_text and re.search(r"\b(temporada|season)\b", li_text, re.I):
            if not li.find("a", href=True):
                m = re.search(r"\b(?:temporada|season)\s*(\d{1,2})\b", li_text, re.I)
                if m:
                    try:
                        current_season = int(m.group(1))
                    except ValueError:
                        current_season = current_season
                continue

        item = parse_episode_li(li, season_number=current_season)
        if item:
            entries.append(item)

    # De-dup by canonical URL preserving order
    seen: set[str] = set()
    out: List[Dict[str, Any]] = []
    for e in entries:
        u = e.get("url")
        if not u or u in seen:
            continue
        seen.add(u)
        out.append(e)
    return out


def looks_like_season_link(anime_url: str, href: str, text: str) -> bool:
    if not href:
        return False
    u = abs_url(anime_url, href)
    if not u:
        return False
    if not same_site(anime_url, u):
        return False
    if looks_like_episode_link(anime_url, href):
        return False

    t = normalize_space(text).lower()
    path = urlparse(u).path.lower()

    if re.search(r"\btemporada\b|\bseason\b", t):
        return True
    if re.search(r"temporada|season", path, re.I):
        return True
    return False


def discover_season_page_urls(anime_url: str, soup: BeautifulSoup) -> List[str]:
    """Try to discover alternate season/list pages from the anime page.

    Many sites expose seasons as separate URLs, dropdown options, or tabs.
    """

    urls: List[str] = []
    urls.append(normalize_list_page_url(anime_url))

    for a in soup.find_all("a", href=True):
        href = a.get("href")
        txt = extract_link_text(a)
        if looks_like_season_link(anime_url, href, txt):
            u = abs_url(anime_url, href)
            if u:
                urls.append(normalize_list_page_url(u))

    # Some sites render season choices as <option value="...">Temporada 2</option>
    for opt in soup.find_all("option"):
        val = (opt.get("value") or "").strip()
        label = normalize_space(opt.get_text(" ", strip=True))
        if not val and not label:
            continue
        if re.search(r"\btemporada\b|\bseason\b", label, re.I):
            u = abs_url(anime_url, val) if val else None
            if u and same_site(anime_url, u):
                urls.append(normalize_list_page_url(u))

    # de-dup preserving order
    seen: set[str] = set()
    out: List[str] = []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def discover_pagination_urls(list_page_url: str, soup: BeautifulSoup) -> List[str]:
    """Find pagination/list pages (not episode pages) for the current list page."""

    candidates: List[str] = []

    def consider(href: Optional[str]) -> None:
        if not href:
            return
        u = abs_url(list_page_url, href)
        if not u:
            return
        if not same_site(list_page_url, u):
            return
        # Exclude episode links; pagination should be list pages.
        if looks_like_episode_link(list_page_url, href):
            return

        raw = href.lower()
        # Heuristics: typical pagination markers.
        if not re.search(r"(/page/\d+/?$|\bpage=\d+\b|\bpaged=\d+\b|\bpagina=\d+\b)", raw, re.I):
            return
        candidates.append(normalize_list_page_url(u))

    # <link rel="next" href="...">
    for link in soup.find_all("link", attrs={"rel": True, "href": True}):
        rel = link.get("rel")
        rel_txt = " ".join(rel).lower() if isinstance(rel, list) else str(rel).lower()
        if "next" in rel_txt:
            consider(link.get("href"))

    # <a rel="next" href>
    for a in soup.find_all("a", href=True):
        rel = a.get("rel")
        rel_txt = " ".join(rel).lower() if isinstance(rel, list) else str(rel).lower()
        if "next" in rel_txt:
            consider(a.get("href"))

    # Common pagination containers
    for a in soup.select(".pagination a[href], ul.pagination a[href], nav.pagination a[href], a.page-numbers[href]"):
        consider(a.get("href"))

    # De-dup preserving order
    seen: set[str] = set()
    out: List[str] = []
    for u in candidates:
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def discover_all_episode_entries(
    anime_url: str,
    *,
    max_list_pages: int = 50,
    max_season_pages: int = 30,
) -> List[Dict[str, Any]]:
    html = fetch(anime_url)
    soup = soupify(html)
    return discover_all_episode_entries_from_soup(
        anime_url,
        soup,
        max_list_pages=max_list_pages,
        max_season_pages=max_season_pages,
    )


def discover_all_episode_entries_from_soup(
    anime_url: str,
    soup: BeautifulSoup,
    *,
    max_list_pages: int = 50,
    max_season_pages: int = 30,
) -> List[Dict[str, Any]]:
    """Discover episode entries across seasons and pagination.

    Strategy:
    - Start from the given anime URL soup.
    - Discover additional season/list pages when available.
    - BFS through pagination within each list page.
    - Aggregate unique episodes by canonical episode URL.
    """

    season_queue: List[str] = discover_season_page_urls(anime_url, soup)
    visited_season_pages: set[str] = set()

    seen_episode_urls: set[str] = set()
    out_entries: List[Dict[str, Any]] = []

    while season_queue and len(visited_season_pages) < max_season_pages:
        season_url = normalize_list_page_url(season_queue.pop(0))
        if season_url in visited_season_pages:
            continue
        visited_season_pages.add(season_url)

        queue: List[str] = [season_url]
        visited_pages: set[str] = set()

        while queue and len(visited_pages) < max_list_pages:
            page_url = normalize_list_page_url(queue.pop(0))
            if page_url in visited_pages:
                continue
            visited_pages.add(page_url)

            try:
                page_html = fetch(page_url)
            except Exception:
                continue
            page_soup = soupify(page_html)

            # As we crawl, we may discover more season/list pages.
            for s_url in discover_season_page_urls(page_url, page_soup):
                s_url = normalize_list_page_url(s_url)
                if s_url not in visited_season_pages and s_url not in season_queue:
                    season_queue.append(s_url)

            entries = discover_episode_entries(page_url, page_soup)
            if not entries:
                # Fallback: discover episode URLs heuristically from this page.
                ep_urls = discover_episode_urls(page_url, page_soup)
                entries = [{"url": u, "number": None, "thumb_url": None, "published_at": None} for u in ep_urls]

            for e in entries:
                u = e.get("url")
                if not u:
                    continue
                u = canonicalize_url(u)
                if u in seen_episode_urls:
                    continue
                seen_episode_urls.add(u)
                e = dict(e)
                e["url"] = u
                out_entries.append(e)

            # Discover more pagination pages.
            for next_u in discover_pagination_urls(page_url, page_soup):
                if next_u not in visited_pages and next_u not in queue:
                    queue.append(next_u)

            if SLEEP_BETWEEN_REQUESTS_SECONDS:
                time.sleep(SLEEP_BETWEEN_REQUESTS_SECONDS)

    return out_entries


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

    def is_noise_candidate(raw_url: str) -> bool:
        u = (raw_url or "").strip().lower()
        if not u:
            return True
        if u == "about:blank":
            return True
        if u.startswith("javascript:"):
            return True
        # Avoid picking static assets as "embed" URLs on JS-driven sites.
        # IMPORTANT: check the URL *path* extension only (not query params),
        # since some real embed URLs include image URLs in query strings.
        try:
            p = urlparse(u)
            path = (p.path or "").lower()
        except Exception:
            path = ""

        if re.search(r"\.(?:js|css)$", path):
            return True

        # Avoid picking images as embeds (logos, posters, thumbnails).
        # (Video files like .mp4/.m3u8 are handled separately.)
        if re.search(r"\.(?:png|jpe?g|webp|gif|svg)$", path):
            return True
        return False

    def add_candidate(raw: Optional[str], bonus: int = 0) -> None:
        raw = (raw or "").strip()
        if not raw:
            return
        if is_noise_candidate(raw):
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
            add_candidate(iframe.get("data-litespeed-src"), bonus=10)
            add_candidate(iframe.get("data-lazy-src"), bonus=9)
            add_candidate(iframe.get("data-src"), bonus=9)
            add_candidate(iframe.get("src"), bonus=8)
        for tag in box.find_all(attrs={"data-src": True}):
            add_candidate(tag.get("data-src"), bonus=6)
        for tag in box.find_all(attrs={"data-litespeed-src": True}):
            add_candidate(tag.get("data-litespeed-src"), bonus=6)
        for tag in box.find_all(attrs={"data-lazy-src": True}):
            add_candidate(tag.get("data-lazy-src"), bonus=6)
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
        for attr in ("data-litespeed-src", "data-lazy-src", "data-src", "src"):
            v = iframe.get(attr)
            if v:
                add_candidate(v)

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
    for tag in soup.find_all(attrs={"data-litespeed-src": True}):
        add_candidate(tag.get("data-litespeed-src"))
    for tag in soup.find_all(attrs={"data-lazy-src": True}):
        add_candidate(tag.get("data-lazy-src"))
    for tag in soup.find_all(attrs={"data-embed": True}):
        add_candidate(tag.get("data-embed"))
    for tag in soup.find_all(attrs={"data-player": True}):
        add_candidate(tag.get("data-player"))

    # Normalize / absolute / filter junk
    normalized: List[Tuple[str, int]] = []
    for raw, bonus in candidates:
        normalized.append((sanitize_embed_url(abs_url(page_url, raw) or raw), bonus))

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
            for attr in ("data-litespeed-src", "data-lazy-src", "data-src", "src"):
                raw = (iframe.get(attr) or "").strip()
                if raw and not raw.startswith("javascript:") and raw.lower() != "about:blank":
                    urls.append(sanitize_embed_url(abs_url(page_url, raw) or raw))
        for tag in container.find_all(attrs={"data-src": True}):
            raw = (tag.get("data-src") or "").strip()
            if raw:
                urls.append(sanitize_embed_url(abs_url(page_url, raw) or raw))
        for tag in container.find_all(attrs={"data-litespeed-src": True}):
            raw = (tag.get("data-litespeed-src") or "").strip()
            if raw:
                urls.append(sanitize_embed_url(abs_url(page_url, raw) or raw))
        for tag in container.find_all(attrs={"data-lazy-src": True}):
            raw = (tag.get("data-lazy-src") or "").strip()
            if raw:
                urls.append(sanitize_embed_url(abs_url(page_url, raw) or raw))

        urls = [sanitize_embed_url(u) for u in urls if u and allow_url(u)]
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
            # When embed extraction is enabled for a domain you explicitly allow,
            # accept third-party embed hosts by default (e.g. blogger.com), while
            # still supporting --allow-embed-domain as an optional allowlist.
            allow_cross_site=True,
        )

    return Episode(title=title, url=ep_url, cover=cover, embed_url=embed_url)


def extract_episode_import_records(
    ep_url: str,
    allowed_netlocs: Optional[List[str]],
    allowed_embed_netlocs: Optional[List[str]],
    extract_embed: bool,
    *,
    number_hint: Optional[int] = None,
    thumb_hint: Optional[str] = None,
    published_at_hint: Optional[str] = None,
    include_without_embed: bool = False,
) -> List[ImportEpisode]:
    html = fetch(ep_url)
    soup = soupify(html)

    title, thumb_url = extract_page_title_and_cover(ep_url, soup)
    if thumb_hint:
        thumb_url = thumb_hint
    h1 = soup.find("h1")
    if h1:
        h1t = normalize_space(h1.get_text(" ", strip=True))
        if len(h1t) >= 3:
            title = h1t

    published_at = published_at_hint or extract_published_at_from_episode_page(soup)

    if not extract_embed:
        if not include_without_embed:
            return []
        slug = slug_from_url(ep_url)
        ep_number = number_hint if number_hint is not None else parse_episode_number_from_slug(slug)
        return [
            ImportEpisode(
                number=ep_number,
                title=title,
                slug=slug,
                language=None,
                embed_url=ep_url,
                thumb_url=thumb_url,
                duration_seconds=None,
                is_free_preview=False,
                is_in_review=False,
                published_at=published_at,
            )
        ]

    if not is_allowed(ep_url, allowed_netlocs):
        # Keep behavior safe: if not allowed, skip embeds rather than crash import build.
        return []

    variants = extract_embed_variants(
        ep_url,
        soup,
        allowed_embed_netlocs=allowed_embed_netlocs,
        # Same rationale as extract_episode_info_with_embed: once the episode
        # domain is allowlisted, allow third-party embed hosts by default.
        allow_cross_site=True,
    )

    slug = slug_from_url(ep_url)
    ep_number = number_hint if number_hint is not None else parse_episode_number_from_slug(slug)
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
                published_at=published_at,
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
    entries = discover_all_episode_entries_from_soup(anime_url, soup)
    ep_urls = [e.get("url") for e in entries if e.get("url")]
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
    include_without_embed: bool = False,
    force_season_number: Optional[int] = None,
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

    entries = discover_all_episode_entries_from_soup(anime_url, soup)
    if max_episodes is not None:
        entries = entries[:max_episodes]

    season_map: Dict[int, List[ImportEpisode]] = {}
    if progress:
        progress.start(len(entries))
    for idx, entry in enumerate(entries, start=1):
        u = entry.get("url")
        if not u:
            continue
        try:
            slug = slug_from_url(u)
            season_hint = entry.get("season")
            if isinstance(season_hint, int) and season_hint > 0:
                season_n = season_hint
            else:
                season_n = force_season_number if force_season_number is not None else infer_season_number_from_slug(slug)
            if progress:
                progress.update(idx - 1, f"Episódio: {slug}")
            records = extract_episode_import_records(
                u,
                allowed_netlocs=allowed_netlocs,
                allowed_embed_netlocs=allowed_embed_netlocs,
                extract_embed=extract_embed,
                number_hint=entry.get("number"),
                thumb_hint=entry.get("thumb_url"),
                published_at_hint=entry.get("published_at"),
                include_without_embed=include_without_embed,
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
        "--download-assets",
        action="store_true",
        help="Download cover/banner/thumb images and replace URLs with local paths (e.g. assets/<slug>/...)",
    )
    p.add_argument(
        "--assets-dir",
        default="assets",
        help="Base directory for downloaded assets when using --download-assets (default: assets)",
    )

    p.add_argument(
        "--merge-seasons",
        action="store_true",
        help="(import) Treat each provided --url as one season and merge into a single anime (season numbers follow URL order)",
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
        "--include-without-embed",
        action="store_true",
        help="(import) Include episodes even when embed extraction is disabled or unavailable (embed_url will be the episode page URL).",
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
    if args.schema == "import" and bool(getattr(args, "merge_seasons", False)) and len(urls) >= 2:
        base: Optional[Dict[str, Any]] = None
        merged_seasons: Dict[int, Dict[str, Any]] = {}

        for idx, u in enumerate(urls, start=1):
            bar = ProgressBar(enabled=progress_enabled)
            season_number = idx
            anime_payload = build_anime_import(
                u,
                max_episodes=args.max_episodes,
                allowed_netlocs=allowed,
                allowed_embed_netlocs=allowed_embed,
                extract_embed=bool(args.extract_embed),
                force_season_number=season_number,
                default_format=args.format,
                default_year=args.year,
                default_rating=args.rating,
                default_description=args.description,
                is_published=bool(args.is_published),
                genres=genres,
                progress=bar,
            )

            if base is None:
                base = anime_payload

            for s in (anime_payload.get("seasons") or []):
                n = int(s.get("number") or season_number)
                existing = merged_seasons.get(n)
                if not existing:
                    merged_seasons[n] = s
                    continue
                # Merge episodes and de-dup by (slug, embed_url)
                eps = list(existing.get("episodes") or []) + list(s.get("episodes") or [])
                seen: set[tuple[str, str]] = set()
                out_eps: List[Dict[str, Any]] = []
                for e in eps:
                    key = ((e.get("slug") or ""), (e.get("embed_url") or ""))
                    if key in seen:
                        continue
                    seen.add(key)
                    out_eps.append(e)
                out_eps.sort(key=lambda e: ((e.get("number") or 10**9), (e.get("language") or ""), (e.get("slug") or "")))
                existing["episodes"] = out_eps

        if base is None:
            raise SystemExit("Falha ao construir payload de import.")

        base["seasons"] = [merged_seasons[n] for n in sorted(merged_seasons.keys())]
        payload = [base]
    else:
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
                        include_without_embed=bool(getattr(args, "include_without_embed", False)),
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

    if bool(getattr(args, "download_assets", False)):
        localize_assets_in_payload(payload, getattr(args, "assets_dir", "assets"))

    # Import schema expects list even for single URL.
    out_data: object = payload if args.schema == "import" else (payload[0] if len(payload) == 1 else payload)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out_data, f, ensure_ascii=False, indent=2)

    print(f"Gerado: {args.out}")
