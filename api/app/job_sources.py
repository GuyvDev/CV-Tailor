"""Existing Telegram job readers, shared by URL intake and the private API."""
from __future__ import annotations
import html,json,logging,re,asyncio,socket,ipaddress
from urllib.parse import urlparse
import httpx
from bs4 import BeautifulSoup
logger=logging.getLogger(__name__)
SCRAPE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

INVALID_SCRAPE_MARKERS = (
    "{{",
    "}}",
    "an error occured. please try again",
    "an error occurred. please try again",
    "currently no open positions",
    "we don't have any open positions",
    "no positions match your filter",
    "position.name",
    "company.name",
    "field.name",
    "getlocationname(",
)
COMEET_HOSTS = {"comeet.com", "www.comeet.com", "comeet.co", "www.comeet.co"}
SECRETHUNTER_HOSTS = {"secrethunter.io", "www.secrethunter.io"}
SECRETHUNTER_CRAWLER_HEADERS = {**SCRAPE_HEADERS, "User-Agent": "Googlebot"}

async def scrape_job_description(url: str, *, metadata=None, restricted=True) -> str:
    metadata=metadata if metadata is not None else {}
    async with SourceClient(
        headers=SCRAPE_HEADERS, follow_redirects=True, timeout=30, metadata=metadata
    ) as client:
        if _is_secrethunter_job_url(url):
            text = await _scrape_secrethunter_job(client, url, require_complete=restricted)
            metadata.update(complete=True,structured=True,titleSource='JobPosting',jdSource='SecretHunter JobPosting description')
            return text
        resp = await client.get(url)
        resp.raise_for_status()
    final_url = str(resp.url)
    if _is_comeet_url(final_url):
        comeet_text = _extract_comeet_job_description(resp.text, final_url)
        if _is_usable_job_description(comeet_text):
            metadata.update(complete=True,structured=True,titleSource='ATS',jdSource='Comeet position details')
            return comeet_text

    soup = BeautifulSoup(resp.text, "lxml")
    posting=_secrethunter_jobposting(resp.text)
    observed = soup.select('h1')
    if len(observed) == 1:
        metadata['observedTitle'] = observed[0].get_text(' ', strip=True)[:300]
    if 'observedTitle' not in metadata:
        og=soup.select_one('meta[property="og:title"]')
        if og: metadata['observedTitle']=str(og.get('content',''))[:300]
    # Recognized dedicated vacancy templates, not a general h1/body fallback.
    dedicated = None
    dedicated_title = ''
    dedicated_company = ''
    if (urlparse(final_url).hostname or '') == 'alumni.technion.ac.il' and re.fullmatch(r'/jobs/[^/]+/?', urlparse(final_url).path) and soup.select_one('body.single-jobs main'):
        dedicated = soup.select_one('body.single-jobs main')
        heading = dedicated.select_one('h1.content-main-title')
        company_node = dedicated.select_one('.company-title')
        dedicated_title = heading.get_text(' ', strip=True) if heading else ''
        dedicated_company = company_node.get_text(' ', strip=True) if company_node else ''
    elif soup.select_one('article.c-article-career[id^="job_item_"]'):
        article = soup.select_one('article.c-article-career[id^="job_item_"]')
        job_id = article.get('id', '').removeprefix('job_item_')
        if job_id.isdigit() and job_id in urlparse(final_url).path:
            dedicated = article.select_one('.c-article-career__body')
            heading = article.select_one('h1')
            dedicated_title = heading.get_text(' ', strip=True) if heading else ''
    elif (urlparse(final_url).hostname or '') in ('amazon.jobs','www.amazon.jobs') and re.search(r'/jobs/\d+/', urlparse(final_url).path):
        heading=soup.select_one('h1.title')
        for candidate in soup.select('div.content'):
            headings=[h.get_text(' ',strip=True).lower() for h in candidate.select('h2')]
            if 'description' in headings and 'basic qualifications' in headings:
                dedicated=candidate
                dedicated_title=heading.get_text(' ',strip=True) if heading else ''
                dedicated_company='Amazon'
                break
    if dedicated is not None and dedicated_title:
        for node in dedicated.select('form,script,style,nav,footer,header'):
            node.decompose()
        description = dedicated.get_text('\n', strip=True)
        if _complete_description(description):
            metadata.update(complete=True,structured=True,titleSource='ATS dedicated vacancy template',jdSource='ATS dedicated vacancy template')
            return _clean(f'Job title: {dedicated_title}\nCompany: {dedicated_company}\n'+description)
    heading=soup.select_one('h1')
    title=html.unescape(str(posting.get('title') or '')) if posting else (heading.get_text(' ',strip=True) if heading else '')
    org=posting.get('hiringOrganization',{}) if posting else {}
    company=str(org.get('name') or '') if isinstance(org,dict) else str(org or '')
    identity=(f'Job title: {title}\n' if title else '')+(f'Company: {company}\n' if company else '')
    if posting and posting.get('description'):
        description=_html_fragment_text(html.unescape(str(posting['description'])))
        if (_complete_description(description) if restricted else _is_usable_job_description(description)):
            metadata.update(complete=True,structured=True,titleSource='JobPosting JSON-LD',jdSource='JobPosting JSON-LD description',validThrough=posting.get('validThrough'))
            return _clean(identity+description)
    micro = _microdata_jobposting(soup)
    if micro and (_complete_description(micro['description']) if restricted else _is_usable_job_description(micro['description'])):
        metadata.update(complete=True,structured=True,titleSource='JobPosting microdata',jdSource='JobPosting microdata description',validThrough=micro.get('validThrough'))
        return _clean(f"Job title: {micro['title']}\nCompany: {micro['company']}\n"+micro['description'])
    if restricted and (urlparse(final_url).hostname or '').endswith('.myworkdayjobs.com'):
        workday=await _workday_description(final_url,metadata)
        if workday:return workday
    visible = _visible_vacancy(soup)
    if restricted and visible:
        title, description, evidence = visible
        metadata.update(complete=True, structured=False, titleSource=evidence, observedTitle=title, jdChars=len(description),jdSource=evidence)
        return _clean(f'Job title: {title}\n'+description)
    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "noscript"]):
        tag.decompose()
    candidates = [
        ".job-description", "#job-description", ".description__text",
        "[data-testid='job-description']", ".jobsearch-jobDescriptionText",
        ".job-details", ".job-content", ".posting-requirements",
        ".jobs-description", "#jobDescriptionText", "article", "main",
    ]
    for selector in candidates:
        node = soup.select_one(selector)
        if node:
            text = node.get_text(separator="\n", strip=True)
            if len(text) > 300 and _is_usable_job_description(text):
                metadata['jdSource']=selector
                metadata['complete']=(selector not in ('article','main') or bool(title and re.search(r'requirements|qualifications|what you|about you|דרישות',text,re.I))) and _complete_description(text)
                if posting and posting.get('title'): metadata['titleSource']='JobPosting'
                return _clean(identity+text)

    # Some job boards, including certain Workday pages, keep the human-visible
    # description client-side but still expose a full SEO/share description.
    for selector in (
        "meta[property='og:description']",
        "meta[name='description']",
        "meta[name='twitter:description']",
    ):
        node = soup.select_one(selector)
        if node:
            content = _clean(node.get("content", ""))
            if len(content) > 80 and _is_usable_job_description(content):
                return _clean(identity+content)

    fallback = _clean(soup.get_text(separator="\n", strip=True))
    if not _is_usable_job_description(fallback):
        raise ValueError(
            "Could not extract a usable job description from that page. "
            "The scraped content looked like an error/template page, not a live posting. "
            "Paste the description as `#cv ...` text or upload it as a `.txt` / `.md` file."
        )
    return _clean(identity+fallback)


