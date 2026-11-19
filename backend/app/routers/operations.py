"""用户可见的应用操作查询接口。"""

from fastapi import APIRouter


router = APIRouter(prefix="/api/v1/operations", tags=["transfer-operations"])


