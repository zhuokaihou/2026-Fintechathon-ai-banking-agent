import pytest

from backend.app.services.orchestration.wealth_portfolio_candidates import CandidateError
from backend.app.services.orchestration.wealth_portfolio_lifecycle import PortfolioLifecycle
from backend.app.schemas.wealth_portfolio_lifecycle import PortfolioCreate


def lifecycle(outcomes):
    service = object.__new__(PortfolioLifecycle)
    calls = []

    async def create_once(user_id, request):
        calls.append(user_id)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    service._create = create_once
    return service, calls


@pytest.mark.asyncio
async def test_create_recalculates_once_when_facts_change_during_planning():
    service, calls = lifecycle([CandidateError('PORTFOLIO_FACTS_STALE'), 'plan'])
    assert await service.create('U1', PortfolioCreate(context_id='ctx')) == 'plan'
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_create_reports_facts_change_that_repeats_and_other_errors_immediately():
    service, calls = lifecycle([CandidateError('PORTFOLIO_FACTS_STALE'), CandidateError('PORTFOLIO_FACTS_STALE')])
    with pytest.raises(CandidateError, match='PORTFOLIO_FACTS_STALE'):
        await service.create('U1', PortfolioCreate(context_id='ctx'))
    assert len(calls) == 2
    service, calls = lifecycle([CandidateError('PORTFOLIO_CANDIDATE_SELECTION_STALE')])
    with pytest.raises(CandidateError, match='PORTFOLIO_CANDIDATE_SELECTION_STALE'):
        await service.create('U1', PortfolioCreate(context_id='ctx'))
    assert len(calls) == 1
