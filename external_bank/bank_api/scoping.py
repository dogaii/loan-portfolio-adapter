from django.shortcuts import get_object_or_404
from rest_framework.exceptions import (
    PermissionDenied,
    ValidationError,
)

from bank_api.models import BankPortfolio, LoanType


def get_scoped_portfolio(request, tenant_id, loan_type):
    if not tenant_id or not loan_type:
        raise ValidationError(
            "tenant_id and loan_type are required"
        )

    if tenant_id != request.user.tenant.code:
        raise PermissionDenied(
            "You cannot access another tenant's data"
        )

    if loan_type not in LoanType.values:
        raise ValidationError("Invalid loan type")

    return get_object_or_404(
        BankPortfolio,
        tenant_id=tenant_id,
        loan_type=loan_type
    )