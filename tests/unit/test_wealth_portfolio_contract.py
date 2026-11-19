"""A0 DTO validation only. Future fixture expectations are NOT execution tests."""
import json
from copy import deepcopy
from pathlib import Path
import pytest
from pydantic import ValidationError
from backend.app.schemas.wealth_portfolio import (PortfolioPlan, PortfolioSelection,
    CandidateGroup, ProductCandidate, RecommendationFilter, AssetSummary, PositionFact)
from tests.support.wealth_portfolio_fixtures import generate
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]/'fixtures/wealth_portfolio_contract_v1'


@pytest.mark.parametrize('change', [
    {'budget_fen':100}, {'basis_fen':True}, {'growth_ratio_ex_cash':'62.5'},
    {'growth_ratio_ex_cash':0.625}, {'as_of':'2026-10-05T04:00:00'},
    {'model_status':'researched_model'}, {'version':0}, {'growth_ratio_ex_cash':'invalid'}])
def test_plan_rejects_bad_units_unknown_fields_or_fixture_claim(change):
    data = generate()['F01']['input']['plan']; data.update(change)
    with pytest.raises(ValidationError): PortfolioPlan.model_validate(data)

def test_duplicate_families_and_bad_risk_rejected():
    group = generate()['F03']['input']['group']
    group['items'].append(deepcopy(group['items'][0]))
    with pytest.raises(ValidationError): CandidateGroup.model_validate(group)
    group['items'].pop(); group['items'][0]['share_classes'][0]['product_risk_level']=6
    with pytest.raises(ValidationError): CandidateGroup.model_validate(group)

def test_no_legacy_five_item_limit_and_unknown_value_not_zero():
    selection = PortfolioSelection.model_validate(generate()['F11']['input']['selection'])
    assert len(selection.items)==7
    summary = generate()['F10']['input']['bundle']['summary']
    assert AssetSummary.model_validate(summary).total_assets_fen is None
    summary['total_assets_fen']=800000
    with pytest.raises(ValidationError): AssetSummary.model_validate(summary)

def test_disclosure_and_product_versions_required():
    candidate = generate()['F09']['input']['family']
    del candidate['share_classes'][0]['disclosure_version']
    with pytest.raises(ValidationError): ProductCandidate.model_validate(candidate)

def test_percent_total_and_decimal_units_rejected():
    plan = generate()['F01']['input']['plan']; plan['buckets'][0]['target_ratio']='0.21'
    with pytest.raises(ValidationError): PortfolioPlan.model_validate(plan)
    selection = generate()['F11']['input']['selection']; selection['items'][0]['target_ratio_total']='50'
    with pytest.raises(ValidationError): PortfolioSelection.model_validate(selection)