async def _workday_description(url,metadata):
    parsed=urlparse(url);parts=parsed.path.split('/job/',1)
    if len(parts)!=2:return ''
    site=parts[0].strip('/').split('/')[-1];tenant=parsed.hostname.split('.')[0]
    api=f'https://{parsed.hostname}/wday/cxs/{tenant}/{site}/job/{parts[1]}'
    async with SourceClient(headers=SCRAPE_HEADERS,follow_redirects=False,timeout=15,metadata={}) as client:
        response=await client.get(api)
        if response.status_code in (400,403,404):return ''
        response.raise_for_status();info=response.json().get('jobPostingInfo',{})
    title=info.get('title');description=_html_fragment_text(info.get('jobDescription',''))
    if not title or not _complete_description(description):return ''
    metadata.update(complete=True,structured=True,titleSource='Workday CXS',jdSource='Workday CXS jobDescription',sourceApi=api)
    company=info.get('companyName') or ''
    return _clean(f'Job title: {title}\nCompany: {company}\n'+description)


def _is_comeet_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return host in COMEET_HOSTS


def _is_secrethunter_job_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.hostname in SECRETHUNTER_HOSTS and bool(
        re.fullmatch(r"/(?:jobz|jobs)/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)?/?", parsed.path)
    )


def _secrethunter_jobposting(html_text: str) -> dict | None:
    soup = BeautifulSoup(html_text, "lxml")
    def entries(value):
        if isinstance(value,list):
            for item in value: yield from entries(item)
        elif isinstance(value,dict):
            yield value
            yield from entries(value.get('@graph',[]))
    postings=[]
    for node in soup.select('script[type="application/ld+json"]'):
        try: value=json.loads(node.string or node.get_text())
        except (TypeError,json.JSONDecodeError): continue
        for entry in entries(value):
            types=entry.get('@type',[])
            if 'JobPosting' in ([types] if isinstance(types,str) else types): postings.append(entry)
    return postings[0] if len(postings)==1 else None


