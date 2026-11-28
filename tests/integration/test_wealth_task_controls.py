"""持久化依赖、控制与旧银行入口约束的双库验证。"""
import pytest
from sqlalchemy import select
from tests.integration.test_wealth_bank import store, command, authorize, quoted
from tests.integration.test_wealth_instant import setup as bind_bank
from backend.app.services.bank import wealth_research as research
from backend.app.models.wealth import WealthTaskORM, WealthTaskNodeORM, WealthAuthorizationORM
from backend.app.services.orchestration.wealth import tasks
from backend.app.services.orchestration.wealth.lifecycle import tick
from backend.app.services.bank import wealth_service as bank
from backend.app.integrations.wealth_authorization import WealthPolicyError
from backend.app.integrations.bank_api import BankApiError
from backend.app.domain.wealth_task import validate_graph
from backend.app.services.bank.transfer_service import BankError


def test_graph_rejects_cycles_missing_dependencies_unregistered_tools():
    valid=[{'node_id':'a','kind':'READ_FACTS','depends_on':[],'completion_condition':'fact'}]
    validate_graph(valid)
    for nodes in [[{**valid[0],'depends_on':['missing']}], [{**valid[0],'depends_on':['a']}],
                  [{**valid[0],'kind':'EXEC_SQL'}], [valid[0],valid[0]]]:
        with pytest.raises(ValueError): validate_graph(nodes)


class Bank:
    async def query(self, user, op):
        # 真正HTTP结果失联时不假造订单，后续同号提交测试另行覆盖。
        raise BankApiError('无订单', 'NOT_FOUND', 404)


class DirectBank:
    def __init__(self, db): self.db=db; self.submissions=0
    async def query(self, user, op):
        try: return bank.order_view(await bank.owned_order(self.db,user,op))
        except BankError as error: raise BankApiError(error.message,error.code,error.status_code) from error
    async def submit(self, user, cmd, aid):
        self.submissions+=1
        return (await bank.accept_many(self.db,user,[(cmd,aid)]))[0]

    async def call(self, method, path, payload):
        assert method=='POST' and path=='/assets'
        return await bank.assets(self.db,payload['subject_user_id'],account_id=payload['account_id'])


@pytest.mark.asyncio
async def test_rollback_requires_new_preview_and_preserves_submitted_order(store, monkeypatch):
    async with store() as db:
        await bind_bank(db, monkeypatch)
        context = (await research.selected(db, 'U1')).context_id
        original = await quoted(db, command('rollback-original'))
        task = await tasks.create_command(db, 'U1', 'rollback-session', context, original)
        aid=await authorize(db,original)
        api=DirectBank(db)
        for _ in range(2):await tick(db,task['task_id'],api)
        rolled=await tasks.control(db,'U1',task['task_id'],'rollback',
            {'expected_version':1,'request_id':'rollback-unsubmitted'})
        assert rolled['status']=='PAUSED' and rolled['waiting_reason']=='NEW_PREVIEW_REQUIRED'
        assert (await db.get(WealthAuthorizationORM,aid)).status=='EXPIRED'
        for _ in range(3):await tick(db,task['task_id'],api)
        assert api.submissions==0
        changed = await quoted(db, command('rollback-new-preview', amount=30_000))
        revised=await tasks.revise_command(db,'U1',task['task_id'],rolled['version'],changed)
        assert revised['status']=='PAUSED'
        await authorize(db,changed)
        resumed=await tasks.control(db,'U1',task['task_id'],'resume',
            {'expected_version':revised['version'],'request_id':'rollback-resume'})
        for _ in range(4):await tick(db,task['task_id'],api)
        assert api.submissions==1
        order=await bank.owned_order(db,'U1',changed.operation_id)
        assert order.amount_fen==30000
        with pytest.raises(WealthPolicyError) as submitted:
            await tasks.control(db,'U1',task['task_id'],'rollback',
                {'expected_version':resumed['version'],'request_id':'rollback-after-submitted'})
        assert submitted.value.code=='RECONCILIATION_REQUIRED'
        await db.rollback()
        assert (await bank.owned_order(db,'U1',changed.operation_id)).status!='CANCELLED'
        assert api.submissions==1


