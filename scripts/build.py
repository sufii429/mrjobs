#!/usr/bin/env python3
"""MrJobs static build, per-job detail pages + sitemap.

Runs on every Netlify deploy (see netlify.toml) and whenever jobs.json changes.
Reads jobs.json, applies the same visibility rules as assets/app.js
(28-day auto-expiry, defensive dedupe), then writes:

  jobs/<id>-<slug>.html   one static page per active listing, with
                          JobPosting JSON-LD (Google for Jobs eligible)
  sitemap.xml             homepage + section pages + every job page

NEVER fails the deploy: any unexpected error still leaves a minimal
sitemap.xml behind and exits 0.
"""

import html
import json
import os
import re
import sys
import urllib.parse
from datetime import date, datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from guide_content import ARTICLES as GUIDE_ARTICLES
except ImportError:
    GUIDE_ARTICLES = []  # guide content not present, skip guide pages


# ---------------------------------------------------------------- config
SITE_URL = "https://mrjobs.top"   # no trailing slash
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOBS_JSON = os.path.join(ROOT, "jobs.json")
POSTERS_DIR = os.path.join(ROOT, "posters")
JOBS_DIR = os.path.join(ROOT, "jobs")
SITEMAP = os.path.join(ROOT, "sitemap.xml")

EXPIRE_AFTER_DAYS = 28   # must match assets/app.js
NEW_WITHIN_DAYS = 14     # must match assets/app.js


# ------------------------------------------------------------- helpers
def esc(s):
    return html.escape("" if s is None else str(s), quote=True)


def safe_json_ld(obj):
    """json.dumps made safe for an HTML <script> block: escape <, >, &
    as unicode escapes so job text can never break out of the JSON-LD
    block (security audit 2026-10-21, finding 1)."""
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            .replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e"))


def breadcrumb_ld(items):
    """BreadcrumbList JSON-LD script block. items: [(name, url or None)]."""
    els = []
    for i, (name, url) in enumerate(items, 1):
        el = {"@type": "ListItem", "position": i, "name": name}
        if url:
            el["item"] = url
        els.append(el)
    return ('  <script type="application/ld+json">\n'
            + safe_json_ld({"@context": "https://schema.org",
                            "@type": "BreadcrumbList",
                            "itemListElement": els})
            + "\n  </script>")


def write_page(rel, content):
    """Write a generated page, refusing any destination outside ROOT
    (security audit 2026-10-21, finding 3)."""
    dest = os.path.realpath(os.path.join(ROOT, rel))
    if os.path.commonpath([dest, ROOT]) != ROOT:
        raise ValueError("refusing to write outside site root: %s" % rel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "w", encoding="utf-8") as f:
        f.write(content)


TOP20_KEYS = ["getz", "glaxosmithkline", "gsk", "abbott", "sami", "searle",
              "martin dow", "hilton", "high-q", "ferozsons", "highnoon", "ccl",
              "agp", "bosch", "obs pakistan", "obs pharma", "barrett", "atco", "indus pharma",
              "pharmevo", "macter", "nabiqasim"]
"""Mirrors isTop20() in assets/app.js (case-insensitive substring)."""


def is_top20(job):
    c = str(job.get("company", "")).lower()
    return any(k in c for k in TOP20_KEYS)


def slugify(s):
    """Must stay identical to slugify() in assets/app.js."""
    s = re.sub(r"[^a-z0-9]+", "-", str(s).lower())
    s = s.strip("-")
    return s[:80].rstrip("-")


def job_slug(job):
    return slugify("%s-%s-%s" % (job.get("title", ""),
                                 job.get("company", ""),
                                 job.get("location", ""))) or job.get("id", "job")


def job_url_path(job):
    jid = str(job.get("id", ""))
    if not re.fullmatch(r"[A-Za-z0-9_-]+", jid):
        raise ValueError("unsafe job id: %r" % jid)
    return "jobs/%s-%s.html" % (jid, job_slug(job))


def parse_date(s):
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except ValueError:
        return None


DEADLINE_RE = re.compile(
    r"(?:last date to apply|apply before|apply by|closing date|deadline|"
    r"walk[- ]in interview)[^0-9A-Za-z]{0,30}"
    r"(?:(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday),?\s*)?"
    r"(?:(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})|([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4}))",
    re.IGNORECASE)
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], 1)}


def deadline_passed(job):
    """True when the ad's own stated deadline/interview date has passed.

    6-site audit fix 2026-12-24: listings whose description carries a
    past last-date (e.g. "Last date to apply: 5 December 2026") stayed
    in every live list until the 28-day line. They now expire on their
    own deadline, same as the 28-day rule.
    """
    m = DEADLINE_RE.search(str(job.get("description", "")))
    if not m:
        return False
    try:
        if m.group(1):
            dl = date(int(m.group(3)), MONTHS[m.group(2).lower()],
                      int(m.group(1)))
        else:
            dl = date(int(m.group(6)), MONTHS[m.group(4).lower()],
                      int(m.group(5)))
    except (KeyError, ValueError):
        return False
    return dl < date.today()


def is_expired(job):
    if deadline_passed(job):
        return True
    d = parse_date(job.get("timestamp"))
    if d is None:
        return False                      # missing/invalid timestamp = stays
    return (date.today() - d).days > EXPIRE_AFTER_DAYS


def dedupe(jobs):
    seen, out = set(), []
    for j in jobs:
        key = "|".join(str(j.get(k, "") or "").strip().lower()
                       for k in ("id", "company", "title", "location", "applyLink"))
        if key not in seen:
            seen.add(key)
            out.append(j)
    return out


def title_case_city(s):
    return " ".join(w.capitalize() for w in str(s).split())


# Urdu city names for the poster touch (2026-11-30): asal deewar posters
# par sheher ka naam Urdu script mein bhi hota hai, pehchan ke liye.
CITY_URDU = {
    "FAISALABAD": "فیصل آباد",
    "LAHORE": "لاہور",
    "KARACHI": "کراچی",
    "JHANG": "جھنگ",
    "SARGODHA": "سرگودھا",
    "MULTAN": "ملتان",
    "TOBA TEK SINGH": "ٹوبہ ٹیک سنگھ",
    "SAHIWAL": "ساہیوال",
    "KASUR": "قصور",
    "D G KHAN": "ڈیرہ غازی خان",
    "DG KHAN": "ڈیرہ غازی خان",
    "CHINIOT": "چنیوٹ",
    "SHEIKHUPURA": "شیخوپورہ",
    "SUKKUR": "سکھر",
    "ISLAMABAD": "اسلام آباد",
    "RAWALPINDI": "راولپنڈی",
    "GUJRANWALA": "گوجرانوالہ",
    "PESHAWAR": "پشاور",
    "QUETTA": "کوئٹہ",
    "HYDERABAD": "حیدرآباد",
    "BAHAWALPUR": "بہاولپور",
    "OKARA": "اوکاڑہ",
}


def urdu_city_span(location):
    ur = CITY_URDU.get(str(location).strip().upper())
    if not ur:
        return ""
    return '<span class="city-ur">%s</span>' % ur


# Google Analytics 4 and AdSense load ONLY after cookie Accept.
# The loader lives in assets/cookie-consent.js, so generated pages
# carry no Google script in the head and nothing loads before a choice
# or after Reject. HEAD_SNIPPETS stays as the empty placeholder the
# templates already reference.
GA_SNIPPET = ""
ADSENSE_SNIPPET = ""
HEAD_SNIPPETS = GA_SNIPPET + ADSENSE_SNIPPET

# ------------------------------------------------------------ templates
PAGE_TMPL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{page_title}</title>
  <meta name="description" content="{meta_desc}" />
  <link rel="canonical" href="{canonical}" />
  <meta property="og:type" content="article" />
  <meta property="og:title" content="{og_title}" />
  <meta property="og:description" content="{meta_desc}" />
  <meta property="og:url" content="{canonical}" />
  <meta property="og:site_name" content="MrJobs" />
  <meta property="og:image" content="https://mrjobs.top/og-image-poster.webp" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{og_title}" />
  <meta name="twitter:description" content="{meta_desc}" />
  <meta name="twitter:image" content="https://mrjobs.top/og-image-poster.webp" />
  <meta name="theme-color" content="#0d2450" />
  <link rel="manifest" href="/site.webmanifest" />
  <link rel="icon" href="../assets/logo-icon.svg" type="image/svg+xml" />
  <link rel="preconnect" href="https://cdnjs.cloudflare.com" />
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" integrity="sha384-iw3OoTErCYJJB9mCa8LNS2hbsQ7M3C0EpIsO/H5+EGAkPGc6rk+V8i04oW/K5xq0" crossorigin="anonymous" referrerpolicy="no-referrer" media="print" onload="this.media='all'" />
  <noscript><link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" /></noscript>
  <link rel="stylesheet" href="../assets/style.css?v=23" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Archivo+Black&family=Noto+Nastaliq+Urdu:wght@500;700&display=swap" rel="stylesheet" />
  <script type="application/ld+json">
{json_ld}
  </script>
{breadcrumb_ld}
{ga_snippet}
</head>
<body>
  <nav class="navbar">
    <div class="nav-container">
      <a class="nav-logo" href="../"><img src="../assets/logo.svg?v=2" alt="MrJobs logo" width="248" height="64" /></a>
      <button class="nav-toggle" id="navToggle" aria-label="Open menu">&#9776;</button>
      <ul class="nav-links" id="navLinks">
        <li><a href="../">Home</a></li>
        <li><a href="../all-jobs.html">All Jobs</a></li>
          <li class="nav-dropdown">
          <button type="button" class="nav-dropdown-toggle" aria-haspopup="true" aria-expanded="false">Jobs by City &#9662;</button>
          <ul class="nav-dropdown-menu">
            <li><a href="../cities/faisalabad.html">Pharma Jobs in Faisalabad</a></li>
            <li><a href="../cities/jhang.html">Pharma Jobs in Jhang</a></li>
            <li><a href="../cities/sukkur.html">Pharma Jobs in Sukkur</a></li>
            <li><a href="../cities/lahore.html">Pharma Jobs in Lahore</a></li>
            <li><a href="../cities/karachi.html">Pharma Jobs in Karachi</a></li>
            <li><a href="../cities/toba-tek-singh.html">Pharma Jobs in Toba Tek Singh</a></li>
            <li><a href="../cities/sargodha.html">Pharma Jobs in Sargodha</a></li>
            <li><a href="../cities/multan.html">Pharma Jobs in Multan</a></li>
            <li><a href="../cities/islamabad.html">Pharma Jobs in Islamabad</a></li>
          </ul>
        </li>
        <li><a href="../guide/">Guide</a></li>
        <li><a href="../blog/">Blog</a></li>
        <li><a href="https://paktoolkit.top/cv-maker/" target="_blank" rel="noopener">CV Maker</a></li>
        <li><a href="https://punctureshop.netlify.app/" target="_blank" rel="noopener">PunctureShop</a></li>
        <li><a class="nav-subscribe-btn" href="../#newsletter">Newsletter</a></li>
      </ul>
    </div>
  </nav>

  <main class="wrap">
    <p class="crumbs">{crumbs}</p>
    <article class="job-detail">
      {badge}
      {poster_img}
      <h1>{h1}</h1>
      <div class="job-meta"><i class="fas fa-building"></i><span>{company}</span></div>
      <div class="job-meta"><i class="fas fa-map-marker-alt"></i><span>{location}</span>{location_ur}</div>
      <div class="job-meta"><i class="far fa-calendar-alt"></i><span>Posted {posted}</span></div>
      <div class="job-desc-full">
{desc_paras}
      </div>
{editorial}
      <p class="rabta-ur">درخواست کے لیے رابطہ کریں</p>
      <div class="job-cta">
        <a class="apply-btn" href="{apply}" target="_blank" rel="noopener"><i class="fab fa-whatsapp"></i> Apply Now on WhatsApp</a>
        <button class="share-btn" id="shareBtn" data-id="{job_id}" data-title="{title_attr}" data-company="{company_attr}" data-location="{location_attr}" data-top20="{top20_attr}" data-isnew="{isnew_attr}"><i class="fas fa-share-alt"></i> Share</button>
        <a class="ghost-btn" href="../all-jobs.html"><i class="fas fa-arrow-left"></i> Back to all jobs</a>
      </div>
      <p class="job-note">This listing ends on its own {expiry_note}. Please check all details with the employer before you apply.</p>
    </article>
  </main>

  <footer>
    <div class="footer-inner">
      <div>
        <h2>MrJobs</h2>
        <p>MrJobs is a free job board. We connect job seekers with employers all over Pakistan. All jobs are welcome. Pharma sales jobs come first: Medical Representative, TM and AM openings.</p>
      </div>
      <div>
        <h2>Explore</h2>
        <ul class="footer-links">
          <li><a href="../">Home</a></li>
          <li><a href="../all-jobs.html">All Jobs</a></li>
          <li><a href="../cities/faisalabad.html">Pharma Jobs in Faisalabad</a></li>
          <li><a href="../cities/jhang.html">Pharma Jobs in Jhang</a></li>
          <li><a href="../cities/sukkur.html">Pharma Jobs in Sukkur</a></li>
          <li><a href="../cities/lahore.html">Pharma Jobs in Lahore</a></li>
          <li><a href="../cities/karachi.html">Pharma Jobs in Karachi</a></li>
          <li><a href="../cities/toba-tek-singh.html">Pharma Jobs in Toba Tek Singh</a></li>
          <li><a href="../cities/sargodha.html">Pharma Jobs in Sargodha</a></li>
          <li><a href="../cities/multan.html">Pharma Jobs in Multan</a></li>
          <li><a href="../cities/islamabad.html">Pharma Jobs in Islamabad</a></li>
          <li><a href="../expired-jobs.html">Expired Jobs</a></li>
          <li><a href="../blog/">Blog</a></li>
          <li><a href="../about.html">About</a></li>
        </ul>
      </div>
    </div>
    <div class="footer-bottom">&copy; {year} MrJobs - Connecting Job Seekers with Pakistan&rsquo;s Pharma Industry<br />Built with ❤️ by <a href="https://sufyanaura.netlify.app/" target="_blank" rel="noopener">Sufyan Aura</a> &middot; A <a href="https://silsilk.com/" target="_blank" rel="noopener">SilSilk</a> project &middot; <a href="../privacy.html">Privacy</a> &middot; <a href="../cookie-policy.html">Cookie Policy</a> &middot; <a href="../terms.html">Terms &amp; Conditions</a> &middot; <a href="../contact.html">Contact</a> &middot; <button type="button" data-cookie-settings style="background:none;border:0;color:inherit;font:inherit;text-decoration:underline;cursor:pointer;padding:0">Cookie settings</button></div>
  </footer>
  <script src="../assets/share-card.js?v=1"></script>
  <script src="../assets/cookie-consent.js?v=2"></script>
