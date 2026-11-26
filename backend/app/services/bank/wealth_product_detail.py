"""Read-only scoped detail: filter publication before sending data to the frontend."""
from sqlalchemy import select
from ...models.account import AccountORM
from ...models.wealth import WealthOrderORM, WealthProductVersionORM,WealthNavORM
from ...models.wealth_research import WealthResearchProductORM
from ...domain.wealth_chart import chart
from ...domain.time import utc_iso
from ...domain.wealth_paper_policy import PRICING_MODES
from datetime import datetime
from . import wealth_service as bank,wealth_research as research
from .wealth_market import HISTORY, SHARPE, data_for, enabled as market_cache_enabled, one_year_sharpe
from .account_scope import wealth_account_query
from .transfer_service import BankError


async def _owned_order_version(db, user_id, context, product_id, version):
    if version is None:
        return None
    accounts = (await wealth_account_query(db, user_id, context)).with_only_columns(AccountORM.account_id)
    owned = select(WealthOrderORM.operation_id).where(
        WealthOrderORM.user_id == user_id, WealthOrderORM.account_id.in_(accounts),
        WealthOrderORM.version_id == WealthProductVersionORM.version_id,
    ).exists()
    return await db.scalar(select(WealthProductVersionORM).where(
        WealthProductVersionORM.product_id == product_id, WealthProductVersionORM.version == version, owned,
    ))


async def _published_history(db, product_id, version):
    rows = await db.scalars(select(WealthNavORM).where(
        WealthNavORM.version_id == f'{product_id}:{version}',
    ).order_by(WealthNavORM.nav_date))
    return [{'date': row.nav_date.isoformat(), 'nav': row.price,
             'available_at': utc_iso(bank.nav_available_at(row))} for row in rows]


