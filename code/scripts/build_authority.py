"""Rebuild the offline publisher directory. Never run at verification time.

python -m scripts.build_authority --inputs out/opposition-review [--fetch]
Only public reference data, no scraping of user submissions or dependency on API keys.
"""
import argparse
import csv
import hashlib
import io
import json
import re
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

OUT = Path(__file__).resolve().parents[1] / 'resources' / 'authority'
# Wikidata CC0. Require an identifiable publisher and an official website.
# Newspaper, agency, weekly, digital newspaper, daily and news media.
MEDIA_QUERY = """SELECT ?item ?type ?url ?name WHERE {
  VALUES ?type { wd:Q11032 wd:Q192283 wd:Q2305295 wd:Q1153191 wd:Q1110794 wd:Q1193236 }
  ?item wdt:P31 ?type; wdt:P856 ?url; rdfs:label ?name .
  FILTER(LANG(?name) = "en")
  FILTER NOT EXISTS { ?item wdt:P576 ?end }
  FILTER NOT EXISTS { ?item wdt:P582 ?last }
  FILTER NOT EXISTS { ?item wdt:P3999 ?closed }
}"""
URLS = {
    'ror.zip': 'https://zenodo.org/api/records/25205091/files/v2.17-2026-12-14-ror-data.zip/content',
    'cn.html': 'https://www.gov.cn/home/2023-03/29/content_5748953.htm',
    'cn2.html': 'https://www.gov.cn/home/2023-03/29/content_5748954.htm',
    'us.csv': 'https://raw.githubusercontent.com/cisagov/dotgov-data/main/current-federal.csv',
    'media.json': 'https://query.wikidata.org/sparql',
}
TYPES = ('government', 'education', 'healthcare', 'archive', 'facility')
# ROR includes some project and social profile links. Never confer an institution's
# identity on a hosting service, a common site or a page under another publisher.
SHARED = set("""gov.uk nhs.uk gov.br gov.cn edu.cn europa.eu eu.int wordpress.com
blogspot.com github.io github.com facebook.com instagram.com youtube.com x.com
twitter.com linkedin.com google.com google.co.in wixsite.com pinterest.com flickr.com
archive.org weebly.com researchgate.net linktr.ee t.me wikia.org wikipedia.org
wix.com weibo.com yahoo.com bit.ly youtu.be vk.com medium.com telegram.org
figshare.com webnode.com info.gov.hk org.uk edu.au wordpress.org
newsbank.com issuu.com loc.gov archive.today worldcat.org oclc.org pressreader.com
lexisnexis.com proquest.com jstor.org substack.com googleusercontent.com
blogger.com tumblr.com web.archive.org vk.ru wordpress.net issuu.net ebscohost.com
appspot.com sites.google.com s3.amazonaws.com blogspot.co.uk amazon.com""".split())


def host(url):
    try:
        parsed = urlsplit(url)
        domain = (parsed.hostname or '').lower().rstrip('.').removeprefix('www.').encode('idna').decode()
        if parsed.scheme not in ('http', 'https') or parsed.username or parsed.port:
            return ''
        return domain if re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,}', domain) else ''
    except (ValueError, UnicodeError):
        return ''


def shared(domain):
    return any(domain == d or domain.endswith('.'+d) for d in SHARED)


def media_entries(root):
    rows = json.loads((root / 'media.json').read_text('utf8'))['results']['bindings']
    candidates = defaultdict(dict)
    for row in rows:
        url = row['url']['value']
        domain = host(url)
        if not domain or shared(domain) or domain.endswith(('.gov', '.edu', '.mil', '.ac.uk')):
            continue
        parsed = urlsplit(url)
        if parsed.path.strip('/') or parsed.query or parsed.fragment:
            continue
        qid = row['item']['value'].split('/')[-1]
        name = ' '.join(row['name']['value'].split())
        if not re.fullmatch(r'Q[0-9]+', qid) or not 2 <= len(name) <= 160:
            continue
        kind = 'agency' if row['type']['value'].endswith('/Q192283') else 'newsroom'
        if qid not in candidates[domain] or kind == 'agency':
            candidates[domain][qid] = (kind, name, '新闻出版', qid)
    return {key: next(iter(entries.values())) for key, entries in candidates.items() if len(entries) == 1}


