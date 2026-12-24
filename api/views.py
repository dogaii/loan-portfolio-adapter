from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from adapter.models import Portfolio


@api_view(["GET"])
def portfolios(request):
    tenant = request.user.tenant

    requested_tenant = request.query_params.get(
        "tenant_id",
        tenant.code
    )

    if requested_tenant != tenant.code:
        raise PermissionDenied(
            "You cannot access another tenant's data"
        )

    data = list(
        Portfolio.objects.filter(
            tenant=tenant
        ).values("loan_type")
    )

    return Response({
        "tenant_id": tenant.code,
        "portfolios": data
    })