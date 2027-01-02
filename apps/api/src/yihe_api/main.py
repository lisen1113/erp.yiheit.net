"""Application entry point. Business modules are added by subsequent tasks."""

from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

from yihe_api.audit.router import router as audit_router
from yihe_api.auth.router import router as auth_router
from yihe_api.bank_accounts.router import router as bank_accounts_router
from yihe_api.bank_accounts.security_router import router as bank_security_router
from yihe_api.company_profile.router import router as company_profile_router
from yihe_api.errors import ERROR_RESPONSES, TRACE_HEADERS, install_error_handlers
from yihe_api.files.router import router as files_router
from yihe_api.master_data.contacts import router as contacts_router
from yihe_api.master_data.customer_import_router import router as customer_import_router
from yihe_api.master_data.customer_router import router as customers_router
from yihe_api.master_data.router import router as partners_router
from yihe_api.master_data.supplier_import_router import router as supplier_import_router
from yihe_api.master_data.supplier_router import router as suppliers_router
from yihe_api.pricing.router import router as pricing_router
from yihe_api.product_categories.imports import router as product_categories_router
from yihe_api.product_dedup.router import router as product_dedup_router
from yihe_api.product_descriptions.router import router as product_descriptions_router
from yihe_api.products.governance import router as products_router
from yihe_api.products.imports import router as product_import_router
from yihe_api.quotations.clause_api import router as clause_router
from yihe_api.quotations.contract_flow import router as flow_router
from yihe_api.quotations.contracts import router as contract_router
from yihe_api.quotations.conversion import router as conversion_router
from yihe_api.quotations.credit import router as credit_router
from yihe_api.quotations.joint import router as joint_router
from yihe_api.quotations.lifecycle import router as lifecycle_router
from yihe_api.quotations.low_price import router as low_router
from yihe_api.quotations.margin import router as margin_router
from yihe_api.quotations.print_api import router as print_router
from yihe_api.quotations.reservation import router as reservation_router
from yihe_api.quotations.router import router as quotation_router
from yihe_api.quotations.template_api import router as content_router
from yihe_api.rbac.organization import router as organization_router
from yihe_api.rbac.router import router as rbac_router
from yihe_api.readiness import router as readiness_router
from yihe_api.request_logs import configure_api_logging
from yihe_api.request_middleware import RequestTraceMiddleware
from yihe_api.warehouses.router import router as warehouses_router

configure_api_logging()
app = FastAPI(title="上海以和 ERP API", version="0.1.0", responses=ERROR_RESPONSES)
app.add_middleware(RequestTraceMiddleware)
install_error_handlers(app)
app.include_router(readiness_router)
app.include_router(auth_router, prefix="/api/v1/auth")
# The development proxy strips the initial /api segment.
app.include_router(auth_router, prefix="/v1/auth", include_in_schema=False)
app.include_router(rbac_router, prefix="/api/v1")
app.include_router(rbac_router, prefix="/v1", include_in_schema=False)


class HealthResponse(BaseModel):
    status: Literal["ok"]


@app.get(
    "/health",
    response_model=HealthResponse,
    operation_id="getHealth",
    tags=["system"],
    responses={200: {"headers": TRACE_HEADERS}},
)
def health() -> HealthResponse:
    return HealthResponse(status="ok")


app.include_router(audit_router, prefix="/api/v1")
app.include_router(audit_router, prefix="/v1", include_in_schema=False)

app.include_router(files_router, prefix="/api/v1")
app.include_router(files_router, prefix="/v1", include_in_schema=False)

app.include_router(partners_router, prefix="/api/v1")
app.include_router(partners_router, prefix="/v1", include_in_schema=False)

app.include_router(customer_import_router, prefix="/api/v1")
app.include_router(customer_import_router, prefix="/v1", include_in_schema=False)
app.include_router(contacts_router, prefix="/api/v1")
app.include_router(customers_router, prefix="/api/v1")
app.include_router(customers_router, prefix="/v1", include_in_schema=False)

app.include_router(supplier_import_router, prefix="/api/v1")
app.include_router(suppliers_router, prefix="/api/v1")

app.include_router(product_categories_router, prefix="/api/v1")

app.include_router(products_router, prefix="/api/v1")
app.include_router(organization_router, prefix="/api/v1")
app.include_router(content_router, prefix="/api/v1")
app.include_router(flow_router, prefix="/api/v1")
app.include_router(clause_router, prefix="/api/v1")
app.include_router(contract_router, prefix="/api/v1")
app.include_router(conversion_router, prefix="/api/v1")
app.include_router(credit_router, prefix="/api/v1")
app.include_router(reservation_router, prefix="/api/v1")
app.include_router(lifecycle_router, prefix="/api/v1")
app.include_router(margin_router, prefix="/api/v1")
app.include_router(print_router, prefix="/api/v1")
app.include_router(low_router, prefix="/api/v1")
app.include_router(joint_router, prefix="/api/v1")
app.include_router(quotation_router, prefix="/api/v1")
app.include_router(pricing_router, prefix="/api/v1")
app.include_router(product_dedup_router, prefix="/api/v1")
app.include_router(product_descriptions_router, prefix="/api/v1")
app.include_router(product_import_router, prefix="/api/v1")

app.include_router(bank_accounts_router, prefix="/api/v1")
app.include_router(bank_security_router, prefix="/api/v1")
app.include_router(warehouses_router, prefix="/api/v1")
app.include_router(company_profile_router, prefix="/api/v1")
