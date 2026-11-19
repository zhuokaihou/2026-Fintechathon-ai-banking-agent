"""确定性资料快照和全资产消费边界；不推荐、不交易、不刷新上游。"""
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone, date
from pathlib import Path
from zoneinfo import ZoneInfo
from ...schemas.wealth_portfolio_data import RawReference, ProductFact, DailyFact, DataSnapshot, AssetModelFacts, FieldFact
from ...integrations.wealth_portfolio_data import observation, field_fact
from ...integrations.wealth_collection_cache import read_protected_json
from .wealth_portfolio import build_snapshot, SnapshotError

BUCKETS={'money_market':'cash_management','money':'cash_management','cash':'cash_management','bond':'stable','mixed':'growth','equity':'growth'}
TEXT_FIELDS=('objective','strategy','benchmark','tracking_target')


def canonical(value) -> bytes:
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf8')


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def utc(value: str) -> datetime:
    instant=datetime.fromisoformat(value.replace('Z','+00:00'))
    if instant.tzinfo is None: raise ValueError('AS_OF_TIMEZONE_REQUIRED')
    return instant.astimezone(timezone.utc)


def reference(root: Path, path: Path, function: str, kwargs=None, observed_at=None) -> RawReference:
    return RawReference(path=path.relative_to(root).as_posix(),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        function=function,kwargs=kwargs or {},observed_at=observed_at)


def missing(reason: str) -> FieldFact:
    return FieldFact(status='missing',reason=reason)


def simulated_product(row: dict, ref: RawReference, bank: bool) -> ProductFact:
    code=row['product_id'];category=row.get('category');risk=row.get('risk_level');rules=row.get('rules',{})
    fields={f:missing('not_in_saved_simulation') for f in ('issuer_raw','issuer_normalized',*TEXT_FIELDS,'formal_risk','family_id','principal_guarantee','raw_risk')}
    source_fields={'issuer_raw':'manager','benchmark':'benchmark','family_id':'fund_family_id','raw_risk':'risk_level','strategy':'investment_strategy','objective':'investment_objective'}
    # manager在此虚构产品规范明确是机构名；真实基金不复用这一映射。
    for field,key in source_fields.items():fields[field]=field_fact([observation(row.get(key),key,ref)],simulated=True)
    fields['formal_risk']=field_fact([observation(risk,'risk_level',ref)],simulated=True)
    principal=row.get('principal_guaranteed')
    if principal is None:principal=rules.get('principal_guaranteed')
    fields['principal_guarantee']=field_fact([observation(principal,'principal_guaranteed',ref)],simulated=True)
    quick=bool(rules.get('quick_redemption'))
    scope='verified';reason=None;bucket=BUCKETS.get(category)
    if bank:
        if quick and risk==1 and category=='cash' and row.get('rules_complete') is True:bucket='cash_management'
        elif quick and risk==1:
            scope='pending';bucket=None;reason='cash_management_or_complete_quick_rules_not_proven'
        elif risk==2 and category=='bond':bucket='stable'
        else:scope='policy_mismatch';bucket=None;reason='original_rating_or_attributes_not_in_two_bank_policy_types'
    elif category not in ('money','bond','mixed','equity'):
        scope='pending';bucket=None;reason='form_is_not_verified_substantive_fund_category'
    for field in ('share_class','product_version','disclosure_version'):
        fields[field]=field_fact([observation(row.get(field),field,ref)],simulated=True)
    fields['raw_category']=field_fact([observation(category,'category',ref)],simulated=True)
    return ProductFact(product_id=code,source_kind='simulated',share_class=row.get('share_class'),product_version=row.get('product_version'),
        disclosure_version=row.get('disclosure_version'),name=row.get('name'),raw_category=category,substantive_category=category if category in BUCKETS else None,
        classification_status='simulated',classification_basis='explicit_simulation_category_and_original_rules',forms={'subtype':row.get('subtype')},scope_status=scope,scope_reason=reason,bucket=bucket,fields=fields,references=[ref])


