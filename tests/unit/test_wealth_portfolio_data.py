"""事实边界验收：新样本独立，旧F01—F24不写入。"""
import asyncio
import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import pytest
from backend.app.schemas.wealth_portfolio_data import RawReference, EvidenceRecord
from backend.app.integrations.wealth_portfolio_data import clean, field_fact, observation
from backend.app.services.orchestration.wealth_portfolio_data import simulated_product, simulated_daily, save, read, read_asset_model_facts, utc, reference
from backend.app.services.orchestration.wealth_portfolio import SnapshotError
from tests.support.wealth_portfolio_fixtures import generate

NOW=utc('2026-10-09T05:45:00Z')

def raw_file(tmp, function='fund_overview_em',kwargs=None,rows=None):
    folder=tmp/'.deps/a1_collection/raw';folder.mkdir(parents=True,exist_ok=True)
    p=folder/'sample.json.gz';value={'function':function,'kwargs':kwargs or {'symbol':'000001'},'observed_at':'2026-10-07T05:00:00Z','records':rows or [{'基金管理人':'机构甲','基金经理人':'个人乙','投资目标':'目标正文','跟踪标的':'该基金无跟踪标的'}]}
    with gzip.open(p,'wt',encoding='utf8') as f:json.dump(value,f,ensure_ascii=False)
    return reference(tmp,p,function,value['kwargs'],utc(value['observed_at']))

def universe(code='000001',status='verified',base='mixed'):
    return {'code':code,'name':'名称A','raw_type':'混合型','base_type':base,'classification_status':status,'basis':'saved explicit','forms':'{}'}

@pytest.mark.parametrize('value',[None,'NA','nan','---',float('inf'),'该基金无跟踪标的'])
def test_placeholders(value):assert clean(value) is None


def test_conflicts_not_latest_or_lowest(tmp_path):
    ref=raw_file(tmp_path)
    fact=field_fact([observation('机构甲','基金管理人',ref),observation('机构乙','基金公司',ref)])
    assert fact.status=='conflict' and fact.value is None and len(fact.observations)==2

@pytest.mark.parametrize('risk,category,quick,scope',[(3,'mixed',False,'policy_mismatch'),(1,'cash',False,'policy_mismatch'),(2,'bond',False,'verified'),(1,'cash',True,'verified')])
def test_simulated_policy_keeps_original(tmp_path,risk,category,quick,scope):
    ref=raw_file(tmp_path);p=simulated_product({'product_id':'B017','risk_level':risk,'category':category,'rules':{'quick_redemption':{'window':'test'}} if quick else {},'rules_complete':True},ref,True)
    assert p.fields['raw_risk'].value==risk and p.scope_status==scope
    assert p.approved_trade_product is False

def test_simulated_no_future_nav(tmp_path):
    row={'product_id':'S001','history':[{'date':'2026-10-10','available_at':'2026-10-10T00:00:00Z','published_at':'2026-10-10T00:00:00Z','nav':'2'}]}
    assert simulated_daily(row,raw_file(tmp_path),NOW).fields['unit_nav'].value is None

def evidence(tmp):
    text='2026-10-01 同一基金份额类别 000001 A 000002 C 风险等级R3'
    path=tmp/'.deps/wealth_portfolio_data/public/e.txt';path.parent.mkdir(parents=True);path.write_text(text,encoding='utf8')
    ref=reference(tmp,path,'public_document',{'url':'https://seller.test/document'})
    return dict(evidence_id='fixture-proof',source_kind='real',kind='family',source_role='seller',url='https://seller.test/document',codes=['000001','000002'],share_classes={'000001':'A','000002':'C'},channel='seller.test',published_on='2026-10-01',applicable_from=None,applicable_to=None,applicability_reason='not stated',observed_at='2026-10-09T00:00:00Z',reference=ref.model_dump(mode='json'),excerpt=text,family_id='F1')


def setup_inventory(tmp):
    import sqlite3
    ref=raw_file(tmp)
    with sqlite3.connect(tmp/'.deps/a1_collection/progress.sqlite') as db:
        db.executescript('CREATE TABLE universe(code,name,raw_type,base_type,classification_status,basis,inception,forms); CREATE TABLE jobs(id,function,kwargs,raw_path,status);')
        row=universe();db.execute('INSERT INTO universe VALUES(?,?,?,?,?,?,?,?)',[row[k] for k in ('code','name','raw_type','base_type','classification_status','basis')]+[None,row['forms']])
        db.execute('INSERT INTO jobs VALUES(1,?,?,?,"success")',(ref.function,json.dumps(ref.kwargs),'raw/sample.json.gz'))
    path=tmp/'config/wealth';(path/'data').mkdir(parents=True)
    (path/'portfolio_evidence_manifest.json').write_text(json.dumps({'schema_version':'portfolio-evidence-v1','version':'1','authority_sources':{},'records':[]}))
    (path/'data/bank_products.json').write_text('[]');(path/'data/synthetic.json').write_text('{"products":[]}')


@pytest.mark.parametrize('value',[False,1.0,-1])
def test_fen_unit_strict(tmp_path,value):
    with pytest.raises(ValueError):observation(value,'min',raw_file(tmp_path),unit='fen')