class SourceReadGap(ValueError):
    """Bounded partial observation, separate from a qualified full JD."""
    def __init__(self, message, metadata):
        super().__init__(message)
        self.observation = {key: metadata[key] for key in ('observedTitle', 'titleSource', 'jdChars') if key in metadata}


def _microdata_jobposting(soup):
    """Read one exact JobPosting scope; ignore properties owned by other scopes."""
    scopes=[n for n in soup.select('[itemscope][itemtype]') if any(t.rstrip('/').endswith('/JobPosting') for t in n.get('itemtype','').split())]
    if len(scopes)!=1:return None
    scope=scopes[0]
    def prop(root,name):
        nodes=[n for n in root.select('[itemprop]') if name in n.get('itemprop','').split() and n.find_parent(attrs={'itemscope':True}) is root]
        if len(nodes)!=1:return None
        return nodes[0]
    def value(node):
        if node is None:return ''
        return _clean(str(node.get('content') or node.get('datetime') or node.get_text('\n',strip=True)))
    title=value(prop(scope,'title'));description=value(prop(scope,'description'))
    org=prop(scope,'hiringOrganization')
    company=value(prop(org,'name')) if org is not None and org.has_attr('itemscope') else value(org)
    if not title or not description:return None
    return {'title':title,'description':description,'company':company,'validThrough':value(prop(scope,'validThrough')) or None}


def _visible_vacancy(soup):
    # A heading alone does not identify a vacancy. Require a single H1,
    # matching page title, a scoped description and explicit role requirements.
    headings = soup.select('h1')
    if len(headings) != 1:
        return None
    heading = headings[0]
    title = heading.get_text(' ', strip=True)
    page_title = soup.title.get_text(' ', strip=True) if soup.title else ''
    og = soup.select_one('meta[property="og:title"]')
    og_title = str(og.get('content','')) if og else ''
    if not 4 <= len(title) <= 300 or not (page_title.casefold().startswith(title.casefold()) or og_title.casefold() == title.casefold()):
        return None
    if re.fullmatch(r'careers?|jobs?|open positions|משרות|דרושים', title, re.I):
        return None
    requirements = re.compile(r'requirements|qualifications|all you need|what you (?:bring|need)|דרישות', re.I)
    role = re.compile(r'responsibilit|what will your job|about (?:the team|the role)|תיאור|התפקיד כולל', re.I)
    candidates = list(soup.select('[itemprop="description"]:not(meta), .jobdescription, .job-description, #job-description'))
    candidates += [n for n in heading.parents if n.name not in ('html', 'body', '[document]')]
    for node in candidates:
        # Never include job cards, other vacancies, forms or recommendations.
        if len(node.select('h1')) > 1 or len(node.select('h2 a[href], h3 a[href]')) > 1:
            continue
        copy = BeautifulSoup(str(node), 'lxml')
        for unwanted in copy.select('script,style,nav,footer,header,form,aside,noscript'):
            unwanted.decompose()
        text = _clean(copy.get_text('\n', strip=True))
        if 200 <= len(text) <= 30000 and requirements.search(text) and role.search(text) and _is_usable_job_description(text):
            return title, text, 'single-visible-vacancy-heading-and-scoped-requirements'
    return None


def _complete_description(text):
    return _is_usable_job_description(text) and (len(text)>=500 or len(text)>=200 and bool(re.search(r'requirements|qualifications|responsibilities|דרישות',text,re.I)))


