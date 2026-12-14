"""Real isolated SQLite + HTTP: four list orders, ties, numeric dates, paging."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_library_sort_orders(tmp_path):
    env = dict(PATH=os.environ['PATH'], HOME=str(tmp_path), TMPDIR=str(tmp_path),
               BLIH_DATA_DIR=str(tmp_path/'data'), BLIH_STATIC_MOTION_DIR=str(tmp_path/'static'),
               BLIH_PUBLIC_ACCOUNTS_ENABLED='false', PYTHONPATH=str(ROOT/'server'),
               PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-B', __file__, 'run'], cwd=ROOT,
                            env=env, capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr


def run():
    import socket
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.core.database import init_db, get_db
    def forbidden(*args, **kwargs):raise AssertionError('No network in list ordering contract')
    socket.socket.connect = forbidden
    init_db()
    with TestClient(create_app()) as client:
        def read(**params):
            r=client.get('/api/videos',params={'include_parts':'true','with_facets':1,**params})
            assert r.status_code==200,r.text
            return r.json()
        assert read(sort='published_asc')['items']==[]
        with get_db() as db:
            # Release dates are Unix seconds represented as strings: 10 must be after 2.
            for ident,published,saved in [(1,'2','2026-01-03'),(2,'10','2026-01-01'),(3,'10','2026-01-02'),(4,'10','2026-01-02'),(5,None,'2026-01-04')]:
                db.execute('INSERT INTO videos(id,bvid,page_number,title,url,published_at,saved_at) VALUES(?,?,1,?,\'\',?,?)',
                           (ident,f'BVSORT{ident:06d}',f'排序样例{ident}',published,saved))
        expected={'published':[4,3,2,1,5],'published_asc':[5,1,2,3,4],
                  'imported':[5,1,4,3,2],'imported_asc':[2,3,4,1,5]}
        for sort,order in expected.items():
            full=read(sort=sort);assert [v['id'] for v in full['items']]==order,(sort,full)
            assert full['total']==5
            cards=read(cards=1,sort=sort)
            assert [v['id'] for v in cards['items']]==order
            assert all('summary' not in v and 'description' not in v and 'classification' in v for v in cards['items'])
            for k in ('nodes','creators','total','has_more'):
                assert cards[k]==full[k]
            assert read(cards=1,sort=sort,limit=1,offset=1,q='样例')['items'][0]['id']==order[1]
            assert read(cards=1,node_id=9999999)['total']==0
            paged=[]
            for offset in (0,2,4):
                part=read(sort=sort,limit=2,offset=offset)
                paged.extend(v['id'] for v in part['items'])
                assert part['total']==5 and part['has_more']==(offset<4)
            assert paged==order
        first = read(cards=1, with_facets=0, with_page=1, limit=2, offset=2)
        last = read(cards=1, with_facets=0, with_page=1, limit=2, offset=4)
        assert [v['id'] for v in first['items']] == [2, 1] and first['has_more']
        assert [v['id'] for v in last['items']] == [5] and not last['has_more']
        preview = read(cards=1, facets_only=1, with_facets=0, limit=1, q='样例')
        assert preview == {**read(cards=1, q='样例'), 'items': [], 'has_more': False}
        assert [v['id'] for v in read()['items']]==expected['published']
        assert [v['id'] for v in read(sort='unexpected DESC; DROP TABLE videos')['items']]==expected['published']
        assert read(sort='imported_asc',q='排序样例3')['items'][0]['id']==3
        print('PASS empty/numeric-published/four-orders/ties/NULL/paging/default/legacy/unknown/filter')

if __name__=='__main__':run()
