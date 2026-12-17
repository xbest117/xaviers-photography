#!/usr/bin/env python3
"""
Builds a real web page for every gallery and album in your Google Sheet, plus sitemap.xml.

GitHub runs this automatically a few times a day (see .github/workflows/build-pages.yml),
so you never need to run it yourself. Each page gets its own title, description, preview
photo (for Google and Facebook) and a little readable text, then the normal site takes over.

It only reads things that are already public: your Sheet and your shared Drive folders.
"""
import csv, datetime, html, io, json, os, re, sys, unicodedata, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARK = '<meta name="generator" content="xp-pages">'
FIXTURES = os.environ.get("XP_FIXTURES")          # for testing only: a JSON file instead of Google
SEASON = re.compile(r"^(spring|summer|fall|winter)", re.I)
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def write_if_changed(path, text):
    full = os.path.join(ROOT, path)
    if os.path.exists(full) and open(full, encoding="utf-8").read() == text:
        return False
    os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(text)
    return True


SITE = "https://" + (read("CNAME").strip() if os.path.exists(os.path.join(ROOT, "CNAME")) else "xaviers-photography.com")
fx = json.load(open(FIXTURES)) if FIXTURES else None


def http(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": "xp-pages/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")


# ---------- The Sheet (same rules the site uses) ----------
key = lambda s: re.sub(r"[^a-z0-9]", "", str(s or "").lower())
yes = lambda v: bool(re.match(r"^(y|yes|true|x|1|✓)$", str(v or "").strip(), re.I))
no = lambda v: bool(re.match(r"^(n|no|false|hide|hidden|0)$", str(v or "").strip(), re.I))


def sheet(name):
    if fx is not None:
        return fx.get(name.lower(), [])
    sid = re.search(r'SHEET_ID:\s*"([^"]+)"', read("config.js"))
    if not sid:
        sys.exit("No SHEET_ID in config.js, so there is nothing to build.")
    url = f"https://docs.google.com/spreadsheets/d/{sid.group(1)}/gviz/tq?tqx=out:csv&headers=1&sheet={urllib.parse.quote(name)}"
    try:
        rows = list(csv.reader(io.StringIO(http(url))))
    except Exception as e:
        if name == "Albums":
            return []
        raise SystemExit(f"Couldn't read the {name} tab of the Sheet: {e}")
    if not rows:
        return []
    head = [key(h) for h in rows[0]]
    return [{head[i]: (row[i] if i < len(row) else "") for i in range(len(head))} for row in rows[1:]]


def drive_ids(text):
    out = []
    for s in re.split(r"[\s,]+", str(text or "")):
        m = re.search(r"(?:folders/|[?&]id=|/d/)([-\w]{20,})", s)
        if m:
            out.append(m.group(1))
        elif re.fullmatch(r"[-\w]{25,}", s):
            out.append(s)
    return out


def slugify(s):
    """Exactly like the site's slugify(), so page addresses match."""
    s = unicodedata.normalize("NFKD", str(s).lower())
    s = re.sub(r"[^A-Za-z0-9_\s-]", "", s).strip()
    s = re.sub(r"[\s_]+", "-", s)
    return re.sub(r"-+", "-", s)[:80]


def parse_date(t):
    t = str(t or "").strip()
    m = re.match(r"^([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})$", t)
    if m and m.group(1).lower() in MONTHS:
        return datetime.date(int(m.group(3)), MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", t)
    if m:
        return datetime.date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", t)
    if m:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


S = {key(r.get("setting")): (r.get("value") or "").strip() for r in sheet("Settings") if r.get("setting")}
API_KEY = S.get("googleapikey", "")
SITE_NAME = S.get("sitename") or "Xavier's Photography"
LOCATION = S.get("location") or "Tuscarawas County, Ohio"

posts, used = [], {}
for i, r in enumerate([r for r in sheet("Posts") if r.get("title") and not no(r.get("show"))]):
    date = r.get("date", "")
    slug = slugify((date + " " if date and not SEASON.match(date) else "") + r["title"]) or f"post-{i}"
    if slug in used:
        used[slug] += 1
        slug += f"-{used[slug]}"
    else:
        used[slug] = 1
    posts.append({"slug": slug, "title": r["title"], "date": date, "story": r.get("story", ""),
                  "folders": drive_ids(r.get("drivefolderlink") or r.get("drivefolder") or r.get("folder")),
                  "cover": r.get("coverphotolink") or r.get("coverphoto") or r.get("cover") or "",
                  "category": (r.get("category") or "").strip()})
albums = [{"title": r["title"], "description": r.get("description", ""), "section": r.get("section", ""),
           "folders": drive_ids(r.get("drivefolderlink") or r.get("drivefolder") or r.get("folder")),
           "cover": r.get("coverphotolink") or r.get("coverphoto") or r.get("cover") or ""}
          for r in sheet("Albums") if r.get("title") and not no(r.get("show"))]


# ---------- Google Drive (photos, for previews and counts) ----------
_drive = {}


def taken_at(f):
    t = (f.get("imageMediaMetadata") or {}).get("time")
    if t and re.match(r"^\d{4}:\d\d:\d\d \d\d:\d\d:\d\d", t):
        return t[:19].replace(":", "-", 2)
    return (f.get("modifiedTime") or "9999").replace("T", " ")[:19]


def drive_list(folder):
    if folder in _drive:
        return _drive[folder]
    files, subs = [], []
    if fx is not None:
        files = list(fx.get("drive", {}).get(folder, []))
    elif API_KEY:
        token = ""
        try:
            while True:
                q = {"q": f"'{folder}' in parents and trashed=false", "key": API_KEY, "pageSize": "1000",
                     "fields": "nextPageToken,files(id,name,mimeType,modifiedTime,imageMediaMetadata(width,height,rotation,time))"}
                if token:
                    q["pageToken"] = token
                # Your API key only works from your website, so say we're asking on its behalf.
                j = json.loads(http("https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode(q), {"Referer": SITE + "/"}))
                files += j.get("files", [])
                token = j.get("nextPageToken")
                if not token:
                    break
        except Exception as e:
            print(f"  (couldn't list Drive folder {folder[:8]}…: {e})")
    media = sorted([f for f in files if re.match(r"^(image|video)/", f.get("mimeType", ""))], key=taken_at)
    subs = [f["id"] for f in files if f.get("mimeType") == "application/vnd.google-apps.folder"]
    _drive[folder] = (media, subs)
    return _drive[folder]


def all_media(folder, depth=0):
    """Every photo/video in a folder, including inside its sub-folders (up to 3 levels), oldest to newest."""
    media, subs = drive_list(folder)
    if depth >= 3 or not subs:
        return media
    return sorted(media + [f for s in subs for f in all_media(s, depth + 1)], key=taken_at)


def gallery(folders, cover_link):
    media = [f for fo in folders for f in all_media(fo)]
    photos = [f for f in media if f["mimeType"].startswith("image/")]
    cover = drive_ids(cover_link)[0] if drive_ids(cover_link) else None
    if not cover and photos:
        named = [f for f in photos if "cover" in f["name"].lower()]
        cover = (named[0] if named else photos[min(len(photos) - 1, int(len(photos) * 0.3))])["id"]
    return {"photos": photos, "videos": len(media) - len(photos), "cover": cover}


img = lambda fid, w: f"https://lh3.googleusercontent.com/d/{fid}=w{w}"
e = lambda s: html.escape(str(s or ""), quote=True)


def count_text(g):
    p, v = len(g["photos"]), g["videos"]
    parts = ([f"{p:,} photo{'s' if p != 1 else ''}"] if p else []) + ([f"{v} video{'s' if v != 1 else ''}"] if v else [])
    return " and ".join(parts)


# ---------- Page building ----------
TEMPLATE = read("index.html")
ANNOUNCE = re.compile(r'<a id="announce"[^>]*>.*?</a>', re.S)


def route_href(h):
    """'#/photos' -> '/photos/' (same as the site's pathFor)."""
    h = str(h or "").strip()
    if h.startswith("#/"):
        r = h[2:].strip("/")
        return f"/{r}/" if r else "/"
    return h or "/photos/"


def bake(h):
    """Put the Sheet's announcement banner into the page itself, so nothing jumps when the site loads."""
    text = S.get("announcement", "").strip()
    tag = (f'<a id="announce" class="announce" href="{e(route_href(S.get("announcementlink")))}">{e(text)}</a>' if text
           else '<a id="announce" class="announce" hidden></a>')
    return ANNOUNCE.sub(lambda m: tag, h, count=1)
SLOT = re.compile(r"<!--XP:STATIC-->.*?<!--/XP:STATIC-->", re.S)


def page(path, title, desc, image, body, jsonld=None, noindex=False):
    url = SITE + path
    h = TEMPLATE
    h = re.sub(r"<title>.*?</title>", f"<title>{e(title)}</title>", h, count=1, flags=re.S)
    h = re.sub(r'(<meta name="description" content=")[^"]*(")', lambda m: m.group(1) + e(desc) + m.group(2), h, count=1)
    h = re.sub(r'(<meta property="og:title" content=")[^"]*(")', lambda m: m.group(1) + e(title) + m.group(2), h, count=1)
    h = re.sub(r'(<meta property="og:description" content=")[^"]*(")', lambda m: m.group(1) + e(desc) + m.group(2), h, count=1)
    h = re.sub(r'(<meta property="og:url" content=")[^"]*(")', lambda m: m.group(1) + e(url) + m.group(2), h, count=1)
    h = re.sub(r'(<link rel="canonical" href=")[^"]*(")', lambda m: m.group(1) + e(url) + m.group(2), h, count=1)
    if image:
        h = re.sub(r'(<meta property="og:image" content=")[^"]*(")', lambda m: m.group(1) + e(image) + m.group(2), h, count=1)
    extra = [MARK, '<meta name="twitter:card" content="summary_large_image">']
    if noindex:
        extra.append('<meta name="robots" content="noindex">')
    if jsonld:
        extra.append('<script type="application/ld+json">' + json.dumps(jsonld, ensure_ascii=False).replace("</", "<\\/") + "</script>")
    h = h.replace('<meta name="theme-color"', "\n".join(extra) + '\n<meta name="theme-color"', 1)
    h = SLOT.sub(lambda m: f"<!--XP:STATIC-->{body}<!--/XP:STATIC-->", h, count=1)
    return bake(h)


def thumbs(g, label, n=12):
    total = len(g["photos"])
    pics = g["photos"][:n]
    if not pics:
        return ""
    return ('<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px">'
            + "".join(f'<img src="{img(f["id"], 600)}" alt="{e(label)}: photo {k + 1} of {total}" loading="lazy" '
                      f'style="width:100%;aspect-ratio:3/2;object-fit:cover;border-radius:8px">' for k, f in enumerate(pics))
            + "</div>")


def section(inner):
    return f'<section class="light block-sm"><div class="wrap">{inner}</div></section>'


def link_list(items):
    return "<ul style=\"columns:2 260px;padding-left:18px;line-height:1.9\">" + "".join(f'<li><a href="{e(u)}">{e(t)}</a></li>' for u, t in items) + "</ul>"


written, pages_made, sitemap = 0, set(), []
today = datetime.date.today().isoformat()
website = {"@id": SITE + "/#website"}
business = {"@id": SITE + "/#business"}
place = {"@type": "AdministrativeArea", "name": LOCATION}

# Galleries
for p in posts:
    g = gallery(p["folders"], p["cover"])
    when = parse_date(p["date"])
    cnt = count_text(g)
    desc = re.sub(r"\s+", " ", p["story"]).strip()
    desc = (desc[:150] + " " if desc else "") + f"{cnt or 'Photos'} from {p['title']}{' (' + p['date'] + ')' if p['date'] else ''}, free to download, by {SITE_NAME} in {LOCATION}."
    title = f"{p['title']} Photos · {SITE_NAME}"
    path = f"/photos/{p['slug']}/"
    ld = {"@context": "https://schema.org", "@type": "ImageGallery", "@id": SITE + path + "#gallery", "name": f"{p['title']} photos",
          "description": desc, "url": SITE + path, "isPartOf": website, "author": business, "contentLocation": place,
          "isAccessibleForFree": True}
    if when:
        ld["datePublished"] = when.isoformat()
    if g["photos"]:
        ld["image"] = [img(f["id"], 1200) for f in g["photos"][:6]]
        ld["numberOfItems"] = len(g["photos"]) + g["videos"]
    body = (f'<div class="wrap"><div class="post-head"><a class="backbtn" href="/photos/">Back to all photos</a>'
            f'<div class="eyebrow" style="margin-top:22px">{e(p["date"])}</div><h1 class="display">{e(p["title"])}</h1>'
            f'<div class="story">{"".join(f"<p>{e(x)}</p>" for x in re.split(r"\n\s*\n", p["story"]) if x.strip())}</div>'
            f'<p class="muted">{e((cnt[0].upper() + cnt[1:]) if cnt else "Photos")} from {e(p["title"])}, free to view and download.</p></div></div>'
            + section(thumbs(g, p["title"]) + '<p style="margin-top:20px"><a href="/photos/">See every gallery</a></p>'))
    written += write_if_changed(path.strip("/") + "/index.html", page(path, title, desc, img(g["cover"], 1200) if g["cover"] else "", body, ld))
    pages_made.add(path.strip("/"))
    sitemap.append((path, when.isoformat() if when else today))

# Albums (only ones listed in the Sheet; folders inside them still open fine on the site)
for a in albums:
    if not a["folders"]:
        continue
    g = gallery(a["folders"][:1], a["cover"])
    cnt = count_text(g)
    path = f"/albums/{a['folders'][0]}/"
    desc = (a["description"].strip() + " " if a["description"].strip() else "") + f"{a['title']}: full-resolution photos from {SITE_NAME}, free to download."
    ld = {"@context": "https://schema.org", "@type": "CollectionPage", "name": a["title"], "description": desc, "url": SITE + path, "isPartOf": website, "author": business}
    body = (f'<div class="wrap"><div class="post-head"><a class="backbtn" href="/albums/">Back to Albums</a>'
            f'<h1 class="display" style="margin-top:22px">{e(a["title"])}</h1><div class="story"><p>{e(a["description"])}</p></div>'
            f'{f"<p class=muted>{e(cnt)}</p>" if cnt else ""}</div></div>' + section(thumbs(g, a["title"])))
    written += write_if_changed(path.strip("/") + "/index.html", page(path, f"{a['title']} · {SITE_NAME}", desc, img(g["cover"], 1200) if g["cover"] else "", body, ld))
    pages_made.add(path.strip("/"))
    sitemap.append((path, today))

# Section pages
all_links = [(f"/photos/{p['slug']}/", f"{p['title']}{' (' + p['date'] + ')' if p['date'] else ''}") for p in posts]
sections = {
    "photos": (f"Photos · {SITE_NAME}", f"Every event, newest first: football, marching band, concerts, parades and graduations in {LOCATION}. Free to download.",
               f'<div class="wrap"><div class="page-head"><div class="eyebrow">Galleries</div><h1 class="display">Photos</h1><p>Every event, newest first.</p></div></div>' + section(link_list(all_links))),
    "albums": (f"Albums · {SITE_NAME}", f"Full-resolution photo albums by season and category from {SITE_NAME}, {LOCATION}.",
               f'<div class="wrap"><div class="page-head"><div class="eyebrow">Google Drive collections</div><h1 class="display">Albums</h1></div></div>'
               + section(link_list([(f"/albums/{a['folders'][0]}/", a["title"]) for a in albums if a["folders"]]))),
    "schedule": (f"Where I'll Be · {SITE_NAME}", f"Upcoming events {SITE_NAME} will be photographing around {LOCATION}.",
                 f'<div class="wrap"><div class="page-head"><div class="eyebrow">Where I\'ll be</div><h1 class="display">Schedule</h1><p>{e(S.get("scheduleintro", ""))}</p></div></div>'),
    "about": (f"About · {SITE_NAME}", S.get("tagline") or f"Free event photos in {LOCATION}.",
              f'<div class="wrap"><div class="page-head"><div class="eyebrow">About</div><h1 class="display">{e(S.get("abouttitle") or "About")}</h1>'
              + "".join(f"<p>{e(x)}</p>" for x in re.split(r"\n\s*\n", S.get("abouttext", "")) if x.strip()) + "</div></div>"),
}
for name, (title, desc, body) in sections.items():
    written += write_if_changed(f"{name}/index.html", page(f"/{name}/", title, desc, "", body))
    sitemap.append((f"/{name}/", today))
written += write_if_changed("favorites/index.html", page("/favorites/", f"Favorites · {SITE_NAME}", "Your favorite photos, saved on this device.", "",
                                                        '<div class="wrap"><div class="page-head"><h1 class="display">Favorites</h1></div></div>', noindex=True))

# Home page: fill in its readable text (the latest galleries), without touching anything else
home_body = (f'<div class="wrap"><div class="page-head"><div class="eyebrow">{e(LOCATION)}</div><h1 class="display">{e(SITE_NAME)}</h1>'
             f'<p>{e(S.get("tagline", ""))}</p></div></div>' + section("<h2>Latest galleries</h2>" + link_list(all_links[:12]) + '<p><a href="/photos/">See every gallery</a></p>'))
written += write_if_changed("index.html", bake(SLOT.sub(lambda m: f"<!--XP:STATIC-->{home_body}<!--/XP:STATIC-->", TEMPLATE, count=1)))

# Not-found page: the full site, so brand-new galleries still open before their page is built
nf = SLOT.sub("<!--XP:STATIC--><div class=\"spinner\"></div><!--/XP:STATIC-->", TEMPLATE, count=1)
nf = nf.replace('<meta name="theme-color"', '<meta name="robots" content="noindex" data-keep="1">\n<meta name="theme-color"', 1)
written += write_if_changed("404.html", bake(nf))

# Remove pages for galleries that were deleted or renamed
for top in ("photos", "albums"):
    base = os.path.join(ROOT, top)
    if not os.path.isdir(base):
        continue
    for d in os.listdir(base):
        f = os.path.join(base, d, "index.html")
        if os.path.isfile(f) and f"{top}/{d}" not in pages_made and MARK in open(f, encoding="utf-8").read():
            os.remove(f)
            if not os.listdir(os.path.join(base, d)):
                os.rmdir(os.path.join(base, d))
            written += 1
            print(f"  removed old page /{top}/{d}/")

# Sitemap
xml = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
       f"  <url><loc>{SITE}/</loc><lastmod>{today}</lastmod><priority>1.0</priority></url>"]
xml += [f"  <url><loc>{e(SITE + u)}</loc><lastmod>{d}</lastmod></url>" for u, d in sitemap]
xml.append("</urlset>")
old = read("sitemap.xml") if os.path.exists(os.path.join(ROOT, "sitemap.xml")) else ""
new_xml = "\n".join(xml) + "\n"
if re.sub(r"<lastmod>[^<]*</lastmod>", "", old) != re.sub(r"<lastmod>[^<]*</lastmod>", "", new_xml):   # ignore date-only changes
    written += write_if_changed("sitemap.xml", new_xml)

print(f"Built {len(posts)} gallery pages and {sum(1 for a in albums if a['folders'])} album pages; {written} file(s) changed.")
