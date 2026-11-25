from dataclasses import replace
import time
import pytest
from sqlalchemy import select,func
from tests.integration.test_task_transfer_flow import db
from backend.app.services.ai import task_presentation as presentation,task_flow,execution_queue as queue
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.schemas.nova import PageContext
from backend.app.services.bank import nova_conversations as chats
from backend.app.models.nova_task import NovaSessionORM
from backend.app.models.nova_execution import NovaExecutionORM
from backend.app.models.nova_conversation import NovaConversationMessageORM
from backend.app.models.account import AccountORM


async def seed(db,lease=0):
    conversation=await chats.create(db,'U1')
    session=conversation['session_id']
    db.add(NovaSessionORM(session_id=session,user_id='U1',state={'tasks':[], 'calendar_tasks':[
        {'entry_id':'calendar-draft','origin_request_id':'initial-request','closed':False,
         'prefill':{'title':'测试日程'},'timezone':'Asia/Shanghai','event_id':None}]}))
    db.add(NovaExecutionORM(conversation_id=session,user_id='U1',version=1,payload_ciphertext=queue.encode({
        'queue_id':'q-test','request_id':'initial-request','status':'waiting','lease_until':lease,
        'steps':[{'goal_id':'done','status':'completed'}, {'goal_id':'current','status':'waiting'},
                 {'goal_id':'later-a','status':'pending'},{'goal_id':'later-b','status':'pending'}]})))
    await db.commit()
    return ToolContext('U1',db,PageContext(),session_id=session)


@pytest.mark.asyncio
async def test_foreign_owner_and_busy_queue_do_not_release_anything(db):
    ctx=await seed(db,lease=time.time()+120)
    with pytest.raises(chats.ConversationError):
        await presentation.release(replace(ctx,user_id='U2'),'calendar:calendar-draft','manual','foreign-request')
    await db.rollback()
    with pytest.raises(chats.ConversationError):
        await presentation.release(ctx,'calendar:calendar-draft','manual','busy-request')
    await db.rollback()
    assert not await presentation.released(ctx)
    assert queue.unpack(await queue.load(ctx))['status']=='waiting'


@pytest.mark.asyncio
async def test_unknown_or_secret_draft_never_changes_queue(db):
    ctx=await seed(db)
    for key,draft in [('calendar:missing',{}),('calendar:calendar-draft',{'code':'123456'}),('calendar:calendar-draft',{'note':'x'*13000})]:
        with pytest.raises(chats.ConversationError):
            await presentation.release(ctx,key,'manual','invalid-request',draft)
        await db.rollback()
    assert not await presentation.released(ctx)
    assert queue.unpack(await queue.load(ctx))['status']=='waiting'


@pytest.mark.asyncio
async def test_position_is_owner_scoped_and_never_adds_fake_user_message(db):
    ctx=await seed(db)
    await presentation.position(ctx,'calendar:calendar-draft','action-test-123')
    await presentation.position(ctx,'calendar:calendar-draft','action-test-123')
    rows=(await db.scalars(select(NovaConversationMessageORM))).all()
    assert len(rows)==1 and rows[0].role=='assistant'
    items=await presentation.inventory(ctx)
    assert items[0]['position']=='action-test-123'
    await presentation.release(ctx,'calendar:calendar-draft','manual','release-test')
    with pytest.raises(chats.ConversationError):
        await presentation.position(ctx,'calendar:calendar-draft','action-after-release')


@pytest.mark.asyncio
async def test_multiple_business_cards_remain_enabled_in_chat(db):
    ctx=await seed(db)
    session=await db.get(NovaSessionORM,ctx.session_id)
    session.state={**session.state,'collection_cards':[{
        'collection_id':'collection-draft','origin_request_id':'collection-request',
        'status':'DRAFT','requested_names':['王五'],'selected_payer_user_ids':[],
        'receive_account_id':'A1','amount_fen':10000,'split_equally':False,'note':'',
    }]}
    await db.commit()
    items=await presentation.inventory(ctx)
    open_items=[item for item in items if not item['finished']]
    assert {item['type'] for item in open_items}=={'calendar','collection'}
    assert all(not item.get('blocked') for item in open_items)


