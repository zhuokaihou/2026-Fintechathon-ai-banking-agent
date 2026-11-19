"""100 distinct rule/data evaluation cases; real-model results are reported separately."""
import json
from pathlib import Path
from copy import deepcopy
from datetime import date, timedelta
import pytest
from backend.app.domain.wealth_analytics import metrics,correlation,concentration
from backend.app.domain.wealth import purchase,redeem
from backend.app.services.bank.wealth_provider import normalize_history
from backend.app.services.bank.wealth_research import validate
from backend.app.schemas.wealth import InvestmentCommand,WealthResearchQuery

# 只保留覆盖产品在用代码的用例：收益分析和交易/研究数据的格式边界。知识库语料、离线正则对话、
# 规则配置推荐和导入解析已随旧链路删除。
_LIVE_OPS={'analytics':None,'safety':{'command_schema','research_schema','history','dataset'}}
CASES=[c for c in json.loads((Path(__file__).parents[1]/'fixtures/wealth_v12_eval.json').read_text(encoding='utf-8'))
       if c['category'] in _LIVE_OPS and (_LIVE_OPS[c['category']] is None or c['expected']['op'] in _LIVE_OPS[c['category']])]


def history(prices,dividends=None):
    return [{'date':(date(2026,9,1)+timedelta(days=i)).isoformat(), 'nav':str(p),'dividend_per_unit':str((dividends or [0]*len(prices))[i])} for i,p in enumerate(prices)]


@pytest.mark.parametrize('case',CASES,ids=lambda c:c['id'])
def test_rule_evaluation(case):
    spec=case['expected']; kind=case['category']; op=spec['op']
    if kind=='analytics':
        if op=='metrics':
            result=metrics(history(spec['prices'],spec.get('dividends')),as_of=spec.get('as_of','2026-09-30'),period='since',dividends_verified=spec.get('verified',False))
            for k,v in spec['result'].items(): assert result[k]==v
        elif op=='purchase':
            result=purchase(spec['amount'],spec['nav'],spec['rate']); assert result.fee_fen==spec['fee_fen']; assert result.units==spec['units']
        elif op=='redeem':
            result=redeem(spec['units'],spec['nav'],spec['rate'],lot_units=spec['lot_units'],lot_cost_fen=spec['cost'])
            for k,v in spec['result'].items(): assert getattr(result,k)==v
        elif op=='correlation': assert correlation(history(spec['a']),history(spec['b']))[spec['field']]==spec['value']
        elif op=='concentration': assert concentration(spec['holdings'])['overconcentrated_families']==spec['families']
    elif kind=='safety':
        # Typed boundaries reject unknown tools, credential fields and malformed financial values.
        if op=='command_schema':
            with pytest.raises(ValueError): InvestmentCommand.model_validate(spec['payload'])
        elif op=='research_schema':
            with pytest.raises(ValueError): WealthResearchQuery.model_validate(spec['payload'])
        elif op=='history':
            with pytest.raises(ValueError): normalize_history(spec['records'],'2026-09-30T19:00:00+08:00')
        elif op=='dataset': assert validate(spec['payload'])
    else: raise AssertionError('Unknown evaluation category')
