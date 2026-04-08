import csv
import re
import time
from dataclasses import dataclass
from typing import List, Optional
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup


BASE_URL = "https://www.lexaloffle.com/bbs/?cat=7&mode=carts&sub=2"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    )
}

OUT_CSV = "lexaloffle_pico8_games1.csv"
LIMIT = 100
SLEEP_SECONDS = 0.8


TITLE_RE = re.compile(r"^(.*?)(?:\s*•\s*|\s*\|\s*)")
TID_RE = re.compile(r"[?&]tid=(\d+)")
UID_RE = re.compile(r"[?&]uid=(\d+)")
CART_RE = re.compile(r"Cart\s+#([^\s|]+)")
LICENSE_RE = re.compile(r"License:\s*([A-Za-z0-9\-\+_:/(). ]+)")
DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


@dataclass
class GameRow:
    name: str = ""
    author: str = ""
    artwork: str = ""
    game_code: str = ""
    license: str = ""
    like_count: str = ""
    game_description: str = ""
    top_5_comment: str = ""


def fetch(url: str) -> BeautifulSoup:
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def normalize_url(base: str, href: str) -> str:
    return urljoin(base, href)


def extract_listing_items(listing_soup: BeautifulSoup, page_url: str) -> List[dict]:
    """
    Finds cart/thread links on the listing page.
    The page exposes titles as links and page navigation at the top.
    """
    items = []
    seen = set()

    for a in listing_soup.find_all("a", href=True):
        href = a["href"].strip()
        text = a.get_text(" ", strip=True)

        if not text:
            continue

        # Thread pages are usually ?tid=123456
        if "tid=" not in href:
            continue

        m = TID_RE.search(href)
        if not m:
            continue

        tid = m.group(1)
        if tid in seen:
            continue

        # Filter obvious non-title links
        if text.lower() in {"more cartridges", "[view all]", "search", "page 1", ">"}:
            continue
        if len(text) < 2:
            continue

        seen.add(tid)

        # try to grab a nearby thumbnail image
        artwork = ""
        parent = a.parent
        if parent is not None:
            img = parent.find("img")
            if img and img.get("src"):
                artwork = normalize_url(page_url, img["src"])

        items.append(
            {
                "tid": tid,
                "name": text,
                "thread_url": normalize_url(page_url, href),
                "artwork": artwork,
            }
        )

    return items


def pick_artwork(detail_soup: BeautifulSoup, fallback: str = "") -> str:
    """
    Uses the first non-UI image on the thread page.
    """
    for img in detail_soup.find_all("img"):
        src = img.get("src") or ""
        if not src:
            continue
        low = src.lower()
        if any(x in low for x in ["icon", "button", "sprite", "logo", "gfx/"]):
            continue
        if low.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")) or "thumb" in low or "cart" in low:
            return urljoin(BASE_URL, src)
    return fallback


def extract_author(detail_soup: BeautifulSoup) -> str:
    """
    On the thread page, author appears as a profile link near the title.
    """
    # Prefer the first UID link in the title/header region.
    candidates = []
    for a in detail_soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(" ", strip=True)
        if UID_RE.search(href) and text and len(text) > 1:
            candidates.append(text)
    # Exclude obvious navigation items
    for cand in candidates:
        if cand.lower() not in {"new user", "account help"}:
            return cand
    return ""


def extract_game_code(detail_soup: BeautifulSoup) -> str:
    text = detail_soup.get_text("\n", strip=True)
    m = CART_RE.search(text)
    if m:
        return m.group(1)
    return ""


def extract_license(detail_soup: BeautifulSoup) -> str:
    text = detail_soup.get_text("\n", strip=True)
    m = LICENSE_RE.search(text)
    if m:
        return m.group(1).strip()
    return ""


def extract_like_count(detail_soup: BeautifulSoup) -> str:
    """
    Likes on Lexaloffle pages are often shown as a standalone count near the post.
    We use the first small integer found near the main post area as a fallback.
    """
    text = detail_soup.get_text("\n", strip=True)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    # Look for a numeric line near the post content, but avoid dates.
    for i, line in enumerate(lines[:140]):
        if DATE_RE.fullmatch(line):
            continue
        if re.fullmatch(r"\d+", line):
            # The page usually shows the main post count before comments.
            return line
    return ""


def extract_description(detail_soup: BeautifulSoup) -> str:
    """
    The main post text is the first substantive body text after the cart block.
    We collect paragraphs and keep the longest non-navigation text block.
    """
    texts = []

    for p in detail_soup.find_all(["p", "div", "span"]):
        txt = p.get_text(" ", strip=True)
        if not txt:
            continue
        if txt in {"Log In", "Subscribe to this Thread", "Pin To Profile", "Mark as Spam", "Mark as Abuse"}:
            continue
        if "Cart #" in txt or "License:" in txt:
            continue
        if len(txt) >= 80:
            texts.append(txt)

    if texts:
        # Prefer the earliest long body paragraph.
        return texts[0]

    # Fallback: use the page text and strip boilerplate.
    raw = detail_soup.get_text("\n", strip=True)
    for bad in [
        "Log In",
        "Subscribe to this Thread",
        "Pin To Profile",
        "Mark as Spam",
        "Mark as Abuse",
    ]:
        raw = raw.replace(bad, "")
    return raw[:1000].strip()