async def _scrape_secrethunter_job(client: SourceClient, url: str, *, require_complete: bool) -> str:
    response = await client.get(url, headers=SECRETHUNTER_CRAWLER_HEADERS)
    response.raise_for_status()
    posting = _secrethunter_jobposting(response.text)
    if posting is None:
        soup = BeautifulSoup(response.text, "lxml")
        canonical = soup.select_one('link[rel="canonical"]')
        target = str(canonical.get("href") or "") if canonical else ""
        if not _is_secrethunter_job_url(target) or "/jobs/" not in urlparse(target).path:
            raise ValueError("SecretHunter did not provide the job posting for this link.")
        first_chain=list(client.source_metadata.get('redirects',[]))
        canonical_hop={'from':client.source_metadata.get('finalUrl',url),'to':target,'status':200,'kind':'canonical'}
        response = await client.get(target, headers=SECRETHUNTER_CRAWLER_HEADERS)
        client.source_metadata['redirects']=first_chain+[canonical_hop]+list(client.source_metadata.get('redirects',[]))
        response.raise_for_status()
        posting = _secrethunter_jobposting(response.text)
    if posting is None:
        raise ValueError("SecretHunter did not provide the job posting for this link.")

    organization = posting.get("hiringOrganization")
    company = organization.get("name") if isinstance(organization, dict) else ""
    title = html.unescape(str(posting.get("title") or ''))
    client.source_metadata.update(observedTitle=title[:300],validThrough=posting.get('validThrough'),jdSource='SecretHunter JobPosting description')
    description = posting.get("description")
    description_text = _clean(BeautifulSoup(html.unescape(str(description or "")), "lxml").get_text("\n", strip=True))
    usable_description = _complete_description if require_complete else _is_usable_job_description
    if not company or not title or not usable_description(description_text):
        raise ValueError("SecretHunter returned an incomplete job posting.")
    return _clean(f"Company: {company}\nJob title: {title}\n\n{description_text}")


def _json_variable(html_text: str, variable_name: str) -> object | None:
    match = re.search(rf"\b{re.escape(variable_name)}\s*=\s*", html_text)
    if not match:
        return None
    raw = html_text[match.end():].lstrip()
    try:
        value, _end = json.JSONDecoder().raw_decode(raw)
        return value
    except json.JSONDecodeError:
        logger.debug("Could not parse Comeet %s JSON data", variable_name)
        return None


def _html_fragment_text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    return BeautifulSoup(value, "lxml").get_text(separator="\n", strip=True)


def _comeet_position_to_text(position: dict) -> str:
    custom_fields = position.get("custom_fields")
    if not isinstance(custom_fields, dict):
        custom_fields = {}
    details = custom_fields.get("details", [])
    if isinstance(details, list):
        details = sorted(
            (item for item in details if isinstance(item, dict)),
            key=lambda item: item.get("order") or 0,
        )
    else:
        details = []

    location = position.get("location") if isinstance(position.get("location"), dict) else {}
    header_values = [
        ("Job title", position.get("name")),
        ("Company", position.get("company_name")),
        ("Department", position.get("department")),
        ("Location", location.get("displayName") or location.get("name")),
        ("Employment type", position.get("employment_type")),
        ("Experience level", position.get("experience_level")),
        ("Workplace type", position.get("workplace_type")),
    ]
    lines = [
        f"{label}: {str(value).strip()}"
        for label, value in header_values
        if value is not None and str(value).strip()
    ]

    for item in details:
        name = str(item.get("name") or "Details").strip()
        text = _html_fragment_text(item.get("value"))
        if text:
            lines.extend(["", name, text])

    return _clean("\n".join(lines))


def _comeet_target_uid(url: str) -> str | None:
    parts = [part for part in urlparse(url).path.split("/") if part]
    if len(parts) >= 5 and parts[0] == "jobs":
        return parts[-1]
    return None


def _extract_comeet_job_description(html_text: str, url: str) -> str:
    position_data = _json_variable(html_text, "POSITION_DATA")
    if isinstance(position_data, dict):
        text = _comeet_position_to_text(position_data)
        if text:
            return text

    target_uid = _comeet_target_uid(url)
    positions_data = _json_variable(html_text, "COMPANY_POSITIONS_DATA")
    if target_uid and isinstance(positions_data, list):
        for position in positions_data:
            if not isinstance(position, dict):
                continue
            urls = [
                str(position.get("url_comeet_hosted_page") or ""),
                str(position.get("url_recruit_hosted_page") or ""),
                str(position.get("url_active_page") or ""),
            ]
            if position.get("uid") == target_uid or any(target_uid in value for value in urls):
                text = _comeet_position_to_text(position)
                if text:
                    return text

    return ""


