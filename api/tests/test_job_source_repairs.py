"""Synthetic vacancy fixtures and mocked transport. No live requests, model or writes."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from bs4 import BeautifulSoup
from app import job_sources as m

async def main(fixtures=None):
    fixtures=fixtures or {p.stem:p.read_text() for p in (Path(__file__).parent/'fixtures/career-reader').glob('*.html')}
    original=m.SourceClient
    page='';expected_agent=None
    async def resolve(host):return '93.184.216.34'
    async def handle(request):
        if expected_agent:
            assert request.headers.get_list('user-agent')==[expected_agent],request.headers.get_list('user-agent')
        if request.url.path=='/redirect-to-visible':return httpx.Response(302,headers={'Location':'/visible'})
        if request.url.path=='/no-location':return httpx.Response(302)
        if request.url.path=='/jobz/canonical-test':return httpx.Response(302,headers={'Location':'/jobz/landing'})
        if request.url.path=='/jobz/landing':return httpx.Response(200,text='<link rel="canonical" href="https://secrethunter.io/jobs/canonical-test">')
        return httpx.Response(200,text=page)
    def client(**kw):return original(transport=httpx.MockTransport(handle),**kw)
    actual=[]
    with patch.object(m,'SourceClient',client),patch.object(m,'resolve_public_host',resolve):
        cases = [
            ('hebrew-visible', 'סטודנט/ית לבדיקות תוכנה', False),
            ('english-visible', 'Student Monitoring Analyst', False),
            ('microdata-visible-title', 'Manual Software Tester', True),
            ('microdata-meta-title', 'IT Support Specialist', True),
        ]
        for name, title, structured in cases:
            page=fixtures[name]
            r=await m.read_job_source('https://employer.example/job/123')
            assert r['title']==title,(name,r['title'])
            assert r['section'] and r['structured']==structured and len(r['description'])>200,(name,r)
            assert r['titleSource'] and r['jdSource']
            actual.append({'fixture':name,'title':r['title'],'structured':r['structured'],'jdChars':len(r['description'])})
        expected_agent='Googlebot'
        async with m.SourceClient(headers=m.SCRAPE_HEADERS) as c:
            await c.get('https://employer.example/job/123',headers=m.SECRETHUNTER_CRAWLER_HEADERS)
        expected_agent=None
        description='Responsibilities: build backend systems. Requirements: 3 years of experience. '*15
        posting={'@type':'JobPosting','title':'Backend Engineer','description':description,'hiringOrganization':{'name':'Original Company'},'validThrough':'2030-01-01'}
        page='<title>Backend Engineer</title><h1>Backend Engineer</h1><script type="application/ld+json">'+json.dumps(posting)+'</script><article>'+description+'</article>'
        r=await m.read_job_source('https://employer.example/job/123')
        assert r['structured'] and r['company']=='Original Company' and r['validThrough']=='2030-01-01' and 'JSON-LD' in r['jdSource'],r
        expected_agent='Googlebot'
        r=await m.read_job_source('https://secrethunter.io/jobz/abc')
        assert r['validThrough']=='2030-01-01' and r['structured'],r
        r=await m.read_job_source('https://secrethunter.io/jobz/canonical-test')
        assert r['finalUrl']=='https://secrethunter.io/jobs/canonical-test' and len(r['redirects'])==2,r
        assert r['redirects'][0]['status']==302 and r['redirects'][1]['kind']=='canonical',r
        expected_agent=None
        assert m._secrethunter_jobposting('<script type="application/ld+json">'+json.dumps([posting,posting])+'</script>') is None
        page='<title>Known title</title><h1>Known title</h1><p>Short summary.</p>'
        try:await m.read_job_source('https://employer.example/job/123')
        except m.SourceReadGap as e:assert e.observation['observedTitle']=='Known title'
        else:raise AssertionError('partial summary accepted')
        page='<title>Known role</title><h1>Known role</h1><article>'+description+'</article>'
        try:await m.read_job_source('https://employer.example/redirect-to-visible')
        except m.SourceReadGap as e:assert e.observation['observedTitle']=='Known role'
        else:raise AssertionError('unstructured redirect accepted')
        try:await m.read_job_source('https://employer.example/no-location')
        except ValueError as e:assert 'missing Location' in str(e)
        else:raise AssertionError('missing Location accepted')
    soup=BeautifulSoup('<section itemscope itemtype="https://schema.org/JobPosting"><h1 itemprop="title">Exact job</h1><div itemprop="description">'+description+'</div><div itemprop="hiringOrganization" itemscope itemtype="https://schema.org/Organization"><meta itemprop="name" content="Company"><span itemprop="title">Not the job title</span></div></section>','lxml')
    r=m._microdata_jobposting(soup);assert r['title']=='Exact job' and r['company']=='Company',r
    assert m._microdata_jobposting(BeautifulSoup(str(soup)+str(soup),'lxml')) is None
    print(json.dumps({'repairBatch':'pass','liveRequests':0,'modelCalls':0,'syntheticPages':actual},ensure_ascii=False))

class JobSourceRepairTests(unittest.IsolatedAsyncioTestCase):
    async def test_repairs(self):
        await main()


if __name__ == '__main__':
    unittest.main()