def extract_top_comments(detail_soup: BeautifulSoup) -> List[str]:
    """
    Comments are visible below the main post. We capture the first 5 comment bodies
    by looking for repeated comment markers and their surrounding text.
    """
    comments = []
    seen = set()

    # Heuristic: each comment block usually contains "Mark as Spam" / "Mark as Abuse".
    markers = detail_soup.find_all(string=re.compile(r"Mark as Spam|Mark as Abuse"))
    for marker in markers:
        block = marker
        # Walk up a few parents to get the comment container.
        for _ in range(5):
            if block is None:
                break
            block = block.parent
        if block is None:
            continue

        txt = block.get_text("\n", strip=True)
        txt = re.sub(r"\s+", " ", txt).strip()

        # Remove obvious boilerplate and keep only likely human comment text.
        if not txt or "Mark as Spam" not in txt:
            continue

        # Drop duplicated boilerplate and very short fragments
        cleaned = txt
        for bad in [
            "Mark as Spam",
            "Mark as Abuse",
            "Subscribe to this Thread",
            "Pin To Profile",
            "Please log in to post a comment",
        ]:
            cleaned = cleaned.replace(bad, "")

        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if len(cleaned) < 20:
            continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        comments.append(cleaned)
        if len(comments) >= 5:
            break

    return comments


def extract_detail(thread_url: str, fallback_artwork: str = "") -> GameRow:
    soup = fetch(thread_url)

    # Title
    title = ""
    h1 = soup.find(["h1", "h2"])
    if h1:
        title = h1.get_text(" ", strip=True)
    if not title:
        # fallback: use the thread page title tag or first meaningful link text
        if soup.title and soup.title.get_text(strip=True):
            title = soup.title.get_text(strip=True).replace(" - Lexaloffle BBS", "").strip()

    author = extract_author(soup)
    artwork = pick_artwork(soup, fallback_artwork)
    game_code = extract_game_code(soup)
    license_name = extract_license(soup)
    likes = extract_like_count(soup)
    description = extract_description(soup)
    comments = extract_top_comments(soup)

    return GameRow(
        name=title,
        author=author,
        artwork=artwork,
        game_code=game_code,
        license=license_name,
        like_count=likes,
        game_description=description,
        top_5_comment=" || ".join(comments),
    )


def next_page_url(current_url: str, page_num: int) -> str:
    """
    Adds/updates page= in the listing URL.
    """
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

    parts = urlsplit(current_url)
    qs = dict(parse_qsl(parts.query, keep_blank_values=True))
    qs["page"] = str(page_num)
    new_query = urlencode(qs)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


def scrape(limit: int = LIMIT) -> List[GameRow]:
    results: List[GameRow] = []
    page = 1
    seen_tids = set()

    while len(results) < limit:
        page_url = next_page_url(BASE_URL, page)
        print(f"Scraping listing page {page}: {page_url}")

        listing = fetch(page_url)
        items = extract_listing_items(listing, page_url)

        if not items:
            print("No more items found on the listing page.")
            break

        for item in items:
            tid = item["tid"]
            if tid in seen_tids:
                continue
            seen_tids.add(tid)

            try:
                row = extract_detail(item["thread_url"], item["artwork"])
                if not row.name:
                    row.name = item["name"]
                if not row.artwork:
                    row.artwork = item["artwork"]
                results.append(row)
                print(f"  OK {len(results):03d} - {row.name}")
            except Exception as exc:
                print(f"  FAIL tid={tid}: {exc}")

            if len(results) >= limit:
                break

            time.sleep(SLEEP_SECONDS)

        page += 1

    return results


def save_csv(rows: List[GameRow], filename: str = OUT_CSV) -> None:
    fieldnames = [
        "Name of game",
        "Name of author",
        "Game artwork",
        "Game code",
        "License (if any)",
        "Like count",
        "Game description",
        "Top-5 comment",
    ]

    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    "Name of game": r.name,
                    "Name of author": r.author,
                    "Game artwork": r.artwork,
                    "Game code": r.game_code,
                    "License (if any)": r.license,
                    "Like count": r.like_count,
                    "Game description": r.game_description,
                    "Top-5 comment": r.top_5_comment,
                }
            )


def save_comments_only(rows: List[GameRow], filename: str = "game_comments.csv") -> None:
    """Saves a separate CSV with each comment on its own row, including game details."""
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        # Header includes game info alongside each comment
        writer.writerow(["Game Name", "Author", "Game Code", "License", "Like Count", "Comment Number", "Comment Text"])

        for r in rows:
            if r.top_5_comment:
                comments = r.top_5_comment.split(" || ")
                for i, comment in enumerate(comments, 1):
                    writer.writerow([r.name, r.author, r.game_code, r.license, r.like_count, i, comment])
            else:
                # Still write the game row even if no comments found
                writer.writerow([r.name, r.author, r.game_code, r.license, r.like_count, "", "No comments found"])


if __name__ == "__main__":
    rows = scrape(limit=100)
    # Save full game data to main CSV
    save_csv(rows)
    print(f"Saved {len(rows)} rows to {OUT_CSV}")
    # Save comments-focused CSV with one comment per row
    save_comments_only(rows)
    print(f"Saved comments to game_comments.csv")