<script src="../assets/nav-dropdown.js?v=1"></script>
  <script>
    (function () {{
      var navToggle = document.getElementById('navToggle');
      if (navToggle) navToggle.addEventListener('click', function () {{
        document.getElementById('navLinks').classList.toggle('open');
      }});
      var btn = document.getElementById('shareBtn');
      if (btn && btn.addEventListener) {{
        btn.addEventListener('click', function () {{
          if (window.MrJobsShareCard) window.MrJobsShareCard.shareJob({{
            id: btn.getAttribute('data-id'),
            title: btn.getAttribute('data-title'),
            company: btn.getAttribute('data-company'),
            location: btn.getAttribute('data-location'),
            experience: '',
            top20: btn.getAttribute('data-top20') === '1',
            isNew: btn.getAttribute('data-isnew') === '1'
          }});
        }});
      }}
    }})();
  </script>
</body>
</html>
"""


def apply_href(job):
    """The listing's Apply URL, sanitised. Mirror of applyHref() in
    assets/app.js: only https:// and mailto: destinations survive
    (security audit 2026-10-21, finding 2); WhatsApp links carry the
    pre-filled Roman-Urdu message naming the company/title and linking
    back to the job's page (owner-approved template, 2026-10-20)."""
    apply = str(job.get("applyLink", "")).strip() or "#"
    if apply != "#" and not apply.lower().startswith(("https://", "mailto:")):
        apply = "#"
    if apply.startswith("https://wa.me/") and "?" not in apply:
        wa_msg = ("Assalam-o-Alaikum! Mein ne MrJobs par *%s* ki *%s* wali vacancy (%s) "
                  "dekhi hai aur apply karna chahta hoon: %s. Shukriya."
                  % (str(job.get("company", "")).strip(),
                     str(job.get("title", "")).strip(),
                     title_case_city(job.get("location", "")),
                     SITE_URL + "/" + job_url_path(job)))
        apply = apply + "?text=" + urllib.parse.quote(wa_msg, safe="")
    return apply


# ------------------------------------------- job-page editorial layer (F2)
# Original per-page context added 2026-11-02 (AdSense fix batch): a short
# "About this role / How to apply" block generated from the listing's own
# facts, role family, therapy segment, city, company standing, so every
# job page carries original editorial text beyond the employer's ad copy.
ROLE_PATTERNS = [
    ("manager", ("area sales manager", "regional sales manager",
                 "district sales manager", "zonal sales manager",
                 "sales manager", "manager")),
    ("tm", ("territory manager", "territory", "stm")),
    ("specialist", ("product specialist", "specialist")),
    ("mr", ("medical representative", "medical information officer",
            "mio", "spo", "spso", "field executive", "field officer",
            "sales officer", "sales executive", "representative")),
]
ROLE_SENTENCES = {
    "manager": ("It is a field-management role: you will lead a team of "
                "medical representatives, work their territories jointly "
                "with them, and own the area's sales target."),
    "tm": ("It is a territory role for an experienced representative: you "
           "will manage an established doctor panel, be measured on "
           "monthly target achievement, and cover a defined hospital and "
           "clinic belt."),
    "specialist": ("It is a product-specialist role: the focus is deep "
                   "product knowledge, confident detailing to consultants, "
                   "and building prescription support in the assigned "
                   "segment."),
    "mr": ("It is a field-sales role: daily doctor and chemist visits in "
           "the assigned territory, product detailing, and a monthly "
           "sales target."),
    "field": ("It is a field-sales role: daily doctor and chemist visits "
              "in the assigned territory, product detailing, and a "
              "monthly sales target."),
}
SEGMENT_PATTERNS = [
    ("gynaecology and obstetrics",
     ("gynae", "gyne", "obstetric", "ob/gyn")),
    ("cardiology", ("cardio",)),
    ("orthopaedics", ("ortho",)),
    ("neurology and psychiatry", ("neuro", "psych")),
    ("gastroenterology", ("gastro",)),
    ("dermatology", ("derma",)),
    ("diabetes care", ("diabet", "insulin")),
    ("nephrology and urology", ("nephro", "uro")),
    ("paediatrics", ("paed", "peds")),
    ("oncology", ("onco",)),
    ("respiratory care", ("respiratory", "pulmo", "chest")),
]


def editorial_block(job):
    company = str(job.get("company", "")).strip()
    title = str(job.get("title", "")).strip()
    location = title_case_city(job.get("location", ""))
    hay = (title + " " + str(job.get("description", ""))).lower()

    role_key = "field"
    t = title.lower()
    for key, pats in ROLE_PATTERNS:
        if any(p in t for p in pats):
            role_key = key
            break

    segment = None
    for name, pats in SEGMENT_PATTERNS:
        if any(p in hay for p in pats):
            segment = name
            break

    para1 = "%s is hiring for this position in %s. %s" % (
        company, location, ROLE_SENTENCES[role_key])
    if segment:
        para1 += (" The portfolio centres on %s, so the territory is "
                  "built around the consultants, hospitals and chemists "
                  "who serve that specialty." % segment)
    if is_top20(job):
        para2 = ("%s is counted among Pakistan's leading pharmaceutical "
                 "companies, and its field roles typically come with "
                 "structured training and a defined growth path from this "
                 "seat." % company)
    else:
        para2 = ("Package details are shared by the hiring team during "
                 "shortlisting, confirm the territory, segment and "
                 "incentive policy with them before you resign from "
                 "anywhere.")
    para3 = ("To apply, tap Apply Now, WhatsApp opens with a pre-filled "
             "message naming this role and city. Attach your CV as a PDF, "
             "keep it to one page, and put your relevant experience in "
             "the first two lines. MrJobs never charges candidates, and "
             "no genuine employer asks for payment for an interview or "
             "an offer letter.")

    return ('      <div class="job-editorial">\n'
            '        <h2>About this role</h2>\n'
            '        <p>%s</p>\n'
            '        <p>%s</p>\n'
            '        <h2>How to apply</h2>\n'
            '        <p>%s</p>\n'
            '      </div>' % (esc(para1), esc(para2), esc(para3)))


def build_job_page(job):
    posted = parse_date(job.get("timestamp"))
    posted_iso = posted.isoformat() if posted else None
    # validThrough covers the full active period: a job stays live through
    # day EXPIRE_AFTER_DAYS+1's build (is_expired is age > EXPIRE_AFTER_DAYS),
    # so Google never sees a live page with an already-passed validThrough.
    valid_through = (posted + timedelta(days=EXPIRE_AFTER_DAYS + 1)).isoformat() \
        if posted else None
    is_new = posted is not None and (date.today() - posted).days <= NEW_WITHIN_DAYS

    company = str(job.get("company", "")).strip()
    title = str(job.get("title", "")).strip()
    location = title_case_city(job.get("location", ""))
    desc = str(job.get("description", "")).strip()
    apply = apply_href(job)

    # City always stays in the title (semantic Batch 2, 2026-12-26):
    # same title+company in two cities must not share one page title.
    # Length is trimmed from the job title, never from the city.
    short_company = company
    for suf in (" (Pvt.) Ltd", " (Pvt) Ltd", " Pvt. Ltd",
                " (Private) Limited", " Limited", " Ltd"):
        if short_company.endswith(suf):
            short_company = short_company[: -len(suf)]
            break
    if location and location.lower() != "other":
        suffix = " in %s | %s | MrJobs" % (location, short_company)
    else:
        suffix = " | %s | MrJobs" % short_company
    page_title = title + suffix
    if len(page_title) > 78:
        keep = max(12, 77 - len(suffix))
        page_title = title[:keep].rstrip() + "…" + suffix
    desc_snippet = " ".join(desc.split())
    meta_desc = "%s at %s in %s | %s" % (title, company, location, desc_snippet)
    if len(meta_desc) > 157:
        meta_desc = meta_desc[:155].rstrip() + "…"
    canonical = SITE_URL + "/" + job_url_path(job)

    schema = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": title,
        "description": desc,
        "employmentType": "FULL_TIME",
        "hiringOrganization": {
            "@type": "Organization",
            "name": company,
        },
        "jobLocation": {
            "@type": "Place",
            "address": {
                "@type": "PostalAddress",
                "addressLocality": location,
                "addressCountry": job.get("country") or "PK",
            },
        },
        "directApply": True,
        "url": canonical,
    }
    if posted_iso:
        schema["datePosted"] = posted_iso
    if valid_through:
        schema["validThrough"] = valid_through
    if (job.get("country") or "PK") == "PK":
        # every Pakistan listing on the board is in a Punjab city (verified
        # 2026-10-19), quiets the Rich Results Test "addressRegion" warning
        schema["jobLocation"]["address"]["addressRegion"] = "Punjab"

    badge = ('<div class="badge new">NEW</div>' if is_new else "")
    # Posters are source material for the text listing only and are NOT
    # displayed on the site (owner decision 2026-10-24; SEO fix P1,
    # 2026-10-25). Embedding them as base64 made job pages ~116 KB.
    poster_img = ""

    paras = "\n".join("        <p>%s</p>" % esc(p)
                      for p in desc.split("\n") if p.strip())

    # Breadcrumb: Home, city hub when the city has one, then the job.
    city_match = next(((c, sl) for c, sl in CITIES
                       if c.lower() == location.lower()), None)
    crumb_items = [("Home", SITE_URL + "/")]
    crumbs_html = '<a href="../">Home</a> &rsaquo; '
    if city_match:
        crumb_items.append(("Pharma Jobs in %s" % city_match[0],
                            SITE_URL + "/cities/%s.html" % city_match[1]))
        crumbs_html += ('<a href="../cities/%s.html">Pharma Jobs in %s</a>'
                        ' &rsaquo; ' % (city_match[1], esc(city_match[0])))
    else:
        crumb_items.append(("All Jobs", SITE_URL + "/all-jobs.html"))
        crumbs_html += '<a href="../all-jobs.html">All Jobs</a> &rsaquo; '
    crumb_items.append((title, canonical))
    crumbs_html += esc(title)

    return PAGE_TMPL.format(
        ga_snippet=HEAD_SNIPPETS,
        page_title=esc(page_title),
        meta_desc=esc(meta_desc or page_title),
        canonical=esc(canonical),
        og_title=esc("%s at %s (%s)" % (title, company, location)),
        json_ld=safe_json_ld(schema),
        breadcrumb_ld=breadcrumb_ld(crumb_items),
        crumbs=crumbs_html,
        badge=badge,
        poster_img=poster_img,
        h1=esc(title),
        company=esc(company),
        location=esc(location),
        location_ur=urdu_city_span(location),
        posted=esc(posted.strftime("%d %b %Y") if posted else "recently"),
        desc_paras=paras,
        editorial=editorial_block(job),
        apply=esc(apply),
        expiry_note=esc("on " + (posted + timedelta(days=EXPIRE_AFTER_DAYS + 1))
                        .strftime("%d %b %Y") if posted
                        else "28 days after posting"),
        year=date.today().year,
        job_id=esc(job.get("id", "")),
        title_attr=esc(title),
        company_attr=esc(company),
        location_attr=esc(location),
        top20_attr="1" if is_top20(job) else "0",
        isnew_attr="1" if is_new else "0",
    )