@pytest.mark.asyncio
async def test_partial_calendar_continuation_keeps_the_original_task_id(db):
    from backend.app.services.ai import nova
    import json
    ctx=await seed(db)
    session=await db.get(NovaSessionORM,ctx.session_id,populate_existing=True)
    session.state={**session.state,'calendar_tasks':[{'kind':'mutation','entry_id':'calendar-draft',
        'origin_request_id':'initial-request','action':'add','timezone':'Asia/Shanghai',
        'filters':{},'changes':{'title':'测试日程'},'targets':[],'snapshots':{},
        'status':'PENDING','closed':False}]}
    await db.commit()
    ctx=replace(ctx,request_id='continue-calendar',original_message='测试日程的地点在演示楼')
    result=await nova.execute_tool({'function':{'name':'manage_task_card','arguments':json.dumps({
        'card_type':'calendar','action':'update','card_id':'calendar-draft','calendar':{'set':{'location':'演示楼'}}},
        ensure_ascii=False)}},ctx)
    assert not result.get('error'),result
    session=await db.get(NovaSessionORM,ctx.session_id,populate_existing=True)
    assert len(session.state['calendar_tasks'])==1
    assert session.state['calendar_tasks'][0]['entry_id']=='calendar-draft'
    assert session.state['calendar_tasks'][0]['changes']['location']=='演示楼'


@pytest.mark.asyncio
async def test_another_same_domain_operation_keeps_both_calendar_cards(db):
    from backend.app.services.ai import nova
    import json
    ctx=await seed(db)
    proposal=await nova.execute_tool({'function':{'name':'manage_task_card','arguments':json.dumps({
        'card_type':'calendar','action':'create','calendar':{'action':'add','set':{
            'title':'另一条日程','start_date':'2026-11-26','start_time':'12:00'}}})}},
        replace(ctx,request_id='new-calendar',original_message='新建另一条日程'))
    assert not proposal.get('error'),proposal
    assert proposal['card']['fields']['title']=='另一条日程'
    session=await db.get(NovaSessionORM,ctx.session_id,populate_existing=True)
    assert len(session.state['calendar_tasks'])==2
    assert session.state['calendar_tasks'][0]['entry_id']=='calendar-draft'


@pytest.mark.asyncio
async def test_completed_task_draft_flush_does_not_block_next_chat(db, monkeypatch):
    ctx=await seed(db)

    async def completed_inventory(_ctx):
        return [{'key':'shop:completed-order','finished':True,'released':None}]

    monkeypatch.setattr(presentation,'inventory',completed_inventory)
    assert await presentation.save_draft(ctx,'shop:completed-order',{'productId':'cake','quantity':'1'}) == {
        'saved':False,'reason':'task_finished'}
    _, state = await task_flow.load(ctx)
    assert not state.get('input_drafts')


@pytest.mark.asyncio
async def test_multiple_transfer_cards_remain_individually_actionable(db, monkeypatch):
    from backend.app.services.ai import nova_session_view as session_view

    ctx = await seed(db)
    session = await db.get(NovaSessionORM, ctx.session_id)
    session.state = {'tasks': []}
    await db.commit()

    async def transfer_view(_db, _user_id, _session_id):
        return {'transfer_tasks': [
            {'chat_task_id': 'first', 'origin_request_id': 'first-request',
             'recipient': '王五', 'status': 'WAITING_CONFIRMATION',
             'task': {'allowed_actions': ['confirm'], 'phase': 'WAITING_CONFIRMATION'}},
            {'chat_task_id': 'second', 'origin_request_id': 'second-request',
             'recipient': '赵六', 'status': 'COLLECTING', 'task': None},
        ]}

    monkeypatch.setattr(session_view, 'get_session', transfer_view)
    cards = await presentation.inventory(ctx)
    assert [item['key'] for item in cards] == ['transfer:first', 'transfer:second']
    assert all(not item.get('blocked') for item in cards)


