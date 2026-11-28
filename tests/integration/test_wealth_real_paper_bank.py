"""Actual saved public dataset through bank mapping/ledger, in two isolated DBs.

Bank authorization and supplemental publication dates are isolated fixtures.
The bundled public dataset is imported unchanged, without network calls.
"""
import json
from pathlib import Path
from datetime import datetime,timezone,timedelta
import pytest
from sqlalchemy import select,func
from tests.integration.test_wealth_bank import store,assess,authorize
from backend.app.services.bank import wealth_service as bank
from backend.app.services.bank.wealth_research import import_dataset,initialize,select_context
from backend.app.schemas.wealth import InvestmentCommand,AssessmentSubmission
from backend.app.integrations.wealth_authorization import submit_assessment,confirm_assessment,WealthPolicyError
from backend.app.domain.wealth_risk import QUESTIONS,QUESTIONNAIRE_VERSION
from backend.app.models import AccountORM,TransactionORM
from backend.app.models.wealth import WealthOrderORM,WealthCashHoldORM,WealthNavORM,WealthLotORM
from backend.app.services.bank.transfer_service import BankError

ROOT=Path(__file__).resolve().parents[2]
BASE=datetime(2026,10,13,6,tzinfo=timezone.utc)
TEST_NAV_DATE = (BASE - timedelta(days=1)).date()

async def initialized(db):
    # Historical 38-product ledger regression stays bound to its immutable
    # original versions; it does not prove current full-pool acceptance.
    payload=json.loads((ROOT/'config/wealth/paper_products_legacy_v1.json').read_text(encoding='utf8'))
    result=await import_dataset(db,payload)
    assert result['ok'],result
    ctx=await initialize(db,'U1','normal',dataset_key=result['dataset_key'])
    await select_context(db,'U1',ctx['context_id'],1)
    return payload,ctx

async def publish_test_quotes(db, dataset, codes):
    """Supply a simulated fresh observation in this test database only."""
    for product in dataset['products']:
        code = product['product_id']
        if code not in codes:
            continue
        saved = max(product['history'], key=lambda row: row['date'])
        version_id = f"{code}:{product['product_version']}"
        db.add(WealthNavORM(nav_id=f'{version_id}:{TEST_NAV_DATE}', version_id=version_id,
            nav_date=TEST_NAV_DATE, price=saved['nav'], available_at=BASE - timedelta(minutes=1)))
    await db.commit()


def cmd(code,account,key,direction='purchase',units='0.0000'):
    return InvestmentCommand(operation_id=key,direction=direction,product_id=code,product_version=1,
        disclosure_version=1,account_id=account,amount_fen=100000 if direction=='purchase' else 0,units=units)


@pytest.mark.asyncio
async def test_returns_overview_fills_only_visible_gaps_from_local_market_history(store, monkeypatch):
    from datetime import date

    from backend.app.models.wealth_research import WealthFundCacheORM
    from backend.app.schemas.wealth_returns import ReturnsQuery
    from backend.app.services.bank.wealth_market import HISTORY, key
    from backend.app.services.bank.wealth_market_coverage import holding_coverage
    from backend.app.services.bank.wealth_returns import read

    current = BASE

    async def clock(db, account_id=None):
        return current

    monkeypatch.setattr(bank, 'business_now', clock)
    query = ReturnsQuery(period='month', overview=True)
    async with store() as db:
        _, ctx = await initialized(db)
        await assess(db)
        for day in (12, 13, 14, 19):
            db.add(WealthNavORM(nav_id=f'000015:1:2026-10-{day}', version_id='000015:1',
                               nav_date=date(2026, 10, day), price='1.20000000',
                               available_at=datetime(2026, 10, day, 12, tzinfo=timezone.utc)))
        await db.commit()
        command = cmd('000015', ctx['account_id'], 'returns-market-gap')
        preview = await bank.precheck(db, 'U1', command)
        command = InvestmentCommand.model_validate(preview['command'])
        result = await bank.accept_many(db, 'U1', [(command, await authorize(db, command))])
        assert result[0]['status'] == 'SETTLED'
        current = BASE + timedelta(days=7)

    async with store() as db:
        before = (await read(db, 'U1', query))['performance']
        _, missing = await holding_coverage(db, current, date(2026, 10, 19))
        assert missing == {'000015': {date(2026, 10, 15), date(2026, 10, 16)}}
    assert before['amount_fen'] is not None and before['notice']
    assert next(p for p in before['points'] if p['date'] == '2026-10-15')['rate_percent'] is None

    async with store() as db:
        db.add(WealthFundCacheORM(cache_key=key('000015', HISTORY), code='000015', data_type=HISTORY,
            data={'observations': [
                {'date':'2026-10-15', 'nav':'1.30000000', 'available_at':current.isoformat()},
                {'date':'2026-10-16', 'nav':'1.40000000', 'available_at':(current + timedelta(days=1)).isoformat()},
                {'date':'2026-10-19', 'nav':'9.99900000', 'available_at':current.isoformat()},
            ]}, status='READY', fetched_at=current, expires_at=current, lease_until=current))
        await db.commit()

    async with store() as db:
        warmed = (await read(db, 'U1', query))['performance']
        points = {p['date']: p['rate_percent'] for p in warmed['points']}
        assert points['2026-10-15'] is not None
        assert points['2026-10-16'] is None
        assert warmed['amount_fen'] == before['amount_fen']
        assert '暂时留空' in warmed['notice']
        assert await db.get(WealthNavORM, '000015:1:2026-10-15') is None
        _, missing = await holding_coverage(db, current, date(2026, 10, 19))
        assert missing == {'000015': {date(2026, 10, 16)}}