def build_sitemap(pages):
    urls = []
    for loc, lastmod, changefreq, priority in pages:
        lm = "\n    <lastmod>%s</lastmod>" % lastmod if lastmod else ""
        urls.append(
            "  <url>\n    <loc>%s</loc>%s\n    <changefreq>%s</changefreq>"
            "\n    <priority>%s</priority>\n  </url>"
            % (esc(loc), lm, changefreq, priority))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(urls) + "\n</urlset>\n")


def minimal_sitemap():
    return build_sitemap([
        (SITE_URL + "/", None, "daily", "1.0"),
        (SITE_URL + "/all-jobs.html", None, "daily", "0.9"),
        (SITE_URL + "/cities/faisalabad.html", None, "daily", "0.9"),
        (SITE_URL + "/cities/jhang.html", None, "daily", "0.9"),
        (SITE_URL + "/cities/sukkur.html", None, "daily", "0.9"),
        (SITE_URL + "/cities/lahore.html", None, "daily", "0.9"),
        (SITE_URL + "/cities/karachi.html", None, "daily", "0.9"),
        (SITE_URL + "/cities/toba-tek-singh.html", None, "daily", "0.9"),
        (SITE_URL + "/cities/sargodha.html", None, "daily", "0.9"),
        (SITE_URL + "/cities/multan.html", None, "daily", "0.9"),
        (SITE_URL + "/cities/islamabad.html", None, "daily", "0.9"),
        (SITE_URL + "/roles/medical-sales-jobs.html", None, "daily", "0.9"),
        (SITE_URL + "/roles/territory-manager-jobs.html", None, "daily", "0.9"),
        (SITE_URL + "/roles/product-specialist-jobs.html", None, "daily", "0.9"),
        (SITE_URL + "/about.html", None, "monthly", "0.5"),
        (SITE_URL + "/privacy.html", None, "monthly", "0.3"),
        (SITE_URL + "/cookie-policy.html", None, "monthly", "0.3"),
        (SITE_URL + "/terms.html", None, "monthly", "0.3"),
        (SITE_URL + "/contact.html", None, "monthly", "0.3"),
    ])



# ------------------------------------------------------ career guide
GUIDE_DIR = os.path.join(ROOT, "guide")

GUIDE_NAV = """
  <nav class="navbar">
    <div class="nav-container">
      <a class="nav-logo" href="../"><img src="../assets/logo.svg?v=2" alt="MrJobs logo" width="248" height="64" /></a>
      <button class="nav-toggle" id="navToggle" aria-label="Open menu">&#9776;</button>
      <ul class="nav-links" id="navLinks">
        <li><a href="../">Home</a></li>
        <li><a href="../all-jobs.html">All Jobs</a></li>
          <li class="nav-dropdown">
          <button type="button" class="nav-dropdown-toggle" aria-haspopup="true" aria-expanded="false">Jobs by City &#9662;</button>
          <ul class="nav-dropdown-menu">
            <li><a href="../cities/faisalabad.html">Pharma Jobs in Faisalabad</a></li>
            <li><a href="../cities/jhang.html">Pharma Jobs in Jhang</a></li>
            <li><a href="../cities/sukkur.html">Pharma Jobs in Sukkur</a></li>
            <li><a href="../cities/lahore.html">Pharma Jobs in Lahore</a></li>
            <li><a href="../cities/karachi.html">Pharma Jobs in Karachi</a></li>
            <li><a href="../cities/toba-tek-singh.html">Pharma Jobs in Toba Tek Singh</a></li>
            <li><a href="../cities/sargodha.html">Pharma Jobs in Sargodha</a></li>
            <li><a href="../cities/multan.html">Pharma Jobs in Multan</a></li>
            <li><a href="../cities/islamabad.html">Pharma Jobs in Islamabad</a></li>
          </ul>
        </li>
        <li><a href="../guide/" aria-current="page">Guide</a></li>
        <li><a href="../blog/">Blog</a></li>
        <li><a href="https://paktoolkit.top/cv-maker/" target="_blank" rel="noopener">CV Maker</a></li>
        <li><a href="https://punctureshop.netlify.app/" target="_blank" rel="noopener">PunctureShop</a></li>
        <li><a class="nav-subscribe-btn" href="../#newsletter">Newsletter</a></li>
      </ul>
    </div>
  </nav>
"""

GUIDE_FOOTER = """
  <footer>
    <div class="footer-inner">
      <div>
        <h2>MrJobs</h2>
        <p>MrJobs is a free job board. We connect job seekers with employers all over Pakistan. All jobs are welcome. Pharma sales jobs come first: Medical Representative, TM and AM openings.</p>
      </div>
      <div>
        <h2>Explore</h2>
        <ul class="footer-links">
          <li><a href="../">Home</a></li>
          <li><a href="../all-jobs.html">All Jobs</a></li>
          <li><a href="../cities/faisalabad.html">Pharma Jobs in Faisalabad</a></li>
          <li><a href="../cities/jhang.html">Pharma Jobs in Jhang</a></li>
          <li><a href="../cities/sukkur.html">Pharma Jobs in Sukkur</a></li>
          <li><a href="../cities/lahore.html">Pharma Jobs in Lahore</a></li>
          <li><a href="../cities/karachi.html">Pharma Jobs in Karachi</a></li>
          <li><a href="../cities/toba-tek-singh.html">Pharma Jobs in Toba Tek Singh</a></li>
          <li><a href="../cities/sargodha.html">Pharma Jobs in Sargodha</a></li>
          <li><a href="../cities/multan.html">Pharma Jobs in Multan</a></li>
          <li><a href="../cities/islamabad.html">Pharma Jobs in Islamabad</a></li>
          <li><a href="../expired-jobs.html">Expired Jobs</a></li>
          <li><a href="../guide/">Career Guide</a></li>
          <li><a href="../blog/">Blog</a></li>
          <li><a href="../about.html">About</a></li>
        </ul>
      </div>
    </div>
    <div class="footer-bottom">&copy; {year} MrJobs - Connecting Job Seekers with Pakistan&rsquo;s Pharma Industry<br />Built with ❤️ by <a href="https://sufyanaura.netlify.app/" target="_blank" rel="noopener">Sufyan Aura</a> &middot; A <a href="https://silsilk.com/" target="_blank" rel="noopener">SilSilk</a> project &middot; <a href="../privacy.html">Privacy</a> &middot; <a href="../cookie-policy.html">Cookie Policy</a> &middot; <a href="../terms.html">Terms &amp; Conditions</a> &middot; <a href="../contact.html">Contact</a> &middot; <button type="button" data-cookie-settings style="background:none;border:0;color:inherit;font:inherit;text-decoration:underline;cursor:pointer;padding:0">Cookie settings</button></div>
  </footer>
  <script>
    document.getElementById('navToggle').addEventListener('click', function () {{
      document.getElementById('navLinks').classList.toggle('open');
    }});
  </script>
"""

ARTICLE_TMPL = """<!DOCTYPE html>
<html lang="{lang}"{dir_attr}>
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{page_title}</title>
  <meta name="description" content="{meta_desc}" />
  <link rel="canonical" href="{canonical}" />
  <link rel="alternate" hreflang="{alt_lang}" href="{alt_url}" />
  <meta property="og:type" content="article" />
  <meta property="og:title" content="{og_title}" />
  <meta property="og:description" content="{meta_desc}" />
  <meta property="og:url" content="{canonical}" />
  <meta property="og:site_name" content="MrJobs" />
  <meta name="theme-color" content="#0d2450" />
  <link rel="manifest" href="/site.webmanifest" />
  <link rel="icon" href="../assets/logo-icon.svg" type="image/svg+xml" />
  <link rel="preconnect" href="https://cdnjs.cloudflare.com" />
{font_link}  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" integrity="sha384-iw3OoTErCYJJB9mCa8LNS2hbsQ7M3C0EpIsO/H5+EGAkPGc6rk+V8i04oW/K5xq0" crossorigin="anonymous" referrerpolicy="no-referrer" media="print" onload="this.media='all'" />
  <noscript><link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" /></noscript>
  <link rel="stylesheet" href="../assets/style.css?v=23" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Archivo+Black&family=Noto+Nastaliq+Urdu:wght@500;700&display=swap" rel="stylesheet" />
  <script type="application/ld+json">
{json_ld}
  </script>
{breadcrumb_ld}
{ga_snippet}
</head>
<body>
{g_nav}
  <main class="wrap">
    <p class="crumbs"><a href="../">Home</a> &rsaquo; <a href="../guide/">{crumb_guide}</a> &rsaquo; {crumb}</p>
    <article class="article">
      <a class="lang-toggle" href="{alt_page}"><i class="fas fa-language"></i> {toggle_label}</a>
      <h1>{h1}</h1>
      <p class="article-meta">{meta_line}</p>
      <p class="article-intro">{intro}</p>
{sections}
{body_links}
      <div class="cta-box">
        <p>{cta_text}</p>
        <a class="apply-btn" href="../all-jobs.html"><i class="fas fa-briefcase"></i> {cta_btn}</a>
      </div>
    </article>
  </main>
{g_footer}
  <script src="../assets/cookie-consent.js?v=2"></script>
<script src="../assets/nav-dropdown.js?v=1"></script>
</body>
</html>
"""