def collect(root):
    rows = {}
    candidates = defaultdict(list)
    with zipfile.ZipFile(root / 'ror.zip') as z:
        with z.open('v2.17-2026-12-14-ror-data.csv') as data:
            for r in csv.DictReader(io.TextIOWrapper(data, encoding='utf-8-sig')):
                if r['status'] != 'active':
                    continue
                url = r['links.type.website'].split('; ')[0]
                domain = host(url)
                if not domain or shared(domain):
                    continue
                if urlsplit(url).path.strip('/') not in ('', 'en', 'fr', 'de', 'es', 'index.html', 'index.php'):
                    continue
                kind = next((k for k in TYPES if k in r['types'].split('; ')), None)
                name = ' '.join(r['names.types.ror_display'].split())
                country = r['locations.geonames_details.country_code'].split(';')[0]
                candidates[domain].append((kind, name, country, r['id'].split('/')[-1]))
    for domain, choices in candidates.items():
        if len(choices) == 1 and choices[0][0] and choices[0][1]:
            rows[domain] = choices[0]
    for key, item in media_entries(root).items():
        if key not in candidates:
            rows[key] = item
    with (root / 'us.csv').open(encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            domain = host('https://' + r['Domain name'])
            if domain.endswith('.gov'):
                rows[domain] = ('government', ' '.join(r['Organization name'].split()), 'US', 'us.csv')
    for key in ('cn.html', 'cn2.html'):
        doc = BeautifulSoup((root / key).read_bytes(), 'html.parser')
        for link in doc.select('table td a[href]'):
            domain = host(link['href'])
            if domain:
                name = link.get_text(strip=True)
                rows[domain] = ('government', name + ('政府门户' if key == 'cn2.html' else ''), 'CN', key)
    for line in (OUT / 'publishers.txt').read_text('utf8').splitlines():
        if not line or line.startswith('#'):
            continue
        category, topic, domains = line.split('|')
        for item in domains.split():
            address, _, name = item.partition('=')
            domain = host('https://' + address)
            if not domain or domain != address:
                raise ValueError(item)
            if domain in rows and rows[domain][-1] == 'manual':
                raise ValueError('Duplicate manual entry: '+domain)
            rows[domain] = (category, name.replace('_', ' ') or domain, topic, 'manual')
    return rows


def build(root):
    rows = collect(root)
    if len(rows) < 10000:
        raise ValueError('Directory unexpectedly small, check the public inputs.')
    with (OUT / 'directory.tsv').open('w', encoding='utf8', newline='') as out:
        writer = csv.writer(out, delimiter='\t', lineterminator='\n')
        writer.writerow(('domain', 'category', 'organization', 'region_or_field', 'reference'))
        for key in sorted(rows):
            writer.writerow((key, *rows[key]))
    def registry(ref):
        if ref in URLS or ref == 'manual':
            return ref
        return 'Wikidata' if ref.startswith('Q') else 'ROR'

    meta = {'inputs': {k: {'url': url, 'sha256': hashlib.sha256((root/k).read_bytes()).hexdigest()}
                       for k, url in URLS.items()},
            'publisher_table_sha256': hashlib.sha256((OUT/'publishers.txt').read_bytes()).hexdigest(),
            'directory_sha256': hashlib.sha256((OUT/'directory.tsv').read_bytes()).hexdigest(),
            'count': len(rows), 'categories': dict(sorted(Counter(r[0] for r in rows.values()).items())),
            'source_counts': dict(Counter(registry(r[3]) for r in rows.values())),
            'ror_countries_and_territories': len({r[2] for r in rows.values() if registry(r[3]) == 'ROR' and r[2]})}
    (OUT / 'manifest.json').write_text(json.dumps(meta, indent=2, ensure_ascii=False)+'\n', encoding='utf8')
    print(meta['count'], meta['categories'], meta['source_counts'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--fetch', action='store_true')
    args = parser.parse_args()
    if args.fetch:
        import requests
        args.inputs.mkdir(exist_ok=True, parents=True)
        for filename, url in URLS.items():
            options = {}
            if filename == 'media.json':
                options = {'params': {'format': 'json', 'query': MEDIA_QUERY},
                           'headers': {'User-Agent': 'NewsFactCheckerAcademic/1.0 '
                                       '(https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker; publisher metadata)'}}
            response = requests.get(url, timeout=90, **options)
            response.raise_for_status()
            (args.inputs / filename).write_bytes(response.content)
    build(args.inputs)
