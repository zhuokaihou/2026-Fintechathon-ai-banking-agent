
from backend.app.services.ai import wealth_agent as agent,wealth_steps
from backend.app.schemas import wealth_agent as wealth_schemas


def test_category_repair_does_not_change_real_names_or_purchase_requests():
    for query,kind in [('某某债券基金A','recommend'),('债券基金','purchase')]:
        intent=wealth_schemas.WealthIntent(kind=kind,product_queries=[query])
        assert agent.category_intent(intent)==intent
    assert wealth_steps.sequence('positions')==['holdings','redemption_input','trade']