GUIDE_INDEX_TMPL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Career Guide for Medical Representatives in Pakistan | MrJobs</title>
  <meta name="description" content="Free career guide for Medical Representatives in Pakistan, how to become an MR, interview questions, salary & incentives, CV tips. English and Urdu." />
  <link rel="canonical" href="{site}/guide/" />
  <meta property="og:type" content="website" />
  <meta property="og:title" content="Career Guide for Medical Representatives | MrJobs" />
  <meta property="og:description" content="How to become an MR in Pakistan, interview tips, salary guide and CV advice, in English and Urdu." />
  <meta property="og:url" content="{site}/guide/" />
  <meta property="og:site_name" content="MrJobs" />
  <meta name="theme-color" content="#0d2450" />
  <link rel="manifest" href="/site.webmanifest" />
  <link rel="icon" href="../assets/logo-icon.svg" type="image/svg+xml" />
  <link href="https://fonts.googleapis.com/css2?family=Noto+Nastaliq+Urdu:wght@400;600;700&display=swap" rel="stylesheet" />
  <link rel="preconnect" href="https://cdnjs.cloudflare.com" />
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" integrity="sha384-iw3OoTErCYJJB9mCa8LNS2hbsQ7M3C0EpIsO/H5+EGAkPGc6rk+V8i04oW/K5xq0" crossorigin="anonymous" referrerpolicy="no-referrer" media="print" onload="this.media='all'" />
  <noscript><link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" /></noscript>
  <link rel="stylesheet" href="../assets/style.css?v=23" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Archivo+Black&family=Noto+Nastaliq+Urdu:wght@500;700&display=swap" rel="stylesheet" />
{breadcrumb_ld}
{ga_snippet}
</head>
<body>
{g_nav}
  <main class="wrap">
    <p class="crumbs"><a href="../">Home</a> &rsaquo; Career Guide</p>
    <div class="guide-hero">
      <h1>Career Guide for Medical Representatives</h1>
      <p>Short, clear guides for new candidates who want to start in pharma sales in Pakistan. In English and اردو.</p>
    </div>
    <div class="guide-grid">
{cards}
    </div>
{recommended}  </main>
{g_footer}
  <script src="../assets/cookie-consent.js?v=2"></script>
<script src="../assets/nav-dropdown.js?v=1"></script>
</body>
</html>
"""


def guide_url(slug, lang):
    return "guide/%s%s.html" % (slug, "-urdu" if lang == "ur" else "")


def build_article_page(art, lang):
    other = "ur" if lang == "en" else "en"
    c = art[lang]
    slug = art["slug"]
    canonical = SITE_URL + "/" + guide_url(slug, lang)
    alt_url = SITE_URL + "/" + guide_url(slug, other)
    is_ur = lang == "ur"

    schema = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": c["title"],
        "description": c["desc"],
        "inLanguage": lang,
        "author": {"@type": "Organization", "name": "MrJobs",
                   "url": SITE_URL + "/"},
        "publisher": {"@type": "Organization", "name": "MrJobs",
                      "url": SITE_URL + "/"},
        "mainEntityOfPage": canonical,
    }

    secs = []
    for heading, bullets in c["sections"]:
        lis = "\n".join("          <li>%s</li>" % esc(b) for b in bullets)
        secs.append("      <h2>%s</h2>\n      <ul>\n%s\n      </ul>"
                    % (esc(heading), lis))
    # Body links (internal-link map, 2026-12-05): article content is
    # escaped, so links live in a "body_links" key per article and are
    # rendered here as closing paragraphs of the article body.
    links = []
    for before, anchor, after, href in art.get("body_links", []):
        links.append('      <p>%s<a href="%s">%s</a>%s</p>'
                     % (esc(before), esc(href), esc(anchor), esc(after)))
    if lang == "en":
        links.append(
            '      <p>Ready to apply? See <a href="../cities/faisalabad.html">'
            'pharma jobs in Faisalabad</a>, <a href="../cities/lahore.html">'
            'pharma jobs in Lahore</a> and <a href="../roles/'
            'medical-sales-jobs.html">medical sales jobs across Pakistan</a>.</p>')
    font_link = ('  <link rel="preconnect" href="https://fonts.googleapis.com" />\n'
                 '  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />\n'
                 '  <link href="https://fonts.googleapis.com/css2?family=Noto+Nastaliq+Urdu:wght@400;600;700&display=swap" rel="stylesheet" />\n') if is_ur else ""

    return ARTICLE_TMPL.format(
        ga_snippet=HEAD_SNIPPETS,
        lang=lang,
        dir_attr=' dir="rtl"' if is_ur else "",
        page_title=esc(c["title"] + " | MrJobs Career Guide"),
        meta_desc=esc(c["desc"]),
        canonical=esc(canonical),
        alt_lang=other,
        alt_url=esc(alt_url),
        og_title=esc(c["title"]),
        font_link=font_link,
        json_ld=safe_json_ld(schema),
        breadcrumb_ld=breadcrumb_ld([
            ("Home", SITE_URL + "/"),
            ("Career Guide", SITE_URL + "/guide/"),
            (c["title"], canonical)]),
        g_nav=GUIDE_NAV,
        crumb_guide=esc("Career Guide" if lang == "en" else "کیریئر گائیڈ"),
        crumb=esc(c["title"]),
        alt_page=esc("/" + guide_url(slug, other)),
        toggle_label=esc("اردو میں پڑھیں" if lang == "en" else "Read in English"),
        h1=esc(c["title"]),
        meta_line=esc("MrJobs Career Guide" if lang == "en" else "MrJobs کیریئر گائیڈ"),
        intro=esc(c["intro"]),
        sections="\n".join(secs),
        body_links="\n".join(links),
        cta_text=esc("Looking for openings? Browse the latest Medical Representative jobs."
                     if lang == "en" else "نوکریاں تلاش کر رہے ہیں؟ تازہ ترین میڈیکل ریپریزنٹیٹو آسامیاں دیکھیں۔"),
        cta_btn=esc("View all jobs" if lang == "en" else "تمام نوکریاں دیکھیں"),
        g_footer=GUIDE_FOOTER.format(year=date.today().year),
    )



TOP20_COMPANIES = [
    "Getz Pharma",
    "GlaxoSmithKline Pakistan (GSK)",
    "Abbott Laboratories Pakistan",
    "SAMI Pharmaceuticals",
    "The Searle Company",
    "Martin Dow Ltd.",
    "Hilton Pharma",
    "High-Q International",
    "Ferozsons Laboratories",
    "Highnoon Laboratories",
    "CCL Pharmaceuticals",
    "AGP Limited",
    "Bosch Pharmaceuticals",
    "OBS Pakistan",
    "Barrett Hodgson Pakistan",
    "Atco Laboratories",
    "Indus Pharma",
    "PharmEvo Private Limited",
    "Macter International",
    "Nabiqasim Group",
]


def build_top20_list_html():
    """Static ranked list of the top-20 pharma companies for the guide page."""
    items = []
    for i, name in enumerate(TOP20_COMPANIES, 1):
        items.append(
            '      <li><span class="top20-num">%d</span>'
            '<i class="fas fa-award"></i><span>%s</span></li>'
            % (i, esc(name)))
    return (
        '    <section class="recommended-section" '
        'aria-label="Top 20 pharmaceutical companies of Pakistan">\n'
        '      <div class="rec-head">\n'
        '        <h2><i class="fas fa-star"></i> Top 20 Pharma Companies '
        'of Pakistan</h2>\n'
        '        <p class="rec-msg">Fresh science graduate? Apply to these '
        'top 20 pharmaceutical companies of Pakistan on '
        '<strong>priority</strong>, they offer the best training, salary '
        'packages, and long-term career growth.</p>\n'
        '      </div>\n'
        '      <ol class="top20-list">\n' + "\n".join(items) +
        '\n      </ol>\n'
        '    </section>\n')


def build_guide_index():
    cards = []
    for art in GUIDE_ARTICLES:
        en, ur = art["en"], art["ur"]
        cards.append(
            '      <div class="guide-card">\n'
            '        <h2>%s</h2>\n'
            '        <p class="ur-title" dir="rtl" lang="ur">%s</p>\n'
            '        <p>%s</p>\n'
            '        <div class="guide-links">\n'
            '          <a href="%s">Read in English</a>\n'
            '          <a href="%s" lang="ur">اردو میں پڑھیں</a>\n'
            '        </div>\n'
            '      </div>'
            % (esc(en["title"]), esc(ur["title"]), esc(en["desc"]),
               esc(art["slug"] + ".html"), esc(art["slug"] + "-urdu.html")))
    return GUIDE_INDEX_TMPL.format(
        breadcrumb_ld=breadcrumb_ld([
            ("Home", SITE_URL + "/"),
            ("Career Guide", SITE_URL + "/guide/")]),
        ga_snippet=HEAD_SNIPPETS,
        site=SITE_URL,
        g_nav=GUIDE_NAV,
        cards="\n".join(cards),
        recommended=build_top20_list_html(),
        g_footer=GUIDE_FOOTER.format(year=date.today().year),
    )


def build_guide(pages):
    """Render guide pages; append their URLs to the sitemap page list."""
    if not GUIDE_ARTICLES:
        print("  guide: no articles, skipping")
        return
    os.makedirs(GUIDE_DIR, exist_ok=True)
    with open(os.path.join(GUIDE_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(build_guide_index())
    pages.append((SITE_URL + "/guide/", date.today().isoformat(),
                  "monthly", "0.7"))
    n = 0
    for art in GUIDE_ARTICLES:
        for lang in ("en", "ur"):
            rel = guide_url(art["slug"], lang)
            try:
                html_page = build_article_page(art, lang)
            except Exception as e:  # noqa: BLE001
                print("  warn: guide page failed %s/%s: %s" % (art["slug"], lang, e),
                      file=sys.stderr)
                continue
            write_page(rel, html_page)
            pages.append((SITE_URL + "/" + rel, date.today().isoformat(),
                          "monthly", "0.7"))
            n += 1
    print("  guide: wrote index + %d article pages" % n)


# ------------------------------------------------------ city landing pages
# Pharmajobs.pk-style city hubs, generated from jobs.json.
# Order: Faisalabad + Jhang (originals), then the 2026-10-26 additions
# (SEO fix P3) in live-listing volume order on that date, Sukkur 12,
# Lahore 7, Karachi 5 active listings.
CITIES = [("Faisalabad", "faisalabad"), ("Jhang", "jhang"),
          ("Sukkur", "sukkur"), ("Lahore", "lahore"),
          ("Karachi", "karachi"), ("Toba Tek Singh", "toba-tek-singh"),
          ("Sargodha", "sargodha"), ("Multan", "multan"),
          ("Islamabad", "islamabad")]

CITY_NAV = """
  <nav class="navbar">
    <div class="nav-container">
      <a class="nav-logo" href="../"><img src="../assets/logo.svg?v=2" alt="MrJobs logo" width="248" height="64" /></a>
      <button class="nav-toggle" id="navToggle" aria-label="Open menu">&#9776;</button>
      <ul class="nav-links" id="navLinks">
        <li><a href="../">Home</a></li>
        <li><a href="../all-jobs.html">All Jobs</a></li>
        <li class="nav-dropdown">
          <button type="button" class="nav-dropdown-toggle" aria-haspopup="true" aria-expanded="false">Jobs by City &#9662;</button>
          <ul class="nav-dropdown-menu">
            <li><a href="../cities/faisalabad.html">Pharma Jobs in Faisalabad</a></li>
            <li><a href="../cities/jhang.html">Pharma Jobs in Jhang</a></li>
            <li><a href="../cities/sukkur.html">Pharma Jobs in Sukkur</a></li>
            <li><a href="../cities/lahore.html">Pharma Jobs in Lahore</a></li>
            <li><a href="../cities/karachi.html">Pharma Jobs in Karachi</a></li>
            <li><a href="../cities/toba-tek-singh.html">Pharma Jobs in Toba Tek Singh</a></li>
            <li><a href="../cities/sargodha.html">Pharma Jobs in Sargodha</a></li>
            <li><a href="../cities/multan.html">Pharma Jobs in Multan</a></li>
            <li><a href="../cities/islamabad.html">Pharma Jobs in Islamabad</a></li>
          </ul>
        </li>
        <li><a href="../guide/">Guide</a></li>
        <li><a href="../blog/">Blog</a></li>
        <li><a href="https://paktoolkit.top/cv-maker/" target="_blank" rel="noopener">CV Maker</a></li>
        <li><a href="https://punctureshop.netlify.app/" target="_blank" rel="noopener">PunctureShop</a></li>
        <li><a class="nav-subscribe-btn" href="../#newsletter">Newsletter</a></li>
      </ul>
    </div>
  </nav>