def simulated_daily(row: dict, ref: RawReference, cutoff: datetime) -> DailyFact:
    rules=row.get('rules',{});fields={}
    for field,key in [('purchase_status','purchase_paused'),('redemption_status','redeem_paused'),('purchase_minimum','min_amount_fen'),('purchase_limit','max_amount_fen')]:
        value=rules.get(key)
        if field.endswith('status'):value=None if type(value) is not bool else ('paused' if value else 'open_simulated')
        fields[field]=field_fact([observation(value,'rules.'+key,ref,unit='fen' if field in ('purchase_minimum','purchase_limit') else None)],simulated=True)
    valid=[]
    for point in row.get('history',[]):
        if point['date']>str(cutoff.astimezone(ZoneInfo('Asia/Shanghai')).date()):continue
        if not point.get('available_at') or utc(point['available_at'])>cutoff:continue
        if not point.get('published_at') or utc(point['published_at'])>cutoff:continue
        valid.append(point)
    if valid:
        latest=max(valid,key=lambda x:x['date']); fields['unit_nav']=field_fact([observation(latest['nav'],'history.nav',ref,unit='yuan_per_share',as_of=date.fromisoformat(latest['date']))],simulated=True)
    else: fields['unit_nav']=missing('no_published_simulated_nav_at_cutoff')
    return DailyFact(product_id=row['product_id'],source_kind='simulated',fields=fields,observations_cutoff=cutoff,freshness='unknown',freshness_reason='fixed_simulated_rules_not_live_status; NAV availability guarded')


def coverage(products: list[ProductFact],daily: list[DailyFact]) -> dict:
    real=[p for p in products if p.source_kind=='real']; candidates=[p for p in real if p.scope_status!='excluded']
    exists=lambda p,f: any(o.value is not None for o in p.fields[f].observations)
    text_union=[p for p in candidates if any(exists(p,f) for f in TEXT_FIELDS)]
    risk=[p for p in candidates if p.risk_evidence];family=[p for p in candidates if p.family_evidence]
    bank=[p for p in products if p.product_id.startswith('B') and p.source_kind=='simulated']
    return {'units':'real counts per share code; family groups separately; no eligibility counts',
        'directory_visible':len(real),'candidate_scope':len(candidates),'scope_verified':sum(p.scope_status=='verified' for p in real),
        'scope_pending':sum(p.scope_status=='pending' for p in real),'excluded':sum(p.scope_status=='excluded' for p in real),
        'base_categories':dict(Counter(p.substantive_category for p in real if p.scope_status=='verified')),
        'issuer_raw_union':sum(exists(p,'issuer_raw') for p in candidates),'issuer_normalized':sum(p.fields['issuer_normalized'].status=='verified' for p in candidates),
        'texts':{f:sum(exists(p,f) for p in candidates) for f in TEXT_FIELDS},'text_union':len(text_union),'issuer_text_intersection':sum(exists(p,'issuer_raw') for p in text_union),
        'nonconflicting_issuer_text_intersection':sum(p.fields['issuer_raw'].value is not None and any(p.fields[f].value is not None for f in TEXT_FIELDS) for p in candidates),
        'nonconflicting_texts':{f:sum(p.fields[f].value is not None for p in candidates) for f in TEXT_FIELDS},
        'daily_status_dates':dict(Counter(o.observed_at.date().isoformat() for d in daily if d.source_kind=='real' for o in d.fields['purchase_status'].observations if o.observed_at)),
        'risk_verified_shares':len(risk),'risk_share_channels':sum(len(p.risk_evidence) for p in risk),
        'risk_applicability_known':sum(e.applicable_from is not None for p in risk for e in p.risk_evidence),
        'family_verified_shares':len(family),'family_verified_groups':len({e.family_id for p in family for e in p.family_evidence}),
        'risk_family_intersection':len({p.product_id for p in risk}&{p.product_id for p in family}),
        'conflict_products':sum(any(f.status=='conflict' for f in p.fields.values()) for p in real),
        'conflict_fields':dict(Counter(k for p in real for k,f in p.fields.items() if f.status=='conflict')),
        'bank_original_risk':dict(Counter(str(p.fields['raw_risk'].value) for p in bank)),
        'bank_policy_status':dict(Counter(p.scope_status for p in bank)),
        'bank_details':[{'code':p.product_id,'risk':p.fields['raw_risk'].value,'scope':p.scope_status,'reason':p.scope_reason,'principal_guarantee':p.fields['principal_guarantee'].value,'bucket':p.bucket} for p in bank],
        'daily_freshness':dict(Counter(d.freshness for d in daily if d.source_kind=='real')),
        'purchase_status_observed':sum(d.fields['purchase_status'].value is not None for d in daily if d.source_kind=='real'),
        'external_requests':0,'formal_asset_source':'unavailable', 'approved_trade_product':False}


