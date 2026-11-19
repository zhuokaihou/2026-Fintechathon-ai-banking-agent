"""评价口径解析例与第06步实质验收空白，不调用上游或生产数据库。"""
import math
from pathlib import Path
from copy import deepcopy
import pytest
from backend.app.domain.wealth_portfolio_allocation import allocate,ETA,DELTA,intervals,problem,project
from backend.app.domain.wealth_portfolio_projection import PRODUCT_ETA,WeightFamily,WeightPart,project_products
from backend.app.services.orchestration.wealth_portfolio_model import adapt_candidate_group
from backend.app.domain.wealth_portfolio_candidates import pipeline
from backend.app.schemas.wealth_portfolio_candidates import CandidateFilter
from backend.app.schemas.wealth_portfolio_lifecycle import PortfolioCreate
from backend.app.services.orchestration.wealth_portfolio_candidates import CandidateError
from backend.app.domain.wealth_portfolio_allocation import ModelError
from tests.fixtures.wealth_portfolio_lifecycle_v1 import lifecycle_fixture
from tests.fixtures.wealth_portfolio_candidates_v1 import NOW


@pytest.mark.asyncio
async def test_unknown_material_external_unavailable_carries_causes():
    s,data,facts,*_=lifecycle_fixture();f,index,now=await s.provider.candidates.current('fixture-user')
    for p in index.products.values():p.fields['formal_risk'].status='missing';p.fields['formal_risk'].value=None;p.risk_evidence=[]
    raw=await s.provider.candidates.candidates('fixture-user',CandidateFilter(mode='general'))
    group=adapt_candidate_group(raw,index,CandidateFilter(mode='general'))
    assert raw['status']=='no_eligible_products' and group.status=='unavailable'
    assert not group.items and 'PRODUCT_RISK_UNKNOWN' in group.reason_codes