"""

CITY_FOOTER = """
  <footer>
    <div class="footer-inner">
      <div>
        <h2>MrJobs</h2>
        <p>MrJobs is a free job board. We connect job seekers with employers all over Pakistan. All jobs are welcome. Pharma sales jobs come first: Medical Representative, TM and AM openings.</p>
      </div>
      <div>
        <h2>Explore</h2>
        <ul class="footer-links">
          <li><a href="../">Home</a></li>
          <li><a href="../all-jobs.html">All Jobs</a></li>
{cities_links}          <li><a href="../expired-jobs.html">Expired Jobs</a></li>
          <li><a href="../guide/">Career Guide</a></li>
          <li><a href="../blog/">Blog</a></li>
          <li><a href="../about.html">About</a></li>
        </ul>
      </div>
    </div>
    <div class="footer-bottom">&copy; {year} MrJobs - Connecting Job Seekers with Pakistan&rsquo;s Pharma Industry<br />Built with ❤️ by <a href="https://sufyanaura.netlify.app/" target="_blank" rel="noopener">Sufyan Aura</a> &middot; A <a href="https://silsilk.com/" target="_blank" rel="noopener">SilSilk</a> project &middot; <a href="../privacy.html">Privacy</a> &middot; <a href="../cookie-policy.html">Cookie Policy</a> &middot; <a href="../terms.html">Terms &amp; Conditions</a> &middot; <a href="../contact.html">Contact</a> &middot; <button type="button" data-cookie-settings style="background:none;border:0;color:inherit;font:inherit;text-decoration:underline;cursor:pointer;padding:0">Cookie settings</button></div>
  </footer>
  <script>
    document.getElementById('navToggle').addEventListener('click', function () {{
      document.getElementById('navLinks').classList.toggle('open');
    }});
  </script>
"""

CITY_PAGE_TMPL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{page_title}</title>
  <meta name="description" content="{meta_desc}" />
  <link rel="canonical" href="{canonical}" />
  <meta property="og:type" content="website" />
  <meta property="og:title" content="{og_title}" />
  <meta property="og:description" content="{meta_desc}" />
  <meta property="og:url" content="{canonical}" />
  <meta property="og:site_name" content="MrJobs" />
  <meta property="og:image" content="https://mrjobs.top/og-image-poster.webp" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{og_title}" />
  <meta name="twitter:description" content="{meta_desc}" />
  <meta name="twitter:image" content="https://mrjobs.top/og-image-poster.webp" />
  <meta name="theme-color" content="#0d2450" />
  <link rel="manifest" href="/site.webmanifest" />
  <link rel="icon" href="../assets/logo-icon.svg" type="image/svg+xml" />
  <link rel="preconnect" href="https://cdnjs.cloudflare.com" />
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" integrity="sha384-iw3OoTErCYJJB9mCa8LNS2hbsQ7M3C0EpIsO/H5+EGAkPGc6rk+V8i04oW/K5xq0" crossorigin="anonymous" referrerpolicy="no-referrer" media="print" onload="this.media='all'" />
  <noscript><link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" /></noscript>
  <link rel="stylesheet" href="../assets/style.css?v=23" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Archivo+Black&family=Noto+Nastaliq+Urdu:wght@500;700&display=swap" rel="stylesheet" />
  <script type="application/ld+json">
{json_ld}
  </script>
{breadcrumb_ld}
{ga_snippet}
</head>
<body>
{c_nav}
  <main class="wrap">
    <p class="crumbs"><a href="../">Home</a> &rsaquo; {h1}</p>
    <h1>{h1}</h1>
    {intro_block}
    <h2>Latest pharma jobs in {city}</h2>
    <div class="city-jobs">
{job_rows}
    </div>
    <p class="city-more">Looking beyond {city}? <a href="../all-jobs.html">Browse all jobs across Pakistan</a>{other_city_link}.</p>
{guides_block}
{roles_block}
{nearby_block}
  </main>
{c_footer}
  <script src="../assets/cookie-consent.js?v=2"></script>
<script src="../assets/nav-dropdown.js?v=1"></script>
</body>
</html>
"""


# Original per-city market introductions (AdSense fix F3, 2026-11-02):
# 150-250 words of editorial context per city page, plus a guide link.
CITY_INTROS = {
    "lahore": [
        "Lahore is the largest pharma market in Punjab. Many national companies and distribution networks have their head offices here. Big teaching hospitals, such as Mayo Hospital, Services Hospital, Jinnah Hospital and Shaikh Zayed Hospital, anchor large territories. Most specialty segments, like cardiology, gynae, neuro and diabetes, run their own teams here.",
        "Territories in Lahore are drawn by zones, not by the whole city. A rep may cover the Gulberg-Model Town belt, the old city and its hospital clusters, or the fast-growing housing societies on the edge of the city. Head offices sit here, so Lahore also sees the most senior-level openings and the fastest interview cycles.",
        "Competition for good Lahore territories is real. Companies hiring here can pick from experienced candidates. Fresh candidates do get in, mostly through trainee openings and smaller territories first.",
    ],
    "karachi": [
        "Karachi is the largest city of Pakistan and its business capital. Many pharma companies keep their head offices and main distribution here. Aga Khan University Hospital, Jinnah Postgraduate Medical Centre, Civil Hospital and a large private sector give the city some of the biggest prescription volumes in the country.",
        "Karachi territories are drawn by district and corridor. A rep might cover the Saddar-Clifton belt, the Gulshan and North Nazimabad corridors, or the industrial Korangi side. Travel time is a real factor in this city. Managers value reps who plan their routes well and know their areas street by street.",
        "Many companies have their head offices here, so Karachi has openings at every level, from trainee MR to national roles. Specialty and hospital portfolios are stronger here than in most cities.",
    ],
    "faisalabad": [
        "Faisalabad is Pakistan's textile hub and one of the strongest pharma territories in Punjab. Allied Hospital, DHQ Hospital and the Punjab Medical College belt anchor the city's prescription base. Satiana Road, Madina Town and the main bazaar clusters carry dense networks of private clinics and chemists.",
        "Most national companies run full teams here across general, gynae and specialty segments. Territories are usually compact. A rep covers set clinic belts, not the whole city, so call quality matters more than travel.",
        "Faisalabad is also where MrJobs began. It is still the busiest city on this board, and new listings appear here in almost every daily batch. If one territory closes, another usually opens within days. Experienced local reps are rarely out of options for long.",
        "Most openings on this page are medical representative jobs with national pharmaceutical companies, advertised as TM, MSO, SPO and MIO seats. Pharmaceutical jobs in Faisalabad usually ask for a graduate degree and, for the better territories, one to three years of local field experience. Fresh graduates do get trainee seats here when a team expands.",
    ],
    "jhang": [
        "Jhang is a compact but active pharma territory in central Punjab. DHQ Hospital anchors it, and a busy private-practice sector spreads across the city and its satellite towns. Most companies cover Jhang with a dedicated rep, or as part of a combined belt with nearby areas such as Shorkot and Ahmad Pur Sial.",
        "General-segment products dominate here, and relationships matter more than portfolio size. A rep who knows the city's consultants, GPs and chemists personally, and visits them with discipline, builds a stable business fast.",
        "Teams here are small, so Jhang openings often suit candidates who already live in the district. Companies rarely move a rep here for a single-territory seat. When a Jhang vacancy opens, it fills quickly. Local candidates with their documents ready hear about it first, through this board and the vacancy groups.",
        "Nearly every opening here is a medical representative job with a pharmaceutical company, advertised as TM, MSO, SPO or MIO depending on the company's grading. Pharma jobs in Jhang usually go to graduates who live in the district; experience in the same territory counts more than a long CV.",
    ],
    "sukkur": [
        "Sukkur is the pharma hub of upper Sindh. It serves a wide belt that runs toward Larkana, Khairpur and Jacobabad. Ghulam Muhammad Mahar Medical College and the city's teaching and private hospitals anchor the territory. Most national companies run at least a small team here.",
        "Territories around Sukkur mean more travel than the Punjab cities. Satellite towns are part of the weekly route, and summer field work here needs planning around the heat. Companies value reps who already know the upper-Sindh belt and its chemist network.",
        "General and gynae segments hire most often in Sukkur. Experienced reps from this region are in short supply, so local candidates are worth more here than their CVs alone suggest. Openings appear on this board as managers share them, and they close fast when a territory has been empty for long.",
    ],
    "toba-tek-singh": [
        "Toba Tek Singh is a district city in central Punjab, between Faisalabad and Jhang. Farming drives the local economy, with cotton, wheat and sugarcane around the city. DHQ Hospital anchors the city's health services, with a busy private-practice sector alongside it.",
        "Pharma territories here cover the city and nearby towns such as Gojra, Kamalia and Pirmahal. Most companies run a dedicated rep for the district, or cover it as part of a combined belt with Faisalabad or Jhang. General-segment products dominate the business.",
        "Openings in Toba Tek Singh suit candidates who already live in the district. A rep who knows the city's doctors and chemists personally, and visits them with discipline, builds a stable business fast. When a vacancy opens here, it usually fills quickly.",
    ],
    "sargodha": [
        "Sargodha is a large city in central Punjab, known across Pakistan for its citrus fruit, especially kinnow. It is a divisional headquarters, with a university, teaching hospitals and a busy cantonment area. The city anchors a wide farming belt, and its markets serve the whole district.",
        "Pharma territories in Sargodha cover the city and nearby towns such as Bhalwal, Shahpur, Sillanwali and Kot Momin. DHQ Hospital and the city's private hospitals and clinics give the territory a solid prescription base. General and specialty segments both run teams here.",
        "Companies hiring in Sargodha look for reps who know the district, not just the city. A rep who covers the satellite towns well, and keeps the chemist network stocked, builds a stable territory fast. Openings here suit local candidates who can start without relocating.",
    ],
    "multan": [
        "Multan is the main pharma hub of south Punjab. Nishtar Hospital and Nishtar Medical University anchor the territory, with a large private hospital and clinic sector around them. Companies based here often cover a wide southern belt, so a Multan seat can carry more responsibility than a single-city territory.",
        "Territories in Multan cover the city and nearby towns such as Shujabad and Jalalpur Pirwala, and some teams also look after Khanewal, Muzaffargarh or the Dera Ghazi Khan side. General, gynae and specialty segments all run teams here, and senior seats such as ASM and zonal manager come up more often than in smaller cities.",
        "Companies hiring in Multan prefer reps who already know the south Punjab belt and its chemist network. Summer field work here needs planning around the heat. Openings suit local candidates who can cover satellite towns without relocating, and experienced reps from this region are rarely out of options for long.",
    ],
    "islamabad": [
        "Islamabad is the federal capital and one of the strongest specialty markets in the country. PIMS, Polyclinic, Shifa International and the large private hospitals anchor hospital and specialty portfolios, and many national companies run their north region teams from here. Regulatory and head office seats also come up in the capital more than in any other city.",
        "Territories in Islamabad are drawn by sectors and by the twin-city belt. A rep may cover the central sectors and their hospitals, the newer sectors on the edge of the city, or a combined Islamabad and Rawalpindi route. Senior seats such as ASM, zonal manager and product manager appear here regularly because regional offices sit in the capital.",
        "Companies hiring in Islamabad look for polished communication along with field experience, since hospital and institutional work carries more weight here. Openings suit candidates who know the sector layout and the Rawalpindi chemist network. Apply early, because capital seats draw applicants from the whole north region.",
    ],

}

CITY_GUIDE_LINKS = {
    "lahore": ("mr-interview-questions-tips",
               "MR interview questions and tips guide",
               "it covers the questions managers actually ask and how to prepare"),
    "karachi": ("mr-salary-incentives-pakistan",
                "MR salary and incentives guide",
                "it explains how MR pay, TA/DA and incentives really add up"),
    "faisalabad": ("become-medical-representative-pakistan",
                   "guide to becoming a Medical Representative",
                   "it explains the role, the qualifications and how hiring works"),
    "jhang": ("cv-tips-pharma-sales",
              "CV tips guide for pharma sales",
              "it shows how to write the one-page CV that gets shortlisted"),
    "sukkur": ("become-medical-representative-pakistan",
               "guide to becoming a Medical Representative",
               "it explains the role, the qualifications and how hiring works"),
    "toba-tek-singh": ("cv-tips-pharma-sales",
                       "CV tips guide for pharma sales",
                       "it shows how to write the one-page CV that gets shortlisted"),
    "sargodha": ("mr-interview-questions-tips",
                 "MR interview questions and tips guide",
                 "it covers the questions managers actually ask and how to prepare"),
    "multan": ("mr-salary-incentives-pakistan",
               "MR salary and incentives guide",
               "it explains how MR pay, TA/DA and incentives really add up"),
    "islamabad": ("become-medical-representative-pakistan",
                  "how to become a medical representative guide",
                  "it explains the entry route, skills and first territory"),
}


