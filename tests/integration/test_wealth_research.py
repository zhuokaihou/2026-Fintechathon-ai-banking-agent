"""Versioned administrator scenarios and cash isolation on disposable databases."""
import pytest
from sqlalchemy import func, select

from backend.app.domain.wealth_scenarios import SCENARIOS
from backend.app.integrations.wealth_authorization import WealthPolicyError
from backend.app.models import AccountORM, UserORM
from backend.app.models.wealth import WealthCashHoldORM, WealthLotORM, WealthOrderORM, WealthUnitHoldORM
from backend.app.models.wealth_research import WealthContextORM, WealthResearchProductORM
from backend.app.schemas.wealth import InvestmentCommand
from backend.app.services.bank import wealth_service as bank
from backend.app.services.bank.transfer_service import BankError
from backend.app.services.bank.wealth_fixtures import initialize_all
from tests.integration.test_wealth_bank import store


@pytest.mark.asyncio
async def test_admin_scenarios_have_actual_orders_lots_holds_and_bank_failures(store):
    rejected = {
        'purchase_paused': 'PRODUCT_UNAVAILABLE',
        'non_open_day': 'NON_OPEN_DAY',
        'insufficient_cash': 'INSUFFICIENT_AVAILABLE_FUNDS',
        'assessment_expired': 'RISK_ASSESSMENT_EXPIRED',
        'risk_mismatch': 'SUITABILITY_MISMATCH',
        'no_match': 'PRODUCT_UNAVAILABLE',
        'source_unavailable': 'DATA_STALE',
        'purchase_limit': 'INVALID_AMOUNT',
    }
    async with store() as db:
        results = await initialize_all(db)
        assert len(results) == 18 and all(row['ready'] for row in results)
        for row in results:
            context = await db.get(WealthContextORM, row['context_id'])
            scenario = row['scenario']
            fixture = SCENARIOS[scenario]
            account = await db.get(AccountORM, context.account_id)
            assert context.data['seeded_identity_confirmation_is_synthetic']
            assert context.data['fixture_baseline']['cash_fen'] == account.balance_fen
            orders = (await db.scalars(select(WealthOrderORM).where(WealthOrderORM.account_id == account.account_id))).all()
            if fixture.get('seed_holding'):
                lots = (await db.scalars(select(WealthLotORM).where(WealthLotORM.account_id == account.account_id))).all()
                assert len(lots) == (2 if fixture.get('second_share') else 1)
                assert all(lot.units_scaled > 0 for lot in lots)
            if fixture.get('accepted') or fixture.get('seed_holding'):
                assert orders and all(order.status == 'SETTLED' for order in orders)
            else:
                assert not orders
            if fixture.get('deferred_execution_retired'):
                assert row['deferred_execution_retired'] and context.data['deferred_execution_retired']
            if scenario in rejected:
                product = await db.get(WealthResearchProductORM, f"{context.dataset_key}:{fixture['target']}")
                cmd = InvestmentCommand(operation_id='test-'+scenario, product_id=fixture['target'],
                    product_version=product.data['product_version'], disclosure_version=product.data['disclosure_version'],
                    account_id=account.account_id, amount_fen=fixture.get('amount_fen',100000), direction='purchase')
                with pytest.raises((BankError, WealthPolicyError)) as error:
                    await bank.precheck(db, row['user_id'], cmd)
                assert error.value.code == rejected[scenario]

        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM)) == 0
        assert await db.scalar(select(func.count()).select_from(WealthUnitHoldORM)) == 0
        before = await db.scalar(select(func.count()).select_from(WealthOrderORM))
        repeated = await initialize_all(db)
        assert {row['account_id'] for row in repeated} == {row['account_id'] for row in results}
        assert all(row['ready'] and not row['created'] for row in repeated)
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM)) == before


@pytest.mark.asyncio
async def test_admin_scenarios_preserve_an_existing_unrelated_user(store):
    async with store() as db:
        db.add(UserORM(user_id='WSC01', name='Existing test user', phone='13811111111',
            id_card='existing-test-user', status='active'))
        await db.commit()
        with pytest.raises(ValueError, match='其他用户'):
            await initialize_all(db)
        assert not (await db.scalars(select(WealthContextORM).where(WealthContextORM.user_id == 'WSC01'))).all()