def _is_usable_job_description(text: str) -> bool:
    cleaned = _clean(text)
    if len(cleaned) < 80:
        return False
    normalized = cleaned.lower()
    return not any(marker in normalized for marker in INVALID_SCRAPE_MARKERS)


def _clean(text: str) -> str:
    text = text.replace("\ufeff", "").replace("\xa0", " ")
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return "\n".join(lines)



# Restrict destinations rather than maintaining a business-site allowlist.
# Native HTTP/TLS handles the connection; pin each hop to its validated DNS answer.
BLOCKED_HOSTS=('linkedin.com','lnkd.in','facebook.com','instagram.com','whatsapp.com','wa.me','t.me')
MAX_SOURCE_BYTES=3_000_000

def validate_source_url(url: str) -> str:
    parsed=urlparse(url)
    host=(parsed.hostname or '').lower()
    if parsed.scheme!='https' or parsed.username or parsed.password or parsed.port not in (None,443) or len(url)>4000:
        raise ValueError('Public HTTPS job source required')
    try: ipaddress.ip_address(host)
    except ValueError: pass
    else: raise ValueError('Literal IP job destinations denied')
    if '.' not in host or host.endswith(('.local','.localhost','.internal')) or not re.fullmatch(r'[a-z0-9.-]+',host) or any(host==h or host.endswith('.'+h) for h in BLOCKED_HOSTS):
        raise ValueError('Source requires authenticated browser or is not a public vacancy host')
    return host

async def resolve_public_host(host):
    addresses=await asyncio.get_running_loop().getaddrinfo(host,443,type=socket.SOCK_STREAM)
    ips=list(dict.fromkeys(a[4][0] for a in addresses))
    if not ips: raise ValueError('Job host has no public address')
    for raw in ips:
        ip=ipaddress.ip_address(raw);ip=ip.ipv4_mapped if isinstance(ip,ipaddress.IPv6Address) and ip.ipv4_mapped else ip
        if not ip.is_global or ip.is_multicast: raise ValueError('Non-public job destination denied')
    return sorted(ips,key=lambda a:':' in a)[0]

class SourceClient(httpx.AsyncClient):
    def __init__(self, *, metadata=None, **kwargs):
        self.source_metadata = metadata if metadata is not None else {}
        self.pinned_transport = kwargs.get('transport')
        super().__init__(trust_env=False, **kwargs)

    async def get(self, url, **kwargs):
        logical = str(url)
        chain = []
        for _ in range(6):
            host = validate_source_url(logical)
            address = await resolve_public_host(host)
            pinned = httpx.URL(logical).copy_with(host=address)
            headers = httpx.Headers(self.headers)
            headers.update(kwargs.get('headers', {}))
            headers['Host'] = host
            # Use one TLS pool per hop so shared CDN IPs do not share connections.
            async with httpx.AsyncClient(
                trust_env=False, http2=False, timeout=15, transport=self.pinned_transport
            ) as client:
                async with client.stream(
                    'GET', pinned, headers=headers, extensions={'sni_hostname': host}, follow_redirects=False
                ) as raw:
                    chunks = []
                    size = 0
                    async for part in raw.aiter_bytes():
                        size += len(part)
                        if size > MAX_SOURCE_BYTES:
                            raise ValueError('Job page exceeds source byte limit')
                        chunks.append(part)
                    response = httpx.Response(
                        raw.status_code,
                        headers={
                            key: value for key, value in raw.headers.items()
                            if key.lower() not in ('content-encoding', 'content-length')
                        },
                        content=b''.join(chunks),
                        request=httpx.Request('GET', logical),
                    )
            if response.is_redirect:
                if 'location' not in response.headers:
                    raise ValueError('Source redirect missing Location header')
                target = str(httpx.URL(logical).join(response.headers['location']))
                chain.append({'from': logical, 'to': target, 'status': response.status_code})
                logical = target
                continue
            self.source_metadata.update(finalUrl=logical, redirects=chain)
            return response
        raise ValueError('Too many source redirects')


