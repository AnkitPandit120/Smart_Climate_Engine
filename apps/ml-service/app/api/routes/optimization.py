from fastapi import APIRouter, HTTPException

from app.schemas.optimization import (
    OptimizationRequest,
    OptimizationResponse,
)
from app.services.optimization_service import optimization_service


router = APIRouter(
    prefix="/internal/optimization",
    tags=["Optimization"],
)


@router.post(
    "/optimize",
    response_model=OptimizationResponse,
)
def optimize_scenarios(
    request: OptimizationRequest,
):
    """Optimize intervention scenario combinations under a single currency.

    Accepted currency codes (case-insensitive): ``EUR``, ``GBP``, ``INR``, ``USD``.
    When ``structured_query.currency`` is omitted (``None``), it defaults to ``INR``.
    Scenario currencies default to ``INR`` in the ``Scenario`` schema when omitted
    and must be supported and match the resolved budget currency; otherwise the
    endpoint responds with HTTP 400.
    """

    try:
        return optimization_service.optimize(request)

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )