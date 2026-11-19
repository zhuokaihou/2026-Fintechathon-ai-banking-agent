"""证据消费与受控当前SKU绑定；仅隔离事实，不冒称真实用户通过。"""
from copy import deepcopy
import json
import socket
import pytest
from backend.app.schemas.wealth_portfolio_data import RawReference, EvidenceRecord
from backend.app.services.orchestration.wealth_portfolio_data import reference, missing, digest, save, read, utc
from backend.app.domain.wealth_portfolio_candidates import reliable_family,ProductIndex,pipeline
from backend.app.domain.wealth_portfolio_eligibility import qualify_purchase
from backend.app.schemas.wealth_portfolio_candidates import CandidateFilter
from tests.fixtures.wealth_portfolio_candidates_v1 import fixture_pool,NOW
from tests.unit.test_wealth_portfolio_contract_alignment import current_simulation
from tests.unit.test_wealth_portfolio_data import evidence


def row(code='B013',risk=2,category='bond',kind='bank_wealth'):
    return {'product_id':code,'version':4,'name':'独立模拟SKU','kind':kind,'category':category,
        'product_risk_level':risk,'rules':{},'disclosure':{'version':3,'manager':'虚构管理机构'},
        'identity':{'product_id':code},'fund_family_id':'unsupported-common-name'}


def captured(tmp_path,raw):
    path=tmp_path/'.deps/wealth_portfolio_step08/capture.json';path.parent.mkdir(parents=True,exist_ok=True)
    capture={'schema_version':'portfolio-bank-observation-v1','source':'protected-local-bank',
        'url':'http://127.0.0.1:8010/api/v1/wealth/products','observed_at':NOW.isoformat(),
        'business_at':'2026-10-08T03:00:00Z','products':[raw]}
    path.write_bytes(json.dumps(capture).encode())
    ref=reference(tmp_path,path,'protected_bank_products',observed_at=NOW)
    return capture,ref


def test_unknown_risk_date_not_purchase_proof():
    snap,facts=fixture_pool(count=1);p=snap.products[0];p.source_kind='real'
    facts.mode='real';facts.assessment.source_kind='real'
    offer=facts.offers[p.product_id];offer.source_kind='real'
    e=p.family_evidence[0].model_copy(update={'kind':'risk','codes':[p.product_id],
        'share_classes':{p.product_id:'A'},'risk_level':2,'source_kind':'real','source_role':'seller',
        'channel':facts.channel,'family_id':None,'published_on':None,'applicable_from':None,
        'applicable_to':None,'applicability_reason':'not stated'})
    p.risk_evidence=[e];offer.risk_evidence_id=e.evidence_id
    decision=qualify_purchase(p,facts,'fixture-user',NOW)
    assert not decision.purchase_eligible and 'PRODUCT_RISK_TIME_UNPROVEN' in decision.reason_codes