async def read_job_source(url: str, *, restricted=True) -> dict:
    validate_source_url(url)
    metadata={}
    try:
        async with asyncio.timeout(25):
            text = await scrape_job_description(url, metadata=metadata, restricted=restricted)
    except ValueError as exc:
        if metadata.get('observedTitle') and not isinstance(exc, SourceReadGap):
            raise SourceReadGap(str(exc), metadata) from exc
        raise
    except (TimeoutError,socket.gaierror) as exc:
        raise httpx.ConnectError('Source site timeout or DNS failure') from exc
    if restricted and not metadata.get('complete'): raise SourceReadGap('Complete dedicated JD unavailable; summary/body fallback is not enough', metadata)
    if not restricted: text=text[:8000]
    if len(text)>30000: raise ValueError('Job description exceeds intake limit; preserved for review')
    title=re.search(r'^Job title:\s*(.+)$',text,re.M)
    company=re.search(r'^Company:\s*(.+)$',text,re.M)
    if restricted and (not title or not metadata.get('titleSource')): raise SourceReadGap('Structured vacancy title unavailable; preserve link without inventing a title', metadata)
    final=metadata.get('finalUrl',url)
    redirects=metadata.get('redirects',[])
    if restricted and redirects and not metadata.get('structured'): raise SourceReadGap('Redirected vacancy requires structured job evidence',metadata)
    return {'requestedUrl':url,'finalUrl':final,'redirects':redirects,'url':final,'title':title.group(1) if title else '','company':company.group(1) if company else '', 'description':text,'section':bool(metadata.get('complete')),'structured':bool(metadata.get('structured')),'validThrough':metadata.get('validThrough'),'titleSource':metadata.get('titleSource'),'jdSource':metadata.get('jdSource'),'sourceEvidence':'cv-docker shared HTTP vacancy reader: '+url}

async def read_application_form(url: str) -> dict:
    """Read public form markup only; no cookies, values, scripts, upload or POST."""
    from urllib.parse import urljoin
    validate_source_url(url)
    metadata = {}
    async with asyncio.timeout(25):
        async with SourceClient(headers=SCRAPE_HEADERS,follow_redirects=True,timeout=20,metadata=metadata) as client:
            response=await client.get(url)
            response.raise_for_status()
    final_url=metadata.get('finalUrl',url)
    soup=BeautifulSoup(response.text,'lxml')
    def label_text(node):
        safe=BeautifulSoup(str(node),'lxml')
        for control in safe.select('input,textarea,select,button,script,style'):control.decompose()
        return safe.get_text(' ',strip=True)
    result=[]
    for form in soup.select('form'):
        identity={'id':str(form.get('id') or ''),'action':urljoin(final_url,str(form.get('action') or final_url)),'method':str(form.get('method') or 'get').lower()}
        for node in form.select('input,textarea,select'):
            kind=str(node.get('type') or ('textarea' if node.name=='textarea' else 'select' if node.name=='select' else 'text')).lower()
            if kind in ('hidden','submit','button','image','reset'):continue
            label=str(node.get('aria-label') or '')
            if not label and node.get('id'):
                target=soup.find('label',attrs={'for':node.get('id')})
                if target:label=label_text(target)
            if not label:
                parent=node.find_parent('label')
                if parent:label=label_text(parent)
            section=node.find_parent('fieldset');legend=section.find('legend') if section else None
            options=[{'value':str(o.get('value',o.get_text(' ',strip=True))),'label':o.get_text(' ',strip=True),'disabled':o.has_attr('disabled')} for o in node.select('option')]
            try:limit=int(node['maxlength']) if node.has_attr('maxlength') else None
            except (ValueError,TypeError):limit=None
            result.append({'tag':node.name.upper(),'type':kind,'label':label[:1000],'section':legend.get_text(' ',strip=True)[:500] if legend else '', 'id':str(node.get('id') or ''),'name':str(node.get('name') or ''),'autocomplete':str(node.get('autocomplete') or ''),'required':True if node.has_attr('required') or node.get('aria-required')=='true' else None,'disabled':node.has_attr('disabled') or node.has_attr('readonly'),'maxLength':limit if limit is not None and limit>=0 else None,'accept':str(node.get('accept') or ''),'multiple':node.has_attr('multiple'),'options':options,'form':identity,'metadataSource':'server-html','dynamicMetadataVerified':False})
    if len(result)>100:raise ValueError('Form exceeds bounded field count')
    return {'requestedUrl':url,'finalUrl':final_url,'redirects':metadata.get('redirects',[]),'fields':result,'metadataSource':'server-html','valuesRead':False}
