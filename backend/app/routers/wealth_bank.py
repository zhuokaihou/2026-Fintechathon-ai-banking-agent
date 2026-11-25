"""4号理财内部HTTP边界；管理员能力不暴露给AI工具。"""


from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..database.connection import get_db
from ..domain.wealth import CALENDAR_VERSION
from ..domain.wealth_limits import MAX_EXECUTION_ITEMS
from ..integrations.wealth_authorization import WealthPolicyError
from ..schemas.wealth import StrictRequest, InvestmentCommand, InternalInvestmentSubmission, PlanVerification
from ..services.bank import wealth_service as bank
from ..services.bank.transfer_service import BankError
from .bank_operations import require_internal_token

router = APIRouter(prefix="/api/v1/internal/bank/wealth", tags=["internal-wealth"],
                    dependencies=[Depends(require_internal_token)])


def fail(error: BankError | WealthPolicyError) -> None:
    """保留共享结构化领域码，不暴露输入或验证凭据。"""
    raise HTTPException(error.status_code, detail={"code": error.code, "message": error.message, **getattr(error, "security_detail", {})}) from error


class Subject(StrictRequest):
    subject_user_id: str = Field(max_length=32)

class CatalogueSubject(Subject):
    facts_only: bool = Field(default=False,strict=True)
    policy_references: bool = Field(default=False,strict=True)
    product_ids: list[str] | None = Field(default=None,max_length=256)
    refresh_quotes: bool = Field(default=True, strict=True)


from ..schemas.wealth_returns import ReturnsQuery, WealthReturns


class InternalReturns(ReturnsQuery, Subject):
    pass


from ..schemas.wealth_redemption import RedemptionRequest


class InternalRedemption(RedemptionRequest, Subject):
    operation_id: str = Field(min_length=8,max_length=64,pattern=r'^[a-zA-Z0-9_-]+$')


@router.post('/redemptions/preview')
async def redemption_preview(request: InternalRedemption, db: AsyncSession = Depends(get_db)):
    from ..services.bank.wealth_redemption import convert
    try:
        return await convert(db,request.subject_user_id,RedemptionRequest.model_validate(
            request.model_dump(exclude={'subject_user_id','operation_id'})),request.operation_id)
    except BankError as error:
        fail(error)


@router.post('/returns', response_model=WealthReturns)
async def actual_returns(request: InternalReturns, db: AsyncSession = Depends(get_db)):
    from ..services.bank.wealth_returns import read
    try:
        return await read(db, request.subject_user_id, ReturnsQuery.model_validate(request.model_dump(exclude={'subject_user_id'})))
    except BankError as error:
        fail(error)


class ProductDetail(Subject):
    product_id: str = Field(min_length=1,max_length=32)
    period: str = Field(default='1y',pattern=r'^(1m|3m|1y)$')
    product_version: int | None = Field(default=None,ge=1,strict=True)


@router.post('/product-detail')
async def product_detail(request:ProductDetail,db:AsyncSession=Depends(get_db)):
    from ..services.bank.wealth_product_detail import detail
    try:return await detail(db,request.subject_user_id,request.product_id,request.period,request.product_version)
    except BankError as error:fail(error)


class Precheck(Subject):
    command: InvestmentCommand


class AssetSubject(Subject):
    account_id: str | None = Field(default=None, max_length=32)
    refresh_quotes: bool = Field(default=True, strict=True)


class Batch(Subject):
    submissions: list[InternalInvestmentSubmission] = Field(min_length=1, max_length=MAX_EXECUTION_ITEMS)


class VerifyBatch(Subject, PlanVerification):
    authorization_ids: list[str] = Field(min_length=1, max_length=MAX_EXECUTION_ITEMS)
    plan_id: str = Field(max_length=64)


class ContextChange(Subject):
    context_id: str = Field(max_length=64)
    version: int = Field(ge=1)


@router.post("/contexts")
async def contexts(request: Subject,db: AsyncSession=Depends(get_db)) -> dict:
    from ..services.bank.wealth_research import context_list
    return await context_list(db,request.subject_user_id)


@router.post("/contexts/select")
async def context_select(request: ContextChange,db: AsyncSession=Depends(get_db)) -> dict:
    from ..services.bank.wealth_research import select_context
    try: return await select_context(db,request.subject_user_id,request.context_id,request.version)
    except (BankError,WealthPolicyError) as error:
        await db.rollback(); fail(error)


