"""Existing immutable simulation material is read only and version-specific."""
import pytest
from types import SimpleNamespace
from copy import deepcopy
from datetime import datetime,timezone
from backend.app.services.bank.wealth_material import current_material
from backend.app.models.wealth_research import WealthDatasetORM,WealthResearchProductORM
from tests.integration.test_wealth_bank import store,http_store

@pytest.mark.asyncio
async def test_material_requires_exact_original_version_rules_and_grade(store):
    raw={'product_id':'S001','product_version':1,'risk_level':2,'category':'bond','kind':'open_fund','rules':{
        'dataset_id':'test-material','dataset_version':'v1'},
        'share_class':'C','fund_family_id':'declared-family','benchmark':'虚构bond基准'}
    async with store() as db:
        db.add(WealthDatasetORM(dataset_key='test-material:v1',dataset_id='test-material',version='v1',mode='synthetic',manifest={'fingerprint':'a'*64},ingested_at=datetime.now(timezone.utc)))
        await db.flush()
        db.add(WealthResearchProductORM(record_id='test-material:v1:S001',dataset_key='test-material:v1',product_id='S001',data=raw,history=[]));await db.commit()
        version=SimpleNamespace(product_id='S001',version=1,risk_level=2,category='bond',kind='open_fund',rules=raw['rules'])
        material=await current_material(db,version)
        assert material['share_class']=='C' and material['fund_family_id']=='declared-family'
        assert 'investment_strategy' not in material
        for field,bad in [('version',2),('risk_level',1),('category','mixed'),('kind','bank_wealth'),('rules',{**raw['rules'],'purchase_paused':True})]:
            changed=deepcopy(version);setattr(changed,field,bad)
            assert await current_material(db,changed)=={}

