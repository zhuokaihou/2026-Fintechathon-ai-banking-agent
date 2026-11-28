from dataclasses import replace
from datetime import datetime,timezone,timedelta
import json
import pytest
from backend.app.models.nova_reference_context import NovaReferenceContextORM
from backend.app.services.ai import nova
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.services.ai.card_subscription_tools import CardArguments
from backend.app.schemas.nova import PageContext
from backend.app.services.bank import nova_reference_context as refs,nova_conversations as chats
from tests.integration.test_wealth_bank import store
from unittest.mock import AsyncMock


@pytest.mark.asyncio
async def test_owner_scoped_reference_context_retains_no_money_and_expires(store):
    async with store() as db:
        session=await chats.create(db,'U1');sid=session['session_id']
        await refs.save(db,'U1',sid,[{'name':'list_cards','result':{'data':{'items':[
            {'card_id':'C1','card_number':'****0001','balance_fen':999999,'secret':'not-kept'}]}}}]);await db.commit()
        saved=await refs.load(db,'U1',sid)
        assert saved[0]['result']['data']['items']==[{'card_id':'C1','card_number':'****0001'}]
        with pytest.raises(chats.ConversationError):await refs.load(db,'U2',sid)
        row=await db.get(NovaReferenceContextORM,sid)
        assert not row.payload_ciphertext.startswith('[')
        assert json.loads(chats._decrypt(row.payload_ciphertext))==saved
        saved[0]['saved_at']=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
        row.payload_ciphertext=chats._encrypt(json.dumps(saved));await db.commit()
        assert await refs.load(db,'U1',sid)==[]
        await chats.remove(db,'U1',sid)
        assert await db.get(NovaReferenceContextORM,sid) is None


@pytest.mark.asyncio
async def test_final_visible_turn_saves_references_and_next_tool_uses_same_order(store,monkeypatch):
    from backend.app.routers.nova import _finish,ChatRequest
    async with store() as db:
        conversation_data=await chats.create(db,'U1');sid=conversation_data['session_id']
        reply={'reply':'两张卡片','tool_calls':[{'name':'list_cards','result':{'data':{'items':[
            {'card_id':'C1','card_number':'****0001'},{'card_id':'C2','card_number':'****0002'}]}}}]}
        await _finish(ChatRequest(message='查看卡片',session_id=sid,request_id='reference-turn-1'),'U1',db,reply)
        handler=AsyncMock(return_value={'data':{'card_id':'C2'}})
        monkeypatch.setitem(nova.TOOL_REGISTRY,'get_card',{'arguments':CardArguments,'requires_identity':True,'execute':handler})
        ctx=ToolContext('U1',db,PageContext(),original_message='看第二张',session_id=sid,
            reference_results=await refs.load(db,'U1',sid))
        result=await nova.execute_tool({'function':{'name':'get_card','arguments':'{"card_id":"第二张"}'}},ctx)
        assert result['data']['card_id']=='C2'
        assert handler.await_args.args[0].card_id=='C2'
        # An internal refresh must not silently change the order the user saw.
        reordered=[{'name':'list_cards','result':{'data':{'items':[{'card_id':'C2'},{'card_id':'C1'}]}}}]
        await nova.execute_tool({'function':{'name':'get_card','arguments':'{"card_id":"第二张"}'}},
            replace(ctx,current_tool_results=reordered))
        assert handler.await_args.args[0].card_id=='C2'
        await refs.save(db,'U1',sid,[{'name':'list_cards','result':{'error':'BANK_TIMEOUT'}}]);await db.commit()
        result=await nova.execute_tool({'function':{'name':'get_card','arguments':'{"card_id":"第二张"}'}},
            replace(ctx,reference_results=await refs.load(db,'U1',sid)))
        assert result['error']=='MISSING_SELECTION' and handler.await_count==2
