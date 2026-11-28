"""产品查看展示卡：模型调用 get_wealth_product 成功查到一只产品后，自动在该条回复下展示产品详情卡。

展示卡不是任务卡：不经过 manage_task_card 或任务图的写卡节点，只记录“哪条回复查看了哪只产品”。
来源只取工具的实际返回结果，不取模型的文字回答；卡片显示时由前端按产品代码与版本读取银行的产品资料。
"""
import hashlib
from sqlalchemy import select
from ...models.nova_wealth_view import NovaWealthViewORM as View
from .nova_conversations import owned

TOOL = 'get_wealth_product'
PERIODS = {'1m', '3m', '1y'}


def build_views(reply: dict, request_id: str) -> list[dict]:
    views, seen = [], set()
    for index, item in enumerate(reply.get('tool_calls') or []):
        if item.get('name') != TOOL or item.get('internal'):
            continue
        result = item.get('result') or {}
        product = result.get('product') if isinstance(result, dict) else None
        if result.get('error') or result.get('data_kind') != 'wealth_product_detail' or not isinstance(product, dict):
            continue
        product_id, version = product.get('product_id'), product.get('product_version')
        if not isinstance(product_id, str) or not product_id or (version is not None and type(version) is not int):
            continue
        if (product_id, version) in seen:  # 同一回复里重复查同一只产品只展示一张
            continue
        seen.add((product_id, version))
        period = (product.get('performance') or {}).get('period')
        views.append({'view_id': '', 'request_id': request_id, 'position': index, 'product_id': product_id,
                      'product_version': version, 'name': str(product.get('name') or '')[:200],
                      'period': period if period in PERIODS else '1y'})
    return views


def _public(row: View) -> dict:
    return {'view_id': row.view_id, 'request_id': row.request_id, 'position': row.position,
            'product_id': row.product_id, 'product_version': row.product_version, 'name': row.name, 'period': row.period}


async def save(db, user_id: str, session_id: str, request_id: str | None, reply: dict) -> list[dict]:
    await owned(db, user_id, session_id)
    if not request_id:
        return []
    saved = []
    for view in build_views(reply, request_id):
        key = 'WV-' + hashlib.sha256(
            f"{user_id}:{session_id}:{request_id}:{view['product_id']}:{view['product_version']}".encode()).hexdigest()[:32]
        row = await db.get(View, key)
        if row is None:
            row = View(view_id=key, user_id=user_id, session_id=session_id, request_id=request_id,
                       position=view['position'], product_id=view['product_id'], product_version=view['product_version'],
                       name=view['name'], period=view['period'])
            db.add(row)
        saved.append(_public(row))
    await db.flush()
    return saved


async def views(db, user_id: str, session_id: str, request_id: str | None = None) -> list[dict]:
    await owned(db, user_id, session_id)
    query = select(View).where(View.user_id == user_id, View.session_id == session_id)
    if request_id is not None:
        query = query.where(View.request_id == request_id)
    rows = (await db.scalars(query.order_by(View.created_at, View.position, View.view_id))).all()
    return [_public(row) for row in rows]