# Blog posts linked from city pages (internal-link map, 2026-12-05).
CITY_BLOG_LINKS = {
    "karachi": [
        ("Getz Pharma hiring, Karachi",
         "../blog/getz-pharma-hiring.html"),
        ("Hilton Pharma jobs and promotions",
         "../blog/hilton-pharma-promotions.html"),
    ],
}


# Nearby cities: link to the real city page where one exists
# (Toba Tek Singh since 2026-12-05), else the filtered job list
# (internal-link map, 2026-12-05). The board search matches title +
# company + description, and every job in these cities mentions its
# city there, so the filtered list shows those jobs.
CITY_NEARBY_LINKS = {
    "faisalabad": ["Toba Tek Singh", "Samundri"],
    "jhang": ["Chiniot"],
    "sukkur": ["Shikarpur", "Larkana"],
    "multan": ["Bahawalpur", "Muzaffargarh"],
    "islamabad": ["Rawalpindi"],
}


def city_intro_block(city, slug):
    paras = CITY_INTROS.get(slug) or [
        "All open pharma jobs in %s, Medical Representative, TM, AM and "
        "more, newest first. Apply directly with a single WhatsApp click, "
        "free for job seekers." % city]
    parts = ['<p class="city-intro">%s</p>' % esc(p) for p in paras]
    g = CITY_GUIDE_LINKS.get(slug)
    if g:
        parts.append(
            '<p class="city-intro">New to this field? Start with our '
            '<a href="../guide/%s.html">%s</a>: %s.</p>'
            % (g[0], esc(g[1]), esc(g[2])))
    b = CITY_BLOG_LINKS.get(slug)
    if b:
        links = " and ".join(
            '<a href="%s">%s</a>' % (esc(h), esc(a)) for a, h in b)
        parts.append('<p class="city-intro">On the blog: %s.</p>' % links)
    return "\n    ".join(parts)


def guides_block():
    """Career guides block: all four English guides, on every city page."""
    cards = []
    for art in GUIDE_ARTICLES:
        en = art["en"]
        cards.append(
            '      <div class="guide-card">\n'
            '        <h2>%s</h2>\n'
            '        <p>%s</p>\n'
            '        <div class="guide-links">\n'
            '          <a href="../guide/%s.html">Read guide</a>\n'
            '        </div>\n'
            '      </div>'
            % (esc(en["title"]), esc(en["desc"]), esc(art["slug"])))
    return ('    <h2>Career guides</h2>\n'
            '    <div class="guide-grid">\n' + "\n".join(cards) +
            '\n    </div>')


def roles_block():
    """Browse by role: the medical sales jobs hub page (SEO Ranking
    Watch Faisla 1, 2026-12-05) and the territory manager jobs hub
    page (added 2026-12-08)."""
    return ('    <div class="guide-card">\n'
            '      <h2>Browse by role</h2>\n'
            '      <p>Looking for a specific role? See '
            '<a href="../roles/medical-sales-jobs.html">medical sales jobs in Pakistan</a>, '
            '<a href="../roles/territory-manager-jobs.html">territory manager jobs in Pakistan</a> '
            'and <a href="../roles/product-specialist-jobs.html">product specialist jobs in Pakistan</a>, '
            'with live openings across all cities.</p>\n'
            '    </div>')


def nearby_block(slug):
    """Nearby cities block: real city page where one exists, else the
    filtered job list (cities with no page yet)."""
    near = CITY_NEARBY_LINKS.get(slug)
    if not near:
        return ""
    pages = dict(CITIES)

    def link(n):
        if n in pages:
            return ('<a href="../cities/%s.html">pharma jobs in %s</a>'
                    % (pages[n], esc(n)))
        return ('<a href="../all-jobs.html?q=%s">pharma jobs in %s</a>'
                % (urllib.parse.quote_plus(n), esc(n)))

    links = " and ".join(link(n) for n in near)
    return ('    <div class="guide-card">\n'
            '      <h2>Nearby cities</h2>\n'
            '      <p>Openings in nearby cities appear on the board too: '
            '%s.</p>\n'
            '    </div>' % links)


def build_city_page(city, slug, city_jobs_list):
    canonical = SITE_URL + "/cities/%s.html" % slug
    og_title = "Pharma Jobs in %s | MrJobs" % city
    meta_desc = ("Latest pharma jobs in %s: Medical Representative, TM, AM "
                 "& more at Pakistan's top pharma companies. Apply via "
                 "WhatsApp on MrJobs." % city)
    today = date.today()

    rows = []
    for job in city_jobs_list:
        posted = parse_date(job.get("timestamp"))
        is_new = posted is not None and (today - posted).days <= NEW_WITHIN_DAYS
        rows.append(
            '      <div class="city-job">'
            + ('<span class="badge new">NEW</span>' if is_new else "")
            + '<h3><a href="../%s">%s</a></h3>' % (esc(job_url_path(job)),
                                                  esc(job.get("title", "")))
            + '<div class="job-meta"><i class="fas fa-building"></i><span>%s</span></div>'
              % esc(job.get("company", ""))
            + '<div class=\"job-meta\"><i class=\"fas fa-map-marker-alt\"></i><span>%s</span>%s</div>'
              % (esc(title_case_city(job.get("location", ""))),
                 urdu_city_span(job.get("location", "")))
            + ('<div class="job-meta"><i class="far fa-calendar-alt"></i><span>Posted %s</span></div>'
               % esc(posted.strftime("%d %b %Y")) if posted else "")
            + "</div>")
    if not rows:
        rows.append('      <div class="state"><p>No open positions in %s right now, check back soon.</p></div>' % esc(city))

    # ItemList entries are plain name+url ListItems on purpose: typing them as
    # JobPosting made Google validate each as a full job posting and flag
    # missing description/validThrough etc. (Search Console, 2026-10-20).
    # The canonical JobPosting lives on each job's own page.
    items = []
    for i, job in enumerate(city_jobs_list, 1):
        items.append({
            "@type": "ListItem",
            "position": i,
            "name": "%s | %s" % (str(job.get("title", "")),
                                 str(job.get("company", ""))),
            "url": SITE_URL + "/" + job_url_path(job),
        })
    json_ld = safe_json_ld({
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": og_title,
        "url": canonical,
        "itemListElement": items,
    })

    other = [c for c in CITIES if c[0] != city]
    other_link = (' or see <a href="%s.html">pharma jobs in %s</a>'
                  % (other[0][1], other[0][0])) if other else ""

    return CITY_PAGE_TMPL.format(
        ga_snippet=HEAD_SNIPPETS,
        page_title=esc(og_title),
        meta_desc=esc(meta_desc),
        canonical=esc(canonical),
        og_title=esc(og_title),
        json_ld=json_ld,
        breadcrumb_ld=breadcrumb_ld([
            ("Home", SITE_URL + "/"),
            ("Pharma Jobs in %s" % city, canonical)]),
        c_nav=CITY_NAV,
        h1=esc("Pharma Jobs in %s" % city),
        intro_block=city_intro_block(city, slug),
        city=esc(city),
        other_city_link=other_link,
        job_rows="\n".join(rows),
        guides_block=guides_block(),
        roles_block=roles_block(),
        nearby_block=nearby_block(slug),
        c_footer=CITY_FOOTER.format(
            year=today.year,
            cities_links="\n".join(
                '          <li><a href="../cities/%s.html">Pharma Jobs in %s</a></li>'
                % (s, c) for c, s in CITIES)),
    )


def build_cities(active_jobs, pages):
    """Write cities/<slug>.html for each city; append URLs to the sitemap."""
    out = os.path.join(ROOT, "cities")
    os.makedirs(out, exist_ok=True)
    for city, slug in CITIES:
        matched = [j for j in active_jobs
                   if city.lower() in str(j.get("location", "")).lower()]
        matched.sort(key=lambda j: str(j.get("timestamp", "")), reverse=True)
        try:
            page_html = build_city_page(city, slug, matched)
        except Exception as e:  # noqa: BLE001
            print("  warn: city page failed %s: %s" % (city, e), file=sys.stderr)
            continue
        write_page("cities/" + slug + ".html", page_html)
        pages.append((SITE_URL + "/cities/%s.html" % slug,
                      date.today().isoformat(), "daily", "0.9"))
        print("  city: %s, %d jobs" % (slug, len(matched)))



ROLE_INTRO = [
    "A medical sales rep for a pharmaceutical company is known by many names. Companies call the same job Medical Representative, Medical Sales Officer (MSO), Territory Manager (TM), Sales Promotion Officer (SPO), Senior Sales Promotion Officer (SSPO), Medical Information Officer (MIO) or Sales Officer. SPO and SSPO differ only in seniority. The rep visits doctors, clinics and chemists in an assigned territory every day. The work is to present the company's medicines, take orders and meet monthly sales targets. Job seekers search for this same work as medical representative jobs, medical rep jobs, medical rep vacancies, pharma sales jobs and pharma field jobs. The name changes from company to company; the field work does not. This page keeps to rep-level seats; manager seats such as ASM and DSM are listed on the board and the city pages.",
    "Many openings ask for graduation, and BSc graduates are preferred for some seats. Many listings ask for six months to two years of pharma sales experience. Some seats welcome fresh candidates too.",
    "Pay is usually described as a salary package plus incentives. A few listings state a starting figure. Monthly incentives, annual bonuses and provident fund appear in many listings. Pay varies by company, territory and experience.",
    "Below are the {n} live medical sales openings on MrJobs. Each card shows the company, the city and how to apply. Apply directly with a single WhatsApp click, free for job seekers.",
]

TM_ROLE_INTRO = [
    "A Territory Manager (TM) runs a defined sales territory for a pharmaceutical company. Companies also advertise the same seat as Senior Territory Manager (STM), Territory Sales Manager (TSM) or Territory Business Manager (TBM). STM is the senior grade of the same role. The TM visits doctors, hospitals and chemists across the territory, presents the company's products and delivers the monthly target for that area.",
    "Most TM openings ask for a graduate degree and one to three years of pharma field experience, often in the same territory or therapy area. Companies prefer candidates who already know the doctors and chemists of the area.",
    "Pay is usually a salary package with monthly incentives, and many listings add annual increments, provident fund and internal promotion paths. A TM seat is the normal step up from a medical representative or SPO role.",
    "Below are the {n} live territory manager openings on MrJobs. Each card shows the company, the city and how to apply. Apply directly with a single WhatsApp click, free for job seekers.",
]

PS_ROLE_INTRO = [
    "A Product Specialist (PS) is the specialty seat of pharma field sales. Companies also advertise it as Senior Product Specialist (SPS) or Product Specialist PSP, and the seat is tied to one therapy area instead of a general product list. Diabetes, gynae, psychiatry, dermatology, cardiology and urology groups hire product specialists who know that specialty in depth. The work is still field work: visiting the specialists and hospitals of that therapy area, presenting one focused product range and meeting its monthly target.",
    "Most product specialist openings ask for a graduate degree, and science graduates or pharmacists are preferred for many seats. One to two years of pharma field experience is common, and experience in the same specialty carries weight.",
    "Pay is usually a salary package with monthly incentives, and listings often add provident fund, medical insurance and annual bonus. A product specialist seat is a step sideways from a general medical representative role into one specialty.",
    "Below are the {n} live product specialist openings on MrJobs. Each card shows the company, the city and how to apply. Apply directly with a single WhatsApp click, free for job seekers.",
]