@pytest.mark.asyncio
async def test_paused_unknown_submission_remains_queryable_after_not_found(store):
    """未知受理的404不能终止原号核对；暂停后绝不补发提交。"""
    async with store() as db:
        task = await tasks.create_command(db, 'U1', 'unknown-paused', 'legacy-v1',
            command('unknown-original-operation'))
        row = await tasks.owned(db, 'U1', task['task_id'])
        row.status = 'PAUSED'
        node = await db.scalar(select(WealthTaskNodeORM).where(
            WealthTaskNodeORM.task_id == row.task_id, WealthTaskNodeORM.kind == 'SUBMIT'))
        node.status = 'UNKNOWN'
        await db.commit()
        class MissingThenKnown:
            def __init__(self): self.queries = 0
            async def query(self, user, operation):
                assert operation == 'unknown-original-operation'
                self.queries += 1
                if self.queries < 2: raise BankApiError('暂未查到', 'NOT_FOUND', 404)
                return {'operation_id': operation, 'status': 'ACCEPTED'}
            async def submit(self, *args):
                pytest.fail('暂停的未知提交禁止补发')
        api = MissingThenKnown()
        await tick(db, row.task_id, api)
        await db.refresh(node)
        assert node.status == 'UNKNOWN' and row.status == 'PAUSED'
        await tick(db, row.task_id, api)
        await db.refresh(node)
        assert node.status == 'COMPLETED' and api.queries == 2


@pytest.mark.asyncio
async def test_cancel_submitted_task_keeps_settlement_observation(store, monkeypatch):
    async with store() as db:
        await bind_bank(db, monkeypatch)
        context = (await research.selected(db, 'U1')).context_id
        cmd = await quoted(db, command('dag-cancel-submitted-01'))
        task = await tasks.create_command(db, 'U1', 'cancel-observation', context, cmd)
        await authorize(db,cmd)
        api=DirectBank(db)
        for _ in range(3):await tick(db,task['task_id'],api)
        assert api.submissions==1
        cancelled=await tasks.control(db,'U1',task['task_id'],'cancel',
            {'request_id':'cancel-observation-01','expected_version':1})
        assert cancelled['status']=='RECONCILING'
        assert next(n for n in cancelled['nodes'] if n['kind']=='SETTLEMENT')['status']!='CANCELLED'
        await tick(db,task['task_id'],api)
        assert api.submissions==1
        assert (await bank.owned_order(db, 'U1', cmd.operation_id)).status == 'SETTLED'
    async with store() as restarted:
        api=DirectBank(restarted)
        for _ in range(3):await tick(restarted,task['task_id'],api)
        result=await tasks.view(restarted,await tasks.owned(restarted,'U1',task['task_id']))
        # The current lifecycle compacts terminal/single-order graphs into original-id receipts.
        receipt=await tasks.owned(restarted,'U1',task['task_id'])
        assert result['status']=='COMPLETED' and receipt.data['compacted'] is True
        assert receipt.data['operation_ids']==[cmd.operation_id]
        assert (await bank.owned_order(restarted,'U1',cmd.operation_id)).status=='SETTLED'
        assert api.submissions==0


@pytest.mark.asyncio
async def test_scheduler_actual_dependency_submit_wait_bank_fact_and_restart(store, monkeypatch):
    async with store() as db:
        await bind_bank(db, monkeypatch)
        context = (await research.selected(db, 'U1')).context_id
        cmd = await quoted(db, command('dag-settlement-01'))
        task = await tasks.create_command(db, 'U1', 'session-dag-test', context, cmd)
        api=DirectBank(db)
        await tick(db,task['task_id'],api)
        assert api.submissions==0
        await authorize(db,cmd)
        for _ in range(3): await tick(db,task['task_id'],api)
        assert api.submissions==1
        assert (await bank.owned_order(db, 'U1', cmd.operation_id)).status == 'SETTLED'
        result = await tasks.view(db, await tasks.owned(db, 'U1', task['task_id']))
        assert next(n for n in result['nodes'] if n['kind'] == 'SUBMIT')['status'] == 'COMPLETED'
    async with store() as restarted:
        api=DirectBank(restarted)
        await tick(restarted,task['task_id'],api); await tick(restarted,task['task_id'],api)
        restored=await tasks.view(restarted,await tasks.owned(restarted,'U1',task['task_id']))
        assert restored['status']=='COMPLETED'
        assert all(n['status']=='COMPLETED' for n in restored['nodes'])
        await tick(restarted,task['task_id'],api)
        assert api.submissions==0


