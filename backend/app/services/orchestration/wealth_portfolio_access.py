"""01只读context适配；不注册公共入口、不签发购买授权。"""
from typing import Protocol

class PortfolioAccessSource(Protocol):
    async def resolve(self, user_id: str, context_id: str, *, write: bool, portfolio_id: str | None=None) -> dict: ...

def access_binding(grant: dict) -> dict:
    """只绑定身份/范围/真实切换与关联版本；编辑权限不是只读方案身份。"""
    fields = ('user_id','context_id','context_epoch','asset_scope_id','selection_version',
              'session_ref','related_task_version')
    return {**{key:grant[key] for key in fields if key in grant},'account_ids':sorted(grant['account_ids'])}

