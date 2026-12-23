"""One bounded public-reader batch; mocked DNS/HTTP, no network or models."""
import asyncio,json,httpx,socket,unittest
from unittest.mock import patch
from app import job_sources as m

async def main():
    original=m.SourceClient
    description='Requirements: 3 years developing backend systems. '+'Build reliable distributed software services. '*18
    posting={'@type':['JobPosting'],'title':'Backend Software Engineer','hiringOrganization':{'name':'Example'},'description':description}
    html='<script type="application/ld+json">'+json.dumps({'@graph':[posting]})+'</script>'
    calls=[];mode='normal'
    async def resolve(host):return '93.184.216.34'
    async def handle(request):
        calls.append(request)
        host=request.headers['host']
        assert len(request.headers.get_list('user-agent'))==1, 'Duplicate case-insensitive User-Agent headers'
        assert request.url.host=='93.184.216.34'
        assert request.extensions['sni_hostname']==host
        if mode=='private-redirect':return httpx.Response(302,headers={'Location':'https://127.0.0.1/secrets'})
        if mode=='redirect' and host=='short.example':return httpx.Response(302,headers={'Location':'https://employer.example/job'})
        if mode=='loop':return httpx.Response(302,headers={'Location':'/again'})
        if mode=='oversize':return httpx.Response(200,content=b'x'*(m.MAX_SOURCE_BYTES+1))
        if mode=='h1':return httpx.Response(200,text='<h1>Software Engineer</h1><main>'+description+'</main>')
        if mode=='summary':return httpx.Response(200,text='<script type="application/ld+json">'+json.dumps({**posting,'description':'A short software role summary. '*4})+'</script>')
        if mode=='comeet':return httpx.Response(200,text='var POSITION_DATA = '+json.dumps({'name':'RTL Engineer','company_name':'ChipCo','custom_fields':{'details':[{'name':'Requirements','value':description}]}})+';')
        if mode=='alumni':return httpx.Response(200,text='<body class="single-jobs"><main><h1 class="content-main-title">Software Engineer</h1><h2 class="company-title">Example Engineering</h2>'+description+'</main></body>')
        if mode=='augury':return httpx.Response(200,text='<article class="c-article-career" id="job_item_123"><h1>ASIC Engineer</h1><div class="c-article-career__body">'+description+'</div></article>')
        if mode=='amazon':return httpx.Response(200,text='<h1 class="title">Backend Engineer</h1><div class="content"><h2>Description</h2>'+description+'<h2>Basic Qualifications</h2>3 years of backend experience</div>')
        if mode=='form':return httpx.Response(200,text='<form id="apply" action="/submit" method="post"><label for="email">Email *</label><input id="email" type="email" required value="SECRET"><label>Describe project<textarea name="essay" maxlength="2000">SECRET</textarea></label><label for="choice">Choice</label><select id="choice"><option value="yes">Yes</option></select><input type="file" id="resume" accept=".pdf"><input type="hidden" value="SECRET"></form>')
        if mode=='workday':
            if '/wday/cxs/' in str(request.url):return httpx.Response(200,json={'jobPostingInfo':{'title':'ASIC Engineer','jobDescription':description}})
            return httpx.Response(200,text='<h1>loading</h1>')
        return httpx.Response(200,text=html)
    transport=httpx.MockTransport(handle)
    def client(**kw):return original(transport=transport,**kw)
    async def rejected(url):
        try:await m.read_job_source(url)
        except ValueError:return
        raise AssertionError('should reject '+url)
    with patch.object(m,'SourceClient',client),patch.object(m,'resolve_public_host',resolve):
        r=await m.read_job_source('https://generic-company.example/jobs/one');assert r['title']==posting['title'] and r['structured'] and description.strip() in r['description'];assert r['url']=='https://generic-company.example/jobs/one'
        mode='redirect';r=await m.read_job_source('https://short.example/x');assert r['requestedUrl']=='https://short.example/x' and r['finalUrl']=='https://employer.example/job' and len(r['redirects'])==1
        mode='private-redirect';n=len(calls);await rejected('https://employer.example/job');assert len(calls)==n+1
        for mode in ['loop','oversize','summary','h1']:await rejected('https://employer.example/job')
        mode='h1';r=await m.read_job_source('https://careers.telegram.example/job',restricted=False);assert r['title']=='Software Engineer'
        mode = 'private-redirect'
        with unittest.TestCase().assertRaises(ValueError):
            await m.read_job_source('https://careers.telegram.example/job', restricted=False)
        mode='comeet';assert (await m.read_job_source('https://www.comeet.com/jobs/example/vacancy'))['title']=='RTL Engineer'
        mode='workday';assert (await m.read_job_source('https://nvidia.wd5.myworkdayjobs.com/en-US/External/job/Israel/ASIC_JR123'))['title']=='ASIC Engineer'
        mode='alumni';assert (await m.read_job_source('https://alumni.technion.ac.il/jobs/software'))['title']=='Software Engineer'
        mode='augury';assert (await m.read_job_source('https://example-company.example/careers/asic-123'))['title']=='ASIC Engineer';await rejected('https://example-company.example/careers/not-the-same-job-456')
        mode='amazon';assert (await m.read_job_source('https://www.amazon.jobs/en/jobs/123/backend'))['title']=='Backend Engineer'
        mode='form';r=await m.read_application_form('https://employer.example/apply');assert r['valuesRead'] is False and len(r['fields'])==4 and 'SECRET' not in json.dumps(r)
        assert r['fields'][0]['required'] is True and r['fields'][0]['label']=='Email *'
        assert r['fields'][1]['required'] is None and r['fields'][1]['maxLength']==2000 and r['fields'][1]['tag']=='TEXTAREA'
        assert r['fields'][2]['options']==[{'value':'yes','label':'Yes','disabled':False}] and r['fields'][3]['accept']=='.pdf'
        assert r['fields'][0]['form']['action']=='https://employer.example/submit'
        mode='normal'
        for url in ['http://employer.example/job','https://localhost/job','https://127.0.0.1/job','https://[::1]/job','https://user@example.com/job','https://employer.example:8443/job','https://linkedin.com/jobs/1','https://box.local/job']:await rejected(url)
    async def mixed(*args,**kwargs):return [(socket.AF_INET,socket.SOCK_STREAM,6,'',('93.184.216.34',443)),(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',443))]
    with patch.object(asyncio.get_running_loop(),'getaddrinfo',mixed):
        try:await m.resolve_public_host('mixed.example')
        except ValueError:pass
        else:raise AssertionError('mixed private DNS allowed')
    print(json.dumps({'publicReaderBatch':'pass','networkRequests':0,'modelCalls':0,'cases':['generic-graph-type-list','pinned-TLS-host','shortlink-provenance','private-redirect','mixed-private-DNS','hop-limit','byte-limit','summary-rejected','h1-rejected','Telegram-preserved','Comeet','Workday-CXS','invalid-URLs','dedicated-alumni','dedicated-ATS-id-match','amazon-dedicated-sections']}))

class JobSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_source_readers(self):
        await main()


if __name__ == '__main__':
    unittest.main()