async def detail(db,user_id,product_id,period='1y',product_version=None):
    context=await research.selected(db,user_id)
    now=await bank.business_now(db,context.account_id if context else None)
    bound = None
    if context:
        from ...domain.wealth_bank_portfolio_bundle import authorized_dataset_keys
        row=await db.scalar(select(WealthResearchProductORM).where(WealthResearchProductORM.dataset_key==context.dataset_key,
            WealthResearchProductORM.product_id==product_id))
        if row is None:
            row=await db.scalar(select(WealthResearchProductORM).where(WealthResearchProductORM.dataset_key.in_(authorized_dataset_keys(context)),WealthResearchProductORM.product_id==product_id))
        if row is not None and (product_version is None or row.data.get('product_version') == product_version):
            metadata = row.data
            history = row.history
            rules = metadata.get('rules', {})
            simulated = metadata.get('source') != 'akshare' and not rules.get('execution_policy')
            version = metadata.get('product_version')
            data_version = row.dataset_key
        else:
            # Account scope is the same as the orders table that links here.
            bound = await _owned_order_version(db, user_id, context, product_id, product_version)
            if bound is None:
                if row is not None:
                    raise BankError('当前数据集未提供该产品版本资料', 'RULE_VERSION_CHANGED', 409)
                raise BankError('产品不在当前研究范围', 'PRODUCT_NOT_FOUND', 404)
    else:
        products = await bank.products(db, user_id, product_ids=[product_id])
        metadata = next(iter(products), None)
        if metadata is None or (product_version is not None and product_version != metadata['version']):
            legacy = await db.get(WealthProductVersionORM, f'{product_id}:{product_version}') if metadata else None
            if legacy is not None and not legacy.rules.get('dataset_id'):
                metadata = {**metadata, 'version': legacy.version, 'name': legacy.name, 'category': legacy.category,
                            'product_risk_level': legacy.risk_level, 'rules': legacy.rules}
            else:
                bound = await _owned_order_version(db, user_id, context, product_id, product_version)
                if bound is None:
                    raise BankError('产品版本不在当前范围', 'PRODUCT_NOT_FOUND', 404)
        if bound is None:
            version = metadata['version']
            rules = metadata['rules']
            simulated = True
            data_version = 'legacy-v1'
            history = await _published_history(db, product_id, version)
    if bound is not None:
        version = bound.version
        rules = bound.rules
        metadata = {**bound.disclosure, 'name': bound.name, 'category': bound.category,
                    'risk_level': bound.risk_level, 'public_risk_rating': bound.disclosure.get('issuer_risk_rating')}
        simulated = bound.disclosure.get('data_source') != 'akshare' and not rules.get('execution_policy')
        dataset_id, dataset_version = rules.get('dataset_id'), rules.get('dataset_version')
        data_version = f'{dataset_id}:{dataset_version}' if dataset_id and dataset_version else 'legacy-v1'
        history = await _published_history(db, product_id, version)
    calendar = rules.get('calendar_version', 'cn-trading-2021-2027-v1')
    history_source='existing_saved_history';history_error=None
    if bound is None and rules.get('execution_policy') and product_id.isdigit() and len(product_id)==6:
        cached=(await data_for(db,[product_id],HISTORY)).get(product_id)
        if cached:
            visible=[p for p in cached['observations'] if datetime.fromisoformat(p['available_at'])<=now]
            if len(visible)>=2:
                history=visible
                history_source='cached_eastmoney_unit_nav'
        if len(history)<2:
            history_error='HISTORY_NOT_WARMED'
    charts={key:chart(history,as_of=now,period=key,calendar_version=calendar,data_version=data_version,simulated=simulated) for key in ('1m','3m','1y')}
    for key,value in list(charts.items()):
        if len(value['points'])<2:charts[key]=None
    result=charts[period]
    published=[p for p in history if datetime.fromisoformat(p['available_at'])<=now and p['date']<=now.astimezone(bank.TZ).date().isoformat()]
    latest=max(published,key=lambda p:p['date']) if published else None
    paper=rules.get('execution_policy') if rules.get('pricing_mode') in PRICING_MODES else None
    reference=await bank.latest_nav(db,f'{product_id}:{version}',now) if paper else None
    real_product = bool(paper or not simulated)
    saved_sharpe = None
    if bound is None and real_product and len(product_id) == 6 and product_id.isdigit():
        cached = (await data_for(db, [product_id], SHARPE)).get(product_id) if market_cache_enabled() else None
        # 市场缓存没有时用随版本发布的快照，与候选卡上的数值同一来源。
        value = one_year_sharpe(product_id, cached)
        saved_sharpe = {**(cached or {}), 'value': value} if value is not None else None
    return {'product_id':product_id,'name':metadata['name'],'product_version':version,
        'identity':metadata.get('identity','真实公开基金资料＋比赛模拟交易') if paper else metadata.get('identity','虚构产品与模拟行情') if simulated else '真实基金数据／模拟资金交易环境',
        'underlying_source_kind':'real' if real_product else 'simulated','execution_source_kind':'simulated',
        'one_year_sharpe':saved_sharpe,
        'risk_source_kind':'project_policy' if paper else None,'project_policy_version':paper.get('version') if paper else None,
        'public_risk_rating':metadata.get('public_risk_rating') if paper else None,
        'public_nav_date_basis':paper['quote'].get('date_basis') if paper else None,
        'category':metadata.get('category'),'risk_level':metadata.get('risk_level',metadata.get('product_risk_level')),
        'rules':{k:rules.get(k) for k in ('min_amount_fen','max_amount_fen','holding_days','cash_business_days','confirm_business_days','cutoff','purchase_fee_rate','sales_service_fee_rate','redeem_fee_bands','quick_redemption')},'source':metadata.get('official_reference',metadata.get('source_url')),
        'as_of':utc_iso(now),'latest_nav':{'date':latest['date'],'nav':latest['nav']} if latest else None,
        'chart':result,'charts':charts,'history_source':history_source,'history_error':history_error,
        'execution_price':{'value':reference.price,'date':reference.nav_date.isoformat(),'source':'public_observed_nav_preview_only'} if reference else None,
        'simulation':simulated,'data_version':data_version}