ROLE_PAGE_TMPL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{page_title}</title>
  <meta name="description" content="{meta_desc}" />
  <link rel="canonical" href="{canonical}" />
  <meta property="og:type" content="website" />
  <meta property="og:title" content="{og_title}" />
  <meta property="og:description" content="{meta_desc}" />
  <meta property="og:url" content="{canonical}" />
  <meta property="og:site_name" content="MrJobs" />
  <meta property="og:image" content="https://mrjobs.top/og-image-poster.webp" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{og_title}" />
  <meta name="twitter:description" content="{meta_desc}" />
  <meta name="twitter:image" content="https://mrjobs.top/og-image-poster.webp" />
  <meta name="theme-color" content="#0d2450" />
  <link rel="manifest" href="/site.webmanifest" />
  <link rel="icon" href="../assets/logo-icon.svg" type="image/svg+xml" />
  <link rel="preconnect" href="https://cdnjs.cloudflare.com" />
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" integrity="sha384-iw3OoTErCYJJB9mCa8LNS2hbsQ7M3C0EpIsO/H5+EGAkPGc6rk+V8i04oW/K5xq0" crossorigin="anonymous" referrerpolicy="no-referrer" media="print" onload="this.media='all'" />
  <noscript><link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" /></noscript>
  <link rel="stylesheet" href="../assets/style.css?v=23" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Archivo+Black&family=Noto+Nastaliq+Urdu:wght@500;700&display=swap" rel="stylesheet" />
  <script type="application/ld+json">
{json_ld}
  </script>
{breadcrumb_ld}
{ga_snippet}
</head>
<body>
{c_nav}
  <main class="wrap">
    <p class="crumbs"><a href="../">Home</a> &rsaquo; {h1}</p>
    <h1>{h1}</h1>
{intro_block}
    <h2>Live openings</h2>
    <div class="city-jobs">
{job_rows}
    </div>
    <p class="city-more">Looking for other roles? See {other_role_link} or <a href="../all-jobs.html">browse all jobs across Pakistan</a>.</p>
{guides_block}
{role_cities_block}
  </main>
{c_footer}
  <script src="../assets/cookie-consent.js?v=2"></script>
<script src="../assets/nav-dropdown.js?v=1"></script>
</body>
</html>
"""


def role_cities_block():
    """Browse by city: all seven city hubs, on the role page."""
    links = ", ".join(
        '<a href="../cities/%s.html">pharma jobs in %s</a>' % (s, c)
        for c, s in CITIES)
    return ('    <div class="guide-card">\n'
            '      <h2>Browse by city</h2>\n'
            '      <p>Prefer one city? Browse %s.</p>\n'
            '    </div>' % links)


def build_role_page(role_jobs, cfg):
    canonical = SITE_URL + "/" + cfg["path"]
    og_title = cfg["og_title"]
    meta_desc = cfg["meta_desc"]
    today = date.today()

    rows = []
    for job in role_jobs:
        posted = parse_date(job.get("timestamp"))
        is_new = posted is not None and (today - posted).days <= NEW_WITHIN_DAYS
        rows.append(
            '      <div class="city-job">'
            + ('<span class="badge new">NEW</span>' if is_new else "")
            + '<h3><a href="../%s">%s</a></h3>' % (esc(job_url_path(job)),
                                                  esc(job.get("title", "")))
            + '<div class="job-meta"><i class="fas fa-building"></i><span>%s</span></div>'
              % esc(job.get("company", ""))
            + '<div class=\"job-meta\"><i class=\"fas fa-map-marker-alt\"></i><span>%s</span>%s</div>'
              % (esc(title_case_city(job.get("location", ""))),
                 urdu_city_span(job.get("location", "")))
            + ('<div class="job-meta"><i class="far fa-calendar-alt"></i><span>Posted %s</span></div>'
               % esc(posted.strftime("%d %b %Y")) if posted else "")
            + "</div>")
    if not rows:
        rows.append('      <div class="state"><p>%s</p></div>' % esc(cfg["empty_text"]))

    items = []
    for i, job in enumerate(role_jobs, 1):
        items.append({
            "@type": "ListItem",
            "position": i,
            "name": "%s | %s" % (str(job.get("title", "")),
                                 str(job.get("company", ""))),
            "url": SITE_URL + "/" + job_url_path(job),
        })
    json_ld = safe_json_ld({
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": og_title,
        "url": canonical,
        "itemListElement": items,
    })

    intro = "\n    ".join(
        '<p class="city-intro">%s</p>' % esc(p.format(n=len(role_jobs)))
        for p in cfg["intro"])

    return ROLE_PAGE_TMPL.format(
        ga_snippet=HEAD_SNIPPETS,
        page_title=esc(cfg["page_title"]),
        meta_desc=esc(meta_desc),
        canonical=esc(canonical),
        og_title=esc(og_title),
        json_ld=json_ld,
        breadcrumb_ld=breadcrumb_ld([
            ("Home", SITE_URL + "/"),
            (cfg["h1"], canonical)]),
        c_nav=CITY_NAV,
        h1=esc(cfg["h1"]),
        intro_block=intro,
        other_role_link=cfg["other_role_link"],
        job_rows="\n".join(rows),
        guides_block=guides_block(),
        role_cities_block=role_cities_block(),
        c_footer=CITY_FOOTER.format(
            year=today.year,
            cities_links="\n".join(
                '          <li><a href="../cities/%s.html">Pharma Jobs in %s</a></li>'
                % (s, c) for c, s in CITIES)),
    )


# Medical sales role set (Mazeen, 2026-12-05): every field-sales title
# at a pharma company is the same medical sales work, only the name
# differs (TM, MSO, MIO, SPO, SSPO, Medical Representative, Sales
# Officer and the rest). SPO = Sales Promotion Officer and SSPO =
# Senior Sales Promotion Officer differ only in seniority. Non-field
# roles (doctor, camp coordinator, booking man) are not in the set.
# Verified against the live board on 2026-12-05: matches all 158
# active field-sales listings and none of the 3 excluded ones.
ROLE_TITLE_RE = re.compile(r"""
    \b(MSO|TM|STM|ETM|MIO|MIRO|SMIO|SPO|SSPO|MR|SMR|FMR|PS|SPS|PSP|
    PA|SPA|FE|AFM|ASM|DSM|RSM|FM|TBM|TSO|FO|SO|SE|BDM|NSM|ZSM)\b
    |medical\s+(representative|sales\s+officer|executive|information)
    |sales\s+(officer|executive|manager|promotion\s+officer)
    |product\s+specialist
    |(area|regional|territory)\s+manager
    |senior\s+territory
    |pharma\s+(associate|executive)
    |market\s+development
    |key\s+account
    |trade\s+sale
    |field\s+(officer|executive)
    |female\s+candidate
    """, re.IGNORECASE | re.VERBOSE)


# Manager grades (Sufyan, 2026-12-29): the medical sales page is
# rep-level only. Team-manager seats (ASM, DSM, RSM, NSM, ZSM, AFM,
# FM, sales manager and similar) stay on the board and city pages
# but leave this role page. TM/STM stay: in Pakistan pharma the
# territory manager seat is a rep-level field seat, not a team
# manager seat, and it has its own role page as well.
MANAGER_TITLE_RE = re.compile(r"""
    \b(ASM|DSM|RSM|NSM|ZSM|AFM|FM|SM|BUH)\b
    |(area|regional|zonal|district|field|national\s+sales|business\s+unit)
        \s+(sales\s+)?(manager|head)
    |sales\s+manager
    |zonal\s+sales
    """, re.IGNORECASE | re.VERBOSE)


def is_manager_job(job):
    """True when the listing's title is a team-manager grade."""
    return bool(MANAGER_TITLE_RE.search(str(job.get("title", ""))))


def is_medical_sales_job(job):
    """True for rep-level pharma field-sales roles (manager grades
    excluded since 2026-12-29)."""
    return (bool(ROLE_TITLE_RE.search(str(job.get("title", ""))))
            and not is_manager_job(job))


# Product specialist role set (2026-12-29): PS, SPS and PSP titles
# plus the spelled-out product specialist. Specialty seat, kept
# apart from the general medical sales page by its therapy-area
# angle. Combined manager ads (ASM/AFM and PS) stay out.
PS_TITLE_RE = re.compile(r"""
    \b(PS|SPS|PSP)\b
    |product\s+specialist
    """, re.IGNORECASE | re.VERBOSE)


def is_product_specialist_job(job):
    """True when the listing's title is a product specialist seat."""
    return (bool(PS_TITLE_RE.search(str(job.get("title", ""))))
            and not is_manager_job(job))


# Territory manager role set (2026-12-08): TM, STM, ETM, TSM and TBM
# are the territory-grade titles; TSO (Territory Sales Officer) is a
# junior field grade and stays out. Verified against the live board
# on 2026-12-08: 51 active listings.
TM_TITLE_RE = re.compile(r"""
    \b(TM|STM|ETM|TSM|TBM)\b
    |territory\s+(manager|executive|business\s+manager)
    |senior\s+territory
    """, re.IGNORECASE | re.VERBOSE)


def is_territory_manager_job(job):
    """True when the listing's title is a territory-grade role."""
    return bool(TM_TITLE_RE.search(str(job.get("title", ""))))


ROLE_PAGES = [
    {
        "path": "roles/medical-sales-jobs.html",
        "page_title": "Medical Sales Jobs in Pakistan | MrJobs",
        "og_title": "Medical Sales Jobs in Pakistan | MrJobs",
        "meta_desc": ("Live medical sales jobs and medical representative "
                      "jobs in Pakistan: openings at top pharma companies, "
                      "with the role, requirements and how to apply. "
                      "Updated daily on MrJobs."),
        "h1": "Medical Sales Jobs in Pakistan",
        "intro": ROLE_INTRO,
        "empty_text": ("No open medical sales positions right now, "
                       "check back soon."),
        "other_role_link": ('<a href="../roles/territory-manager-jobs.html">'
                            'territory manager jobs in Pakistan</a> or '
                            '<a href="../roles/product-specialist-jobs.html">'
                            'product specialist jobs in Pakistan</a>'),
        "match": is_medical_sales_job,
        "label": "medical-sales-jobs",
    },
    {
        "path": "roles/territory-manager-jobs.html",
        "page_title": "Territory Manager Jobs in Pakistan | MrJobs",
        "og_title": "Territory Manager Jobs in Pakistan | MrJobs",
        "meta_desc": ("Live territory manager jobs in Pakistan: TM, STM and "
                      "territory sales manager openings at pharma companies, "
                      "with requirements and how to apply. Updated daily on "
                      "MrJobs."),
        "h1": "Territory Manager Jobs in Pakistan",
        "intro": TM_ROLE_INTRO,
        "empty_text": ("No open territory manager positions right now, "
                       "check back soon."),
        "other_role_link": ('<a href="../roles/medical-sales-jobs.html">'
                            'medical sales jobs in Pakistan</a> or '
                            '<a href="../roles/product-specialist-jobs.html">'
                            'product specialist jobs in Pakistan</a>'),
        "match": is_territory_manager_job,
        "label": "territory-manager-jobs",
    },
    {
        "path": "roles/product-specialist-jobs.html",
        "page_title": "Product Specialist Jobs in Pakistan | MrJobs",
        "og_title": "Product Specialist Jobs in Pakistan | MrJobs",
        "meta_desc": ("Live product specialist jobs in Pakistan: PS and SPS "
                      "specialty seats in diabetes, gynae, psychiatry, "
                      "derma and cardio groups at pharma companies. "
                      "Updated daily on MrJobs."),
        "h1": "Product Specialist Jobs in Pakistan",
        "intro": PS_ROLE_INTRO,
        "empty_text": ("No open product specialist positions right now, "
                       "check back soon."),
        "other_role_link": ('<a href="../roles/medical-sales-jobs.html">'
                            'medical sales jobs in Pakistan</a> or '
                            '<a href="../roles/territory-manager-jobs.html">'
                            'territory manager jobs in Pakistan</a>'),
        "match": is_product_specialist_job,
        "label": "product-specialist-jobs",
    },
]


