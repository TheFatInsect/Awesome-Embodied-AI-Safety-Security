#!/usr/bin/env python3
"""Check catalog structure, identities, counts, resources and optional curation audit.

Usage: python3 scripts/validate_catalog.py [--audit data/curation/YYYY-MM-DD.json]
This is an offline integrity check; it does not assert live URL availability.
"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
import hashlib
import html
import json
from pathlib import Path
import re
import subprocess
import unicodedata
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]

def normalize_title(title):
    return ''.join(c for c in unicodedata.normalize('NFKD',html.unescape(title)).lower() if c.isalnum())

def identity_keys(title, links):
    found={'title:'+normalize_title(title)}
    for link in links:
        p=urlsplit(link);host=p.netloc.lower().removeprefix('www.');path=unquote(p.path).rstrip('/')
        if host.endswith('arxiv.org'):
            match=re.search(r'/((?:0[7-9]|[12]\d)(?:0[1-9]|1[0-2])\.\d{4,5})(?:v\d+)?(?:\.pdf)?$',path)
            if match:found.add('arxiv:'+match[1])
        elif host in ['doi.org','dx.doi.org']:
            found.add('doi:'+path.lstrip('/').lower())
        elif host=='openreview.net' and parse_qs(p.query).get('id'):
            found.add('openreview:'+parse_qs(p.query)['id'][0])
        elif host=='ieeexplore.ieee.org':
            match=re.search(r'/document/(\d+)',path)
            if match:found.add('ieee:'+match[1])
    return found

def parse_rows(text):
    result={}
    for number,line in enumerate(text.splitlines(),1):
        if not re.match(r'\| [SADB]\d+ \|',line):continue
        cells=[s.strip() for s in line.split('|')[1:-1]]
        rid=cells[0]
        assert rid not in result,f'Duplicate row ID {rid}'
        assert len(cells)==(8 if rid.startswith('A') else 9),f'{rid}: wrong table width on line {number}'
        match=re.fullmatch(r'\[(.+)\]\((https?://[^\s]+)\)',cells[1])
        assert match,f'{rid}: invalid paper link'
        links=re.findall(r'\]\(([^)]+)\)',line)
        result[rid]={'id':rid,'line':number,'cells':cells,'raw':line,'title':match[1],
            'links':links,'keys':identity_keys(match[1],links)}
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--audit',type=Path)
    args=parser.parse_args()
    text=(ROOT/'README.md').read_text()
    rows=parse_rows(text)
    assert rows,'No catalog rows'
    audit=json.loads(args.audit.read_text()) if args.audit else None
    allowed=set(audit.get('allowed_existing_crosslist',[])) if audit else {'S34','A12'}
    counts=Counter(rid[0] for rid in rows)
    names={'S':'Surveys','A':'Attacks','D':'Defenses','B':'Benchmarks'}
    for prefix,label in names.items():
        nums=sorted(int(rid[1:]) for rid in rows if rid.startswith(prefix))
        assert nums==list(range(1,len(nums)+1)),f'{label}: missing stable IDs'
        assert f'[{label} ({counts[prefix]})]' in text,f'{label}: stale navigation count'
        assert re.search(rf'\[{label}\]\(#[a-z]+\) \| {counts[prefix]} \|',text),f'{label}: stale summary count'
    assert f'**{len(rows)} categorized research entries**' in text,'Stale total count'
    assert f'{counts["S"]} related surveys and {len(rows)-counts["S"]} technical studies' in text,'Stale survey/technical count'
    for name in ['SURVEY','ATTACK','DEFENSE','BENCHMARK']:
        assert text.count(f'<!-- {name}_TABLES_START -->')==1
        assert text.count(f'<!-- {name}_TABLES_END -->')==1
    valid_scope={'S':{'Direct','Adjacent','Context'},'D':{'Direct','Adjacent','Context'},
        'B':{'Planning','Interaction','Robustness','Audit/Governance'}}
    for rid,r in rows.items():
        cells=r['cells'];prefix=rid[0]
        if prefix!='A':assert cells[4] in valid_scope[prefix],f'{rid}: invalid scope {cells[4]}'
        assert re.search(r'\b20\d\d\b',cells[3]),f'{rid}: missing year'
        assert cells[2] and 'unknown' not in cells[2].lower(),f'{rid}: missing authors'
        if re.search(r'workshop|findings|position paper|poster|companion|submission|submitted|extended abstract',cells[3],re.I):
            start=4 if prefix=='A' else 5
            assert all(v=='—' for v in cells[start:start+3]),f'{rid}: unsupported rank inheritance'
        for link in r['links']:
            if link.startswith('assets/'):
                assert (ROOT/link).is_file(),f'{rid}: missing asset {link}'
            elif not link.startswith(('https://','http://','#')):
                raise AssertionError(f'{rid}: unexpected resource URL {link}')
    # Include reviewed aliases so publisher/arXiv title changes cannot hide duplicates.
    if audit:
        for r in audit['additions']:
            assert r['id'] in rows,f"Missing addition {r['id']}"
            rows[r['id']]['keys'].update(r['identity_keys'])
    parent={rid:rid for rid in rows}
    def find(rid):
        while parent[rid]!=rid:
            parent[rid]=parent[parent[rid]];rid=parent[rid]
        return rid
    known={}
    for rid,r in rows.items():
        for key in r['keys']:
            if key in known:parent[find(rid)]=find(known[key])
            known[key]=rid
    groups=defaultdict(list)
    for rid in rows:groups[find(rid)].append(rid)
    duplicates=[sorted(ids) for ids in groups.values() if len(ids)>1]
    assert all(set(ids)==allowed for ids in duplicates),f'Unintended duplicate works: {duplicates}'
    headings=re.findall(r'^#{1,6} (.+)$',text,re.M)
    anchors={re.sub(r'[^\w\- ]','',h.lower()).replace(' ','-') for h in headings}|{'top'}
    for anchor in re.findall(r'\]\(#([^)]+)\)',text):
        assert anchor in anchors,f'Broken section anchor #{anchor}'
    if audit:
        assert hashlib.sha256(text.encode()).hexdigest()==audit['readme_sha256'],'README differs from audited version'
        original=subprocess.check_output(['git','show',audit['baseline_commit']+':README.md'],cwd=ROOT,text=True)
        assert hashlib.sha256(original.encode()).hexdigest()==audit['baseline_readme_sha256'],'Wrong baseline'
        old=parse_rows(original);updates={r['id']:r for r in audit['existing_updates']}
        for rid,r in old.items():
            assert rid in rows,f'Removed original row {rid}'
            assert rows[rid]['raw']==updates.get(rid,{}).get('rendered_row',r['raw']),f'Unexpected original-row edit {rid}'
        assert len(rows)==len(old)+len(audit['additions'])
        assert counts==audit['catalog_counts'],'Audit count mismatch'
        for r in audit['additions']:
            rid=r['id'];names=r['authors']
            expected='; '.join(names if len(names)<=8 else names[:4]+['*et al.*'])
            assert rows[rid]['cells'][2]==expected,f'{rid}: author display mismatch'
            assert r.get('verification_urls') and r.get('reason'),f'{rid}: missing primary verification/rationale'
            assert rows[rid]['raw']==r['rendered_row'],f'{rid}: audit row mismatch'
    print(json.dumps({'result':'passed','rows':len(rows),'unique_works':len(groups),'counts':dict(counts),
        'allowed_crosslists':duplicates,'audit_checked':bool(audit)},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