def save(snapshot: DataSnapshot, directory: Path) -> dict:
    """内容寻址，构建时间另存；已有版本损坏时拒绝覆盖。"""
    directory.mkdir(parents=True,exist_ok=True);path=directory/(snapshot.version+'.json')
    content=canonical(snapshot.model_dump(mode='json'))
    if path.exists() and path.read_bytes()!=content:raise ValueError('SNAPSHOT_VERSION_CONTENT_CONFLICT')
    if not path.exists():path.write_bytes(content)
    index={'version':snapshot.version,'sha256':hashlib.sha256(content).hexdigest(),'path':path.name}
    index_path=directory/(snapshot.version+'.index.json')
    if index_path.exists() and json.loads(index_path.read_text())!=index:raise ValueError('SNAPSHOT_INDEX_CONFLICT')
    index_path.write_bytes(canonical(index))
    (directory/'last_build.json').write_bytes(canonical({'built_at':datetime.now(timezone.utc).isoformat(),'cache_read_at':datetime.now(timezone.utc).isoformat(),**index,'coverage':snapshot.coverage}))
    return index


def read(root: Path, directory: Path, version: str) -> DataSnapshot:
    if len(version)!=64 or any(c not in '0123456789abcdef' for c in version):raise ValueError('SNAPSHOT_VERSION_INVALID')
    directory=directory.resolve();root=root.resolve()
    if not directory.is_relative_to(root/'.deps/wealth_portfolio_data'):raise ValueError('SNAPSHOT_PATH_DENIED')
    index=json.loads((directory/(version+'.index.json')).read_text())
    if index['version']!=version or index['path']!=version+'.json':raise ValueError('SNAPSHOT_VERSION_CONFLICT')
    payload=read_protected_json(root,(directory/index['path']).relative_to(root).as_posix(),index['sha256'],'.deps/wealth_portfolio_data')
    snapshot=DataSnapshot.model_validate(payload)
    # 已内容校验的v1快照保留可读；新代码不得使既有版本因适配器哈希变化失效。
    adapter=snapshot.adapter_version
    suffix=adapter.split(':')[-1]
    if snapshot.version!=version or not adapter.startswith(('portfolio-data-v1:','portfolio-derived-v1:')) or len(suffix)!=64 or any(c not in '0123456789abcdef' for c in suffix):
        raise ValueError('SNAPSHOT_VERSION_CONFLICT')
    return snapshot


async def read_asset_model_facts(source, user_id: str, product_facts: list[ProductFact] | None = None,*,from_current: bool=False) -> AssetModelFacts:
    """复用同一银行builder，不从ORM或旧context拼接资产。"""
    if source is None:raise SnapshotError('full AssetSummary source unavailable','ASSET_SUMMARY_UNAVAILABLE',503)
    reader=getattr(source,'read_from_current',source.read) if from_current else source.read
    bundle=await reader(user_id);snapshot=build_snapshot(bundle)
    unknown=[p.position_key for p in snapshot.positions if p.bucket is None]
    if product_facts is not None:
        by_id={p.product_id:p for p in product_facts}
        if len(by_id)!=len(product_facts):raise SnapshotError('ambiguous product identity')
        for position in snapshot.positions:
            fact=by_id.get(position.product_id)
            if fact is not None and fact.product_version is not None and fact.product_version!=position.product_version:
                raise SnapshotError('position and model product version mismatch')
            if fact is None or fact.bucket is None or fact.scope_status!='verified':unknown.append(position.position_key)
    unknown=sorted(set(unknown))
    provenance=bundle.get('assessment_provenance',{})
    allowed={'source','version','read_at','observed_at'}
    if set(provenance)-allowed:raise SnapshotError('assessment provenance fields unsupported')
    for key in ('read_at','observed_at'):
        if provenance.get(key):utc(provenance[key])
    if provenance.get('version') is not None and (type(provenance['version']) not in (int,str) or provenance['version'] in ('',0)):
        raise SnapshotError('assessment version unavailable or malformed')
    if provenance.get('read_at') and utc(provenance['read_at'])!=snapshot.as_of:raise SnapshotError('assessment and asset read time mismatch')
    provenance={**provenance,'missing_fields':[k for k in ('source','version','read_at') if not provenance.get(k)]}
    return AssetModelFacts(snapshot=snapshot,classification_complete=not unknown,disable_eta=bool(unknown) or not snapshot.valuation_complete,
        disable_eta_reasons=([f'unclassified_position:{p}' for p in unknown]+([] if snapshot.valuation_complete else ['valuation_incomplete'])),assessment_provenance=provenance)
