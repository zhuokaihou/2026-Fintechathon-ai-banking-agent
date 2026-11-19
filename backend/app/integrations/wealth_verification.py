"""理财复用3号统一第二因素；历史点击验证不再签发或受理。"""
import hashlib
import json


def verification_reference(rows, *, grouped=False) -> str:
    """短信绑定当前完整授权集合与摘要；改金额/版本不能复用旧挑战。"""
    if not grouped:
        return rows[0].authorization_id
    payload=sorted((r.authorization_id,r.param_digest) for r in rows)
    return "WGROUP"+hashlib.sha256(json.dumps(payload,separators=(",",":" )).encode()).hexdigest()[:56]


