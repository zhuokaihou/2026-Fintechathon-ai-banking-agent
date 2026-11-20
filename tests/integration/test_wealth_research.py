"""Versioned data and cash isolation, on independently provisioned databases."""
from copy import deepcopy
import pytest
from sqlalchemy import select, func
from tests.integration.test_wealth_bank import store,http_store,assess
from backend.app.models import AccountORM
from backend.app.models.wealth_research import WealthDatasetORM
from backend.app.models.wealth import WealthPlanORM,WealthOrderORM
from backend.app.domain.wealth_analytics import metrics, correlation, concentration
from backend.app.services.bank import wealth_research as research, wealth_service as bank
from backend.app.services.bank.transfer_service import BankError


@pytest.mark.asyncio
async def test_admin_scenarios_have_actual_orders_lots_holds_and_bank_failures(store):
    from backend.app.services.bank.wealth_fixtures import initialize_all
    from backend.app.models.wealth_research import WealthContextORM
    from backend.app.models.wealth import WealthOrderORM,WealthLotORM,WealthUnitHoldORM
    from backend.app.schemas.wealth import InvestmentCommand
    from backend.app.domain.wealth_scenarios import SCENARIOS
    async with store() as db:
        results=await initialize_all(db)
        assert len(results)==18 and all(r['ready'] for r in results)
        for r in results:
            context=await db.get(WealthContextORM,r['context_id'])
            scenario=context.data['scenario']; fixture=SCENARIOS[scenario]
            if fixture.get('seed_holding'): assert await db.scalar(select(func.count()).select_from(WealthLotORM).where(WealthLotORM.account_id==context.account_id))>0
            if fixture.get('accepted'): assert await db.scalar(select(func.count()).select_from(WealthOrderORM).where(WealthOrderORM.account_id==context.account_id))>0
            if fixture.get('seed_redemption'): assert await db.scalar(select(func.count()).select_from(WealthUnitHoldORM).join(WealthOrderORM).where(WealthOrderORM.account_id==context.account_id))>0
            if scenario in {'purchase_paused','non_open_day','insufficient_cash','assessment_expired','risk_mismatch','no_match','source_unavailable','purchase_limit'}:
                cmd=InvestmentCommand(operation_id='test-'+scenario,product_id=fixture['target'],product_version=1,disclosure_version=1,account_id=context.account_id,amount_fen=fixture.get('amount_fen',100000),direction='purchase')
                with pytest.raises((BankError,__import__('backend.app.integrations.wealth_authorization',fromlist=['WealthPolicyError']).WealthPolicyError)):
                    await bank.precheck(db,r['user_id'],cmd)
                await db.rollback()
        before=await db.scalar(select(func.count()).select_from(WealthOrderORM))
        assert all(r['ready'] for r in await initialize_all(db))
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM))==before