@router.get("/products")
async def products(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """内部客观产品读取。"""
    return await bank.products(db)


@router.post("/assets")
async def assets(request: AssetSubject, db: AsyncSession = Depends(get_db)) -> dict:
    """内部本人银行资产事实。"""
    from ..services.bank.wealth_asset_summary import begin_read
    from ..services.bank.wealth_quotes import refresh_scope
    if request.refresh_quotes:
        await refresh_scope(db,request.subject_user_id,account_id=request.account_id)
    await begin_read(db)
    return await bank.assets(db, request.subject_user_id, request.account_id)


@router.post('/asset-summary')
async def asset_summary(request: Subject, db: AsyncSession = Depends(get_db)) -> dict:
    from ..services.bank.wealth_asset_summary import read
    from ..services.bank.wealth_quotes import refresh_scope
    await refresh_scope(db,request.subject_user_id)
    try: return await read(db, request.subject_user_id)
    except BankError as error: fail(error)


@router.post("/catalog")
async def contextual_catalog(request: CatalogueSubject, db: AsyncSession = Depends(get_db)) -> list[dict]:
    import logging
    logging.getLogger(__name__).info('Catalogue read: full=%s; selected_codes=%d',request.product_ids is None,len(request.product_ids or []))
    if request.product_ids and request.refresh_quotes:
        from ..services.bank.wealth_quotes import refresh_scope
        await refresh_scope(db,request.subject_user_id,codes=request.product_ids)
    return await bank.products(db, request.subject_user_id,facts_only=request.facts_only,policy_references=request.policy_references,product_ids=request.product_ids)


@router.post("/precheck")
async def precheck(request: Precheck, db: AsyncSession = Depends(get_db)) -> dict:
    """服务器重算估算和资格，不修改余额。"""
    try:
        from ..services.bank.wealth_quotes import refresh_scope
        await refresh_scope(db,request.subject_user_id,codes=[request.command.product_id],account_id=request.command.account_id)
        return await bank.precheck(db, request.subject_user_id, request.command)
    except (BankError, WealthPolicyError) as error:
        fail(error)


@router.post("/verify/batch")
async def batch_verify(request: VerifyBatch, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await bank.verify_authorizations(db, request.subject_user_id, request.authorization_ids, request.proof,
            method=request.method, challenge_id=request.challenge_id, plan_id=request.plan_id, version=request.version)
    except (BankError, WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post("/orders/{operation_id}/cancellation-eligibility")
async def cancellation_eligibility(operation_id: str, request: Subject, db: AsyncSession = Depends(get_db)) -> dict:
    """只读合同窗口资格，不消耗用户授权。"""
    try:
        return await bank.cancellation_eligibility(db, request.subject_user_id, operation_id)
    except (BankError, WealthPolicyError) as error:
        fail(error)


@router.post("/orders")
async def submit(request: InternalInvestmentSubmission, db: AsyncSession = Depends(get_db)) -> dict:
    """银行独立核验强授权证据后受理。"""
    try:
        result=(await bank.accept_many(db, request.subject_user_id, [(request.command, request.authorization_id)]))[0]
        from ..models.wealth_research import WealthContextORM
        from sqlalchemy import select
        ctx=await db.scalar(select(WealthContextORM).where(WealthContextORM.account_id==request.command.account_id))
        if ctx and ctx.data.get('fixture',{}).get('lose_submit_response'):
            raise HTTPException(502,detail={'code':'BANK_RESULT_UNKNOWN','message':'固定演示场景：受理后响应丢失，请按原操作号查询'})
        return result
    except (BankError, WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post("/orders/batch")
async def batch(request: Batch, db: AsyncSession = Depends(get_db)) -> list[dict]:
    """同主体纯申购组合原子占用全部预算。"""
    if any(item.subject_user_id != request.subject_user_id or item.command.direction != "purchase" for item in request.submissions):
        raise HTTPException(422, detail={"code": "INVALID_PLAN", "message": "批量受理仅支持本人纯申购"})
    try:
        return await bank.accept_many(db, request.subject_user_id, [(item.command, item.authorization_id) for item in request.submissions])
    except (BankError, WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post("/orders/{operation_id}/query")
async def query(operation_id: str, request: Subject, db: AsyncSession = Depends(get_db)) -> dict:
    """原操作号查询，不因为404更换编号重发。"""
    try:
        return bank.order_view(await bank.owned_order(db, request.subject_user_id, operation_id))
    except BankError as error:
        fail(error)


