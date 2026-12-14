"""Isolated first save only. No repository mutations or permanent fallback."""
import json
from copy import deepcopy
from fx_system import scenario_guard as sg
from fx_system.private_runtime import git

def first(root,previous,cache,run,receipt,reservation,anchor,prior):
    head,saved,_=sg.lineage(root,previous,cache,run,receipt,reservation)
    names=('data/latest.json','data/cache.json','data/source.json','data/api-credit-reservation.json')
    if (saved,*(git(root,'rev-parse',saved+':'+p) for p in names))!=anchor:
        raise ValueError('cutover parent changed')
    if any(k in previous or '_'+k in cache for k in ('expiry_v1',sg.KEY,'expiry_required')):
        raise ValueError('already initialized')
    src=json.loads(git(root,'show',saved+':data/source.json'))
    if (src['evaluated_at']!=previous['evaluated_at'] or int(run)<=src['run_id']
            or prior['clock']!=src['evaluated_at'] or prior['generation']!=src['run_id']
            or not isinstance(prior['expired'],dict)):
        raise ValueError('wrong state generation')
    previous['expiry_required']=True
    previous[sg.KEY]=deepcopy(prior)
    cache['_'+sg.KEY]=sg.digest(prior)
    return head

def history(root, previous, cache, run, receipt, reservation):
    git(root, 'fetch', '--no-tags', '--depth=1', 'origin', 'refs/heads/work-reports', timeout=120)
    doc = json.loads(git(root, 'show', 'FETCH_HEAD:research/20261214/phase-3-round-69/CUTOVER.json'))
    if sg.digest(doc) != '5cebb21763d565b03eb46a58e509cfea9146026bcff189d261bb794c6ddcdbc0':
        raise ValueError('cutover input changed')
    return first(root, previous, cache, run, receipt, reservation, tuple(doc['anchor']), doc['prior'])
