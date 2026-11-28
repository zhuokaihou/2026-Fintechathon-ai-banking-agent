"""理财持仓卡测试数据：供 test_nova_task_flow 复用。"""
from tests.integration.test_nova_wealth import conversation
from backend.app.models.wealth import WealthConversationORM


async def seed(db,selected=True):
    await conversation(db)
    products=[{'product_id':'P1','product_version':1,'name':'甲债券A'},{'product_id':'P2','product_version':1,'name':'乙债券A'}]
    db.add(WealthConversationORM(session_id='NW-holdings',user_id='U1',version=1,data={
        'nova_session_id':'NOVA-test-session','request_id':'old-read','context_id':'test','command':{'kind':'positions','products':[]},
        'closed':False,'view_context':{'selection_kind':'positions','visible_products':products,'selected_products':products if selected else []}}))
    await db.commit()
    return products
