"""Resolve public cover links from approved publishers and repository READMEs."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PAGE_HOSTS = {
    "github.com": (),
    "designed-to-scale.vercel.app": ("designed-to-scale.vercel.app",),
    "alloyhtml.com": ("alloyhtml.com",),
    "agentsp.lease": ("agentsp.lease",),
    "app.tinyfloor.com": ("app.tinyfloor.com", "www.tinyfloor.com"),
    "www.whatupsf.com": ("www.whatupsf.com",),
    "route12.app": ("route12.app",),
    "microsoft.ai": ("microsoft.ai",),
    "news.microsoft.com": ("news.microsoft.com", "sourceemea.thesourcemediaassets.com"),
    "openai.com": ("images.ctfassets.net",),
    "blog.google": ("storage.googleapis.com", "lh3.googleusercontent.com"),
    "blogs.nvidia.com": ("blogs.nvidia.com",),
}
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
RASTER_PATH = re.compile(r"\.(?:jpe?g|png|webp)$", re.IGNORECASE)
REPO_PATH = re.compile(r"/([\w.-]+)/([\w.-]+)/?")
MAX_BYTES = 3 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def safe_url(address):
    if not isinstance(address, str) or len(address) > 1000 or any(c in address for c in "\\<>\r\n\t "):
        return None
    try:
        url = urlsplit(address)
        if (url.scheme == "https" and url.hostname and url.username is None and url.password is None
                and url.port in (None, 443) and not url.fragment):
            return url
    except ValueError:
        pass
    return None


def request(address, method="GET"):
    return build_opener(NoRedirect()).open(Request(address, method=method, headers={
        "User-Agent": "DiscoveryCardPreview/1.0",
    }), timeout=6)


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.covers = []
        self.readme_images = []
        self.inside_readme = False
        self.article_depth = 0

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "meta" and len(self.covers) < 8:
            label = attr.get("property") or attr.get("name")
            if label in {"og:image", "og:image:secure_url", "twitter:image"} and attr.get("content"):
                self.covers.append(attr["content"])
        if tag == "article":
            self.article_depth += 1
            if "markdown-body" in (attr.get("class") or "").split():
                self.inside_readme = True
        if tag == "img" and self.inside_readme and len(self.readme_images) < 24 and attr.get("src"):
            self.readme_images.append(attr.get("data-canonical-src") or attr["src"])

    def handle_endtag(self, tag):
        if tag == "article":
            self.article_depth = max(0, self.article_depth - 1)
            if not self.article_depth:
                self.inside_readme = False


def image_candidates(source, page):
    url = safe_url(source)
    if url is None or url.hostname not in PAGE_HOSTS:
        return
    if url.hostname != "github.com":
        for raw in page.covers:
            address = urljoin(source, raw)
            cover = safe_url(address)
            if cover and cover.hostname in PAGE_HOSTS[url.hostname]:
                if cover.hostname == "images.ctfassets.net" and not cover.path.startswith("/kftzwdyauwt9/"):
                    continue
                if cover.hostname == "storage.googleapis.com" and not cover.path.startswith("/gweb-uniblog-publish-prod/"):
                    continue
                yield address, "publisher"
        return
    repo = REPO_PATH.fullmatch(url.path)
    if not repo:
        return
    owner, name = repo.groups()
    prefix = f"/{owner}/{name}/"
    for raw in page.readme_images:
        address = urljoin(source, raw)
        cover = safe_url(address)
        if cover and cover.hostname == "github.com" and cover.path.lower().startswith((prefix + "raw/").lower()):
            tail = cover.path[len(prefix + "raw/"):]
            address = "https://raw.githubusercontent.com" + prefix + tail
            cover = safe_url(address)
        if (cover and cover.hostname == "raw.githubusercontent.com"
                and cover.path.lower().startswith(prefix.lower()) and RASTER_PATH.search(cover.path)):
            path = unquote(cover.path).lower()
            if not any(word in path for word in ("/icons/", "badge", "logo", "favicon")):
                yield address, "readme"
    for raw in page.covers:
        cover = safe_url(raw)
        if cover and cover.hostname == "repository-images.githubusercontent.com":
            yield raw, "publisher"


def verified_image(address):
    try:
        try:
            response = request(address, "HEAD")
        except HTTPError as redirect:
            with redirect:
                target = safe_url(redirect.headers.get("Location"))
                source = safe_url(address)
                prefix = "/source/emea/wp-content/uploads/"
                if (redirect.code not in (301, 302, 307, 308) or not source or not target
                        or source.hostname != "news.microsoft.com" or not source.path.startswith(prefix)
                        or target.hostname != "sourceemea.thesourcemediaassets.com"
                        or target.path != "/" + source.path[len(prefix):]):
                    return None
            address = target.geturl()
            response = request(address, "HEAD")
        with response:
            size = response.headers.get("Content-Length")
            if response.headers.get_content_type() in IMAGE_TYPES and (size is None or 1 <= int(size) <= MAX_BYTES):
                return address
    except (URLError, ValueError, OSError):
        pass
    return None


def article_page(source, url):
    try:
        return request(source)
    except HTTPError as redirect:
        with redirect:
            canonical = url._replace(path=url.path.rstrip("/") + "/").geturl()
            if redirect.code not in (301, 302, 307, 308) or canonical == source or redirect.headers.get("Location") != canonical:
                raise
        return request(canonical)


def resolve(card):
    source = card["url"]
    url = safe_url(source)
    if not url or url.hostname not in PAGE_HOSTS:
        return None
    if url.hostname == "github.com" and not REPO_PATH.fullmatch(url.path):
        return None
    try:
        with article_page(source, url) as response:
            if response.headers.get_content_type() != "text/html":
                return None
            page = Page()
            page.feed(response.read(MAX_BYTES).decode(response.headers.get_content_charset() or "utf-8", errors="replace"))
            page_url = response.geturl()
        for address, kind in dict.fromkeys(image_candidates(page_url, page)):
            verified = verified_image(address)
            if verified:
                return {"source": source, "image": verified, "kind": kind}
    except (URLError, LookupError, ValueError, OSError):
        return None
    return None


def main():
    cards = json.loads(Path("published.json").read_text(encoding="utf-8"))["cards"]
    target = Path("published-media.json")
    previous = json.loads(target.read_text(encoding="utf-8")).get("cards", {}) if target.exists() else {}
    results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for card, media in zip(cards, pool.map(resolve, cards)):
            old = previous.get(card["id"])
            if media:
                results[card["id"]] = media
            elif old and old["source"] == card["url"]:
                results[card["id"]] = old
    target.write_text(json.dumps({"version": 1, "cards": results}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Verified cover links for {len(results)} of {len(cards)} published cards")


if __name__ == "__main__":
    main()