@pytest.mark.asyncio
async def test_seven_saved_real_products_settle_and_redeem_without_future_nav(store, monkeypatch):
    async def clock(db, account_id=None):
        return BASE

    monkeypatch.setattr(bank, 'business_now', clock)
    async with store() as db:
        payload, ctx = await initialized(db)
        await assess(db)
        codes = payload['joint_samples']
        assert len(codes) == len(set(codes)) == 7
        account = await db.get(AccountORM, ctx['account_id'])
        draft = cmd(codes[0], ctx['account_id'], 'stale-paper-archive')
        with pytest.raises(BankError) as stale:
            await bank.precheck(db, 'U1', draft)
        assert stale.value.code == 'NAV_UPDATE_REQUIRED'
        assert account.balance_fen == 2_000_000
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM)) == 0
        await publish_test_quotes(db, payload, codes)
        authorized = []
        prices = {}
        for code in codes:
            draft = cmd(code, ctx['account_id'], 'paper-' + code)
            preview = await bank.precheck(db, 'U1', draft)
            assert preview['rules']['purchase_fee_rate'] == '0'
            assert preview['disclosure']['underlying_source_kind'] == 'real'
            assert preview['estimated_nav_date'] < preview['pricing_date']
            prices[draft.operation_id] = preview['estimated_nav_date']
            bound = InvestmentCommand.model_validate(preview['command'])
            authorized.append((bound, await authorize(db, bound)))

        assert account.balance_fen == 2_000_000
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM)) == 0
        accepted = await bank.accept_many(db, 'U1', authorized)
        total = 0
        for result in accepted:
            assert result['status'] == 'SETTLED'
            assert result['details']['source_nav_date'] == prices[result['operation_id']]
            actual = result['details']['actual']
            assert actual['fee_fen'] == 0
            total += actual['gross_fen'] - actual['refund_fen']
            assert (await bank.settle(db, result['operation_id'])) == result

        assert await db.scalar(select(func.count()).select_from(WealthLotORM).where(WealthLotORM.user_id == 'U1')) == 7
        assert await db.scalar(select(func.count()).select_from(TransactionORM).where(TransactionORM.type == 'investment_purchase')) == 7
        assert account.balance_fen == 2_000_000 - total
        expected = next(p['history'] for p in payload['products'] if p['product_id'] == '000015')
        assert await db.scalar(select(func.count()).select_from(WealthNavORM).where(WealthNavORM.version_id == '000015:1')) == len(expected) + 1
        assert (await db.scalar(select(func.max(WealthNavORM.nav_date)).where(WealthNavORM.version_id == '000015:1'))) == TEST_NAV_DATE
        balance = account.balance_fen
        draft = cmd('000015', ctx['account_id'], 'paper-redeem', 'redeem', '10.0000')
        preview = await bank.precheck(db, 'U1', draft)
        sell = InvestmentCommand.model_validate(preview['command'])
        done = (await bank.accept_many(db, 'U1', [(sell, await authorize(db, sell))]))[0]
        assert done['status'] == 'SETTLED'
        cash = done['details']['actual']['cash_fen']
        assert cash > 0 and account.balance_fen == balance + cash
        assert await bank.settle(db, sell.operation_id) == done
        assert account.balance_fen == balance + cash
        assert await db.scalar(select(func.count()).select_from(TransactionORM).where(TransactionORM.type == 'investment_redemption')) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('amount',[0,1,100000])
async def test_final_r2_to_saved_real_r4_rejected_before_cash_hold_even_zero_tiny(store,monkeypatch,amount):
    async def clock(db,account_id=None):return BASE
    monkeypatch.setattr(bank,'business_now',clock)
    async with store() as db:
        payload, ctx = await initialized(db)
        await publish_test_quotes(db, payload, ['020458'])
        a=await submit_assessment(db,'U1',AssessmentSubmission(questionnaire_version=QUESTIONNAIRE_VERSION,
            profile_version=1,adult=True,full_capacity=True,answers={k:1 for k,_,_ in QUESTIONS}))
        await confirm_assessment(db,'U1',a['assessment_id']);assert a['capacity_level']==2
        c=cmd('020458',ctx['account_id'],'paper-risk-'+str(amount)).model_copy(update={'amount_fen':amount})
        with pytest.raises(WealthPolicyError,match='风险'):await bank.precheck(db,'U1',c)
        with pytest.raises(WealthPolicyError,match='风险'):await bank.accept_many(db,'U1',[(c,'untrusted-proof')])
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM))==0
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM))==0
        assert (await db.get(AccountORM,ctx['account_id'])).balance_fen==2000000

@pytest.mark.asyncio
async def test_bank_public_higher_rating_or_class_conflict_not_downgraded(store,monkeypatch):
    async def clock(db,account_id=None):return BASE
    monkeypatch.setattr(bank,'business_now',clock)
    from backend.app.models.wealth import WealthProductVersionORM
    async with store() as db:
        payload, ctx = await initialized(db)
        await publish_test_quotes(db, payload, ['000015'])
        await assess(db)
        row=await db.get(WealthProductVersionORM,'000015:1')
        policy={**row.rules['execution_policy'],'public_ratings':[{'risk_level':4,'reference_sha256':'d'*64}]}
        row.rules={**row.rules,'execution_policy':policy};await db.commit()
        with pytest.raises(BankError,match='PUBLIC_HIGHER_RISK_REVIEW_REQUIRED'):
            await bank.precheck(db,'U1',cmd('000015',ctx['account_id'],'higher-risk'))
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM))==0