@pytest.mark.asyncio
async def test_pause_handoff_replay_owner_and_old_bank_write_guard(store, monkeypatch):
    monkeypatch.setenv('WEALTH_OPERATOR_USER_IDS', 'OP1,OP2')
    async with store() as db:
        await bind_bank(db, monkeypatch)
        context = (await research.selected(db, 'U1')).context_id
        cmd = await quoted(db, command('task-controlled-01'))
        task = await tasks.create_command(db, 'U1', 'session-task-test', context, cmd)
        aid=await authorize(db, cmd)
        # 顺序依赖必须完成；存在有效授权不代表整个任务依赖已满足。
        with pytest.raises(WealthPolicyError) as error: await tasks.require_write_control(db,'U1',cmd)
        assert error.value.code=='TASK_DEPENDENCY_PENDING'
        await db.rollback()
        await tick(db, task['task_id'], Bank()); await tick(db, task['task_id'], Bank())
        nodes=(await tasks.view(db, await tasks.owned(db,'U1',task['task_id'])))['nodes']
        assert all(n['status']=='COMPLETED' for n in nodes if n['kind'] in {'CONFIRM','VERIFY'})
        paused=await tasks.control(db,'U1',task['task_id'],'pause',{'request_id':'task-pause-01','expected_version':1})
        assert paused['status']=='PAUSED'
        assert await tasks.control(db,'U1',task['task_id'],'pause',{'request_id':'task-pause-01','expected_version':1})==paused
        with pytest.raises(WealthPolicyError) as error: await bank.accept_many(db,'U1',[(cmd,aid)])
        assert error.value.code=='AUTHORIZATION_EXPIRED'
        await db.rollback()
        handoff=await tasks.control(db,'U1',task['task_id'],'handoff',{'request_id':'task-handoff-01','expected_version':2})
        assert handoff['control_mode']=='HANDOFF_PENDING'
        claimed=await tasks.control(db,'U1',task['task_id'],'claim',{'request_id':'task-claim-01','expected_version':3},actor_id='OP1')
        assert claimed['owner_id']=='OP1' and claimed['control_mode']=='HUMAN'
        with pytest.raises(WealthPolicyError):
            await tasks.control(db,'U1',task['task_id'],'claim',{'request_id':'task-claim-02','expected_version':claimed['version']},actor_id='OP2')
        await db.rollback()
        with pytest.raises(WealthPolicyError) as error: await bank.accept_many(db,'U1',[(cmd,aid)])
        assert error.value.code=='AUTHORIZATION_EXPIRED'
        await db.rollback()
        released=await tasks.control(db,'U1',task['task_id'],'release',{'request_id':'task-release-01','expected_version':4},actor_id='OP1')
        assert released['status']=='PAUSED' and released['waiting_reason']=='REVALIDATION_REQUIRED'
        async with store() as restarted:
            restored=await tasks.view(restarted,await tasks.owned(restarted,'U1',task['task_id']))
            assert restored['control_mode']=='AGENT' and restored['version']==5
        with pytest.raises(WealthPolicyError): await tasks.owned(db,'U2',task['task_id'])


@pytest.mark.asyncio
async def test_two_operators_concurrently_claim_only_one_owner(store, monkeypatch):
    import asyncio
    monkeypatch.setenv('WEALTH_OPERATOR_USER_IDS','OP1,OP2')
    async with store() as db:
        task=await tasks.create_command(db,'U1','race-claim-session','legacy-v1',command('race-claim-original'))
        handoff=await tasks.control(db,'U1',task['task_id'],'handoff',{'request_id':'race-claim-handoff','expected_version':1})
    async def claim(actor):
        async with store() as db:
            try:
                result=await tasks.control(db,'U1',task['task_id'],'claim',
                    {'request_id':'race-claim-'+actor,'expected_version':handoff['version']},actor_id=actor)
                return result['owner_id']
            except WealthPolicyError as error:
                await db.rollback()
                assert error.code in {'STALE_TASK','HANDOFF_CONFLICT'}
                return None
    results=await asyncio.gather(claim('OP1'),claim('OP2'))
    winners=[owner for owner in results if owner]
    assert len(winners)==1
    async with store() as db:
        row=await tasks.owned(db,'U1',task['task_id'])
        assert row.owner_id==winners[0] and row.control_mode=='HUMAN' and row.version==3
