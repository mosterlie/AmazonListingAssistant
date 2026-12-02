"""客户账单 (初岛物流结算清单) API

  POST /api/customer-bills/import     上传 Excel 导入 (按转单号码落库)
  GET  /api/customer-bills/by-tracking/{no}  按运单号查账单 (订单详情联动)
  GET  /api/customer-bills            账单列表 (分页/关键词)
"""
import os
import tempfile

from fastapi import APIRouter, Depends, File, Query, UploadFile, HTTPException

from server.dependencies import get_current_user
from server.services.customer_bill_service import CustomerBillService

router = APIRouter(prefix="/api/customer-bills", tags=["客户账单"])


@router.post("/import", summary="导入客户账单 Excel (初岛物流结算清单)")
async def import_customer_bill(file: UploadFile = File(...),
                               user: dict = Depends(get_current_user)):
    name = file.filename or "bill.xlsx"
    if not name.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="仅支持 .xlsx 文件")
    data = await file.read()
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="文件过大（>20MB）")
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        result = CustomerBillService.import_file(tmp_path, filename=name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"解析失败: {exc}")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)
    msg = (f"导入完成: 新增 {result['inserted']} 条 / 更新 {result['updated']} 条"
           f"（共 {result['rows']} 行，关联订单 {result['linked_orders']} 单）")
    return {"code": 0, "msg": msg, "data": result}


@router.get("/by-tracking/{tracking_no}", summary="按运单号查客户账单 (订单详情联动)")
def bill_by_tracking(tracking_no: str, user: dict = Depends(get_current_user)):
    return {"code": 0, "msg": "success", "data": CustomerBillService.by_tracking(tracking_no)}


@router.get("", summary="客户账单列表")
def list_customer_bills(page: int = Query(1, ge=1),
                        page_size: int = Query(50, ge=1, le=200),
                        keyword: str = Query("", max_length=120),
                        user: dict = Depends(get_current_user)):
    return {"code": 0, "msg": "success",
            "data": CustomerBillService.list(page=page, page_size=page_size, keyword=keyword)}