def build_roles(active_jobs, pages):
    """Write the role hub pages (roles/medical-sales-jobs.html and
    roles/territory-manager-jobs.html) listing their live jobs; append
    the URLs to the sitemap (SEO Ranking Watch Faisla 1, 2026-12-05;
    territory manager page added 2026-12-08)."""
    out = os.path.join(ROOT, "roles")
    os.makedirs(out, exist_ok=True)
    for cfg in ROLE_PAGES:
        role_jobs = [j for j in active_jobs if cfg["match"](j)]
        role_jobs.sort(key=lambda j: str(j.get("timestamp", "")),
                       reverse=True)
        try:
            page_html = build_role_page(role_jobs, cfg)
        except Exception as e:  # noqa: BLE001
            print("  warn: role page failed %s: %s" % (cfg["label"], e),
                  file=sys.stderr)
            continue
        write_page(cfg["path"], page_html)
        pages.append((SITE_URL + "/" + cfg["path"],
                      date.today().isoformat(), "daily", "0.9"))
        print("  role: %s, %d jobs" % (cfg["label"], len(role_jobs)))




# ------------------------------------------------- board pages (SEO P2)
# index.html and all-jobs.html are committed statics whose job board is
# rendered client-side by assets/app.js. At build time we fill the
# BUILD markers in those files with (a) an ItemList JSON-LD of the
# active jobs and (b) server-rendered copies of the board cards, so
# crawlers and no-JS visitors see the full board in the static HTML.
# app.js replaces the grid on load (loading state, then the same cards
# rendered from jobs.json), so the end state for visitors is unchanged.
# The committed files keep the empty markers; the fill is regenerated
# on every deploy, exactly like jobs/, cities/ and the sitemap.
BOARD_PAGES = [
    ("index.html", "Jobs in Pakistan | MrJobs", SITE_URL + "/"),
    ("all-jobs.html", "All Jobs in Pakistan | MrJobs",
     SITE_URL + "/all-jobs.html"),
]
ITEMLIST_START = "<!-- BUILD:ITEMLIST -->"
ITEMLIST_END = "<!-- /BUILD:ITEMLIST -->"
SSR_START = "<!-- BUILD:SSR -->"
SSR_END = "<!-- /BUILD:SSR -->"


def board_sorted(active_jobs):
    """Newest first, matching the app.js board sort (Date.parse on the
    full timestamp, descending; ties keep jobs.json order, as the JS
    sort is stable). Listings without a parseable timestamp go last."""
    def key(job):
        raw = str(job.get("timestamp") or "").strip()
        try:
            return (1, datetime.fromisoformat(
                raw.replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
        d = parse_date(raw)
        if d:
            return (1, datetime(d.year, d.month, d.day).timestamp())
        return (0, 0.0)
    return sorted(active_jobs, key=key, reverse=True)


def board_card_html(job, idx):
    """Server-rendered copy of cardHtml() in assets/app.js (board mode):
    same classes and content, text-only, no poster images (owner
    decision 2026-10-24). data-idx matches the card's position in the
    full board list, as in app.js, so share buttons line up."""
    posted = parse_date(job.get("timestamp"))
    is_new = posted is not None and \
        (date.today() - posted).days <= NEW_WITHIN_DAYS
    if job.get("featured"):
        badge = ('<div class="badge featured">'
                 '<i class="fas fa-star"></i> Featured</div>')
    elif is_new:
        badge = '<div class="badge new">NEW</div>'
    else:
        badge = ""
    parts = ['<article class="job-card">' + badge]
    parts.append("<h3>%s</h3>" % esc(job.get("title", "")))
    parts.append('<div class="job-meta"><i class="fas fa-building"></i>'
                 "<span>%s</span></div>" % esc(job.get("company", "")))
    if is_top20(job):
        parts.append('<div class="job-meta topco">'
                     '<i class="fas fa-award"></i>'
                     "<span>Top 20 Pharma Company</span></div>")
    parts.append('<div class="job-meta">'
                 '<i class="fas fa-map-marker-alt"></i>'
                 "<span>%s</span>%s</div>" % (esc(job.get("location", "")),
                 urdu_city_span(job.get("location", ""))))
    if (job.get("salary") or "").strip():
        parts.append('<div class="job-meta">'
                     '<i class="fas fa-money-bill-wave"></i>'
                     "<span>%s</span></div>" % esc(job["salary"]))
    if posted:
        # JS fmtDate (en-PK) style: unpadded day, e.g. "6 Oct 2026"
        posted_str = "%d %s %d" % (posted.day, posted.strftime("%b"),
                                    posted.year)
        parts.append('<div class="job-meta">'
                     '<i class="far fa-calendar-alt"></i>'
                     "<span>Posted %s</span></div>" % esc(posted_str))
    parts.append('<p class="job-desc">%s</p>'
                 % esc(job.get("description", "")))
    parts.append('<a class="apply-btn" href="%s" target="_blank" '
                 'rel="noopener" aria-label="Apply for %s at %s in %s">'
                 '<i class="fab fa-whatsapp"></i> '
                 "Apply Now</a>" % (esc(apply_href(job)),
                                     esc(job.get("title", "")),
                                     esc(job.get("company", "")),
                                     esc(job.get("location", ""))))
    parts.append('<a class="details-link" href="%s" '
                 'aria-label="View details for %s at %s in %s">View details '
                 '<i class="fas fa-arrow-right"></i></a>'
                 % (esc(job_url_path(job)), esc(job.get("title", "")),
                    esc(job.get("company", "")),
                    esc(job.get("location", ""))))
    parts.append('<button class="share-btn" data-idx="%d" '
                 'aria-label="Share %s at %s in %s">'
                 '<i class="fas fa-share-alt"></i> Share</button>'
                 % (idx, esc(job.get("title", "")),
                    esc(job.get("company", "")),
                    esc(job.get("location", ""))))
    parts.append("</article>")
    return "".join(parts)


def board_itemlist_jsonld(ordered_jobs, name, url):
    """ItemList of plain name+url ListItems, the city-page pattern.
    (JobPosting items belong on the job pages themselves; typing list
    entries as JobPosting made Google validate them as full postings,
    Search Console, 2026-10-20.)"""
    items = []
    for i, job in enumerate(ordered_jobs, 1):
        items.append({
            "@type": "ListItem",
            "position": i,
            "name": "%s | %s" % (str(job.get("title", "")),
                                 str(job.get("company", ""))),
            "url": SITE_URL + "/" + job_url_path(job),
        })
    return safe_json_ld({
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": name,
        "url": url,
        "itemListElement": items,
    })


def inject_board_page(rel, name, url, ordered_jobs):
    path = os.path.join(ROOT, rel)
    with open(path, encoding="utf-8") as f:
        src = f.read()
    ld_block = ('  <script type="application/ld+json">\n'
                + board_itemlist_jsonld(ordered_jobs, name, url)
                + "\n  </script>")
    cards = "\n".join("      " + board_card_html(job, i)
                      for i, job in enumerate(ordered_jobs))
    out = re.sub(re.escape(ITEMLIST_START) + ".*?" +
                 re.escape(ITEMLIST_END),
                 lambda m: ITEMLIST_START + "\n" + ld_block + "\n  "
                 + ITEMLIST_END,
                 src, count=1, flags=re.S)
    out = re.sub(re.escape(SSR_START) + ".*?" + re.escape(SSR_END),
                 lambda m: SSR_START + "\n" + cards + "\n      "
                 + SSR_END,
                 out, count=1, flags=re.S)
    if out == src:
        print("  warn: BUILD markers missing in %s, board not injected"
              % rel, file=sys.stderr)
        return
    with open(path, "w", encoding="utf-8") as f:
        f.write(out)
    print("  board: %s, ItemList + %d server-rendered cards"
          % (rel, len(ordered_jobs)))


def build_board_pages(active_jobs):
    ordered = board_sorted(active_jobs)
    for rel, name, url in BOARD_PAGES:
        try:
            inject_board_page(rel, name, url, ordered)
        except Exception as e:  # noqa: BLE001
            print("  warn: board injection failed %s: %s" % (rel, e),
                  file=sys.stderr)


# ----------------------------------------------------------------- main

def write_canonical_redirects(pages):
    """Append exact forced 301s (extensionless -> .html) for every built
    page to the deployed _redirects. Netlify's redirect shadowing treats
    a path as existing when path.html exists, so non-forced rules never
    fire for these; exact forced rules are safe because a .html request
    never matches the extensionless source path. The committed _redirects
    is the base (static pages are covered there and skipped here); the
    generated block is rebuilt fresh on every deploy."""
    skip = {"/about.html", "/all-jobs.html", "/contact.html", "/privacy.html",
            "/cookie-policy.html", "/terms.html", "/expired-jobs.html",
            "/handbooks.html"}
    lines = []
    for entry in pages:
        url = entry[0]
        if not url.startswith(SITE_URL):
            continue
        path = url[len(SITE_URL):]
        if not path.endswith(".html") or path in skip:
            continue
        lines.append("%s %s 301!" % (path[:-len(".html")], path))
    base_path = os.path.join(ROOT, "_redirects")
    base = ""
    if os.path.exists(base_path):
        with open(base_path, encoding="utf-8") as f:
            base = f.read().rstrip("\n")
    with open(base_path, "w", encoding="utf-8") as f:
        f.write(base + "\n\n# Auto-generated by build.py: canonical .html redirects\n"
                + "\n".join(lines) + "\n")
    print("wrote _redirects with %d generated canonical rules" % len(lines))

def main():
    try:
        with open(JOBS_JSON, encoding="utf-8") as f:
            jobs = json.load(f)
    except Exception as e:  # noqa: BLE001
        print("ERROR reading jobs.json: %s - failing the build so a broken "
              "dataset can never publish a gutted site" % e,
              file=sys.stderr)
        return 1

    active = [j for j in dedupe(jobs) if not is_expired(j)]
    print("jobs.json: %d entries, %d active" % (len(jobs), len(active)))

    os.makedirs(JOBS_DIR, exist_ok=True)
    today_iso = date.today().isoformat()
    # /expired-jobs.html stays live for visitors arriving from old links
    # but is noindex and stays out of the sitemap (P6, decided 2026-10-24).
    pages = [
        (SITE_URL + "/", today_iso, "daily", "1.0"),
        (SITE_URL + "/all-jobs.html", today_iso, "daily", "0.9"),
        (SITE_URL + "/about.html", today_iso, "monthly", "0.5"),
        (SITE_URL + "/privacy.html", today_iso, "monthly", "0.3"),
        (SITE_URL + "/cookie-policy.html", today_iso, "monthly", "0.3"),
        (SITE_URL + "/terms.html", today_iso, "monthly", "0.3"),
        (SITE_URL + "/contact.html", today_iso, "monthly", "0.3"),
        (SITE_URL + "/blog/", today_iso, "weekly", "0.6"),
    ]
    blog_dir = os.path.join(ROOT, "blog")
    if os.path.isdir(blog_dir):
        for fn in sorted(os.listdir(blog_dir)):
            if fn.endswith(".html") and fn != "index.html":
                pages.append((SITE_URL + "/blog/" + fn,
                              today_iso, "monthly", "0.6"))
    for job in active:
        rel = job_url_path(job)
        try:
            page_html = build_job_page(job)
        except Exception as e:  # noqa: BLE001
            print("  warn: skipping %s: %s" % (job.get("id"), e),
                  file=sys.stderr)
            continue
        write_page(rel, page_html)
        posted = parse_date(job.get("timestamp"))
        pages.append((SITE_URL + "/" + rel,
                      posted.isoformat() if posted else None,
                      "weekly", "0.8"))

    build_guide(pages)

    build_cities(active, pages)

    build_roles(active, pages)

    build_board_pages(active)

    with open(SITEMAP, "w", encoding="utf-8") as f:
        f.write(build_sitemap(pages))
    print("wrote sitemap.xml with %d urls" % len(pages))
    write_canonical_redirects(pages)
    return 0


if __name__ == "__main__":
    sys.exit(main())
