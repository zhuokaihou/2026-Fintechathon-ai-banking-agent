import pytest
from tests.integration.test_wealth_bank import store,http_store
from tests.integration.test_wealth_real_paper_bank import BASE, initialized
from backend.app.services.bank import wealth_market as market
from backend.app.services.bank.wealth_product_detail import detail


@pytest.mark.asyncio
async def test_detail_is_published_only_and_supports_three_ranges(store,http_store):
    client,_,_=http_store
    for period in ['1m','3m','1y']:
        response=await client.get('/api/v1/wealth/products/MF002/detail',params={'period':period})
        assert response.status_code==200,response.text
        result=response.json();chart=result['chart']
        assert chart['period']==period and set(chart['metrics'])=={'nav_change','max_drawdown','volatility'}
        assert all(p['date']<'2026-09-30' for p in chart['points'])
        assert result['simulation']
        assert result['one_year_sharpe'] is None
    bad=await client.get('/api/v1/wealth/products/MF002/detail?period=all')
    assert bad.status_code==422
    absent=await client.get('/api/v1/wealth/products/OTHER/detail')
    assert absent.status_code==404


@pytest.mark.asyncio
async def test_detail_reuses_the_saved_one_year_sharpe_for_every_chart_range(store, monkeypatch):
    monkeypatch.setenv('WEALTH_MARKET_CACHE_ENABLED', 'true')
    async with store() as db:
        await initialized(db)
        snapshot = {'value': -0.25, 'observed_at': BASE.isoformat()}
        await market._save(db, '000015', market.SHARPE, snapshot, BASE, BASE)
        await db.commit()

        for period in ('1m', '3m', '1y'):
            result = await detail(db, 'U1', '000015', period)
            assert result['underlying_source_kind'] == 'real'
            assert result['one_year_sharpe'] == snapshot