@pytest.mark.asyncio
async def test_confirmed_scheduled_transfer_does_not_block_shop_card(db, monkeypatch):
    from backend.app.services.ai import nova_session_view as session_view

    ctx=await seed(db)
    session=await db.get(NovaSessionORM,ctx.session_id)
    session.state={'tasks':[],'shop_tasks':[{'entry_id':'cake-draft','origin_request_id':'cake-request',
        'shop':'cake','prefill':{},'order_id':None,'closed':False}]}
    await db.commit()

    async def transfer_view(_db, _user_id, _session_id):
        return {'transfer_tasks':[{'chat_task_id':'scheduled-transfer','origin_request_id':'transfer-request',
            'status':'WAITING_EXECUTION','task':{'phase':'WAITING_EXECUTION',
                'scheduled_at':'2026-10-28T09:30:00+08:00'}}],
            'shop_tasks':[{'entry_id':'cake-draft','origin_request_id':'cake-request',
                'shop':'cake','order':None}]}

    monkeypatch.setattr(session_view,'get_session',transfer_view)
    cards=await presentation.inventory(ctx)
    assert cards[0]['finished'] is True and cards[0]['summary']=='已预约'
    assert cards[1]['finished'] is False and not cards[1].get('blocked')


def test_scheduled_transfer_form_fields_are_valid_draft_data():
    presentation.validate_draft({
        'recipient': '李四', 'amount': '100', 'executionMode': 'scheduled',
        'scheduledAt': '2026-10-28T09:30',
    })
    with pytest.raises(chats.ConversationError):
        presentation.validate_draft({'executionMode': 'scheduled', 'verification_code': '123456'})


@pytest.mark.asyncio
async def test_prepared_incoming_payment_can_still_be_handed_off(db, monkeypatch):
    from backend.app.services.ai import nova_session_view

    ctx = await seed(db)
    session = await db.get(NovaSessionORM, ctx.session_id)
    entry = {'entry_id': 'payment-draft', 'action': 'respond',
             'origin_request_id': 'incoming-payment', 'requests': [{'status': 'ACCEPTED'}]}
    session.state = {'tasks': [], 'payment_request_tasks': [entry]}
    await db.commit()

    async def view(_db, _user_id, _session_id):
        return {'payment_request_tasks': [entry]}

    monkeypatch.setattr(nova_session_view, 'get_session', view)
    receipt = await presentation.release(ctx, 'payment_request:payment-draft', 'manual', 'handoff-payment')
    assert receipt['destination'] == 'transfer'
    assert receipt['finished'] is False


@pytest.mark.asyncio
async def test_manual_transfer_handoff_returns_owner_recipient_for_page_form(db, monkeypatch):
    from backend.app.services.ai import nova_session_view as session_view

    ctx = await seed(db)
    session = await db.get(NovaSessionORM, ctx.session_id)
    session.state = {'tasks': [{'chat_task_id': 'draft-transfer', 'origin_request_id': 'transfer-request',
        'status': 'COLLECTING', 'slots': {'recipient': '李四', 'amount_fen': 10000,
            'phone': '13800000002', 'to_account': 'A003', 'from_account': 'A001'}}]}
    await db.commit()

    async def transfer_view(_db, _user_id, _session_id):
        return {'transfer_tasks': [{'chat_task_id': 'draft-transfer', 'origin_request_id': 'transfer-request',
            'recipient': '李四', 'status': 'COLLECTING', 'task': None}]}

    monkeypatch.setattr(session_view, 'get_session', transfer_view)
    # The card only ever shows the masked number; the page form needs the full one.
    result = await presentation.release(ctx, 'transfer:draft-transfer', 'manual', 'handoff-transfer',
                                        {'recipient': '李四', 'amount': '100', 'phone': '••••0002'})
    assert result['handoff'] == {'phone': '13800000002', 'to_account': 'A003'}
