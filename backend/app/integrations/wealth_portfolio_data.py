"""既有原料只读适配，不导入采集器、不访问上游。"""
import hashlib
import json
import math
from datetime import date
from ..schemas.wealth_portfolio_data import RawReference, Observation, FieldFact

PLACEHOLDERS={'','-','--','---','none','null','na','n/a','nan','暂无','暂无评级','该基金无跟踪标的','全部'}


def clean(value):
    if value is None or (isinstance(value,float) and not math.isfinite(value)):
        return None
    if isinstance(value,str):
        value=value.strip()
        if value.lower() in PLACEHOLDERS: return None
    return value


def field_fact(observations: list[Observation], *, simulated=False) -> FieldFact:
    valid=[o for o in observations if o.value is not None]
    if not valid:
        return FieldFact(status='missing',reason='no_valid_saved_field',observations=observations)
    values={json.dumps(o.value,ensure_ascii=False,sort_keys=True,allow_nan=False) for o in valid}
    units={o.unit for o in valid}
    if len(values)>1 or len(units)>1:
        return FieldFact(status='conflict',reason='unaligned_or_conflicting_saved_observations',observations=observations)
    return FieldFact(value=valid[0].value,status='simulated' if simulated else 'observed',observations=observations)


def observation(value, field: str, ref: RawReference, *, unit=None, as_of=None) -> Observation:
    raw=value
    if isinstance(raw,float) and not math.isfinite(raw): raw=str(raw)
    normalized=clean(value)
    if normalized is not None and unit in ('yuan_per_share','yuan_per_10000_shares','percent'):normalized=str(normalized)
    return Observation(value=normalized,raw_value=raw,source=ref.function,field=field,
        reference=ref,observed_at=ref.observed_at,as_of=as_of,unit=unit,
        reason='placeholder_or_missing' if clean(value) is None else None)


