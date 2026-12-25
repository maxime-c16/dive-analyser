"""API endpoints for DD (Difficulty Degree) operations"""

from typing import Dict, Literal
from fastapi import APIRouter, HTTPException, Depends, Query, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.write_guard import require_owner_for_mutation
from app.services.dd_overview_service import DDOverviewService
from app.services.world_aquatics_dd import OfficialDDUndefined, calculate_official_dd, official_table
from app.services.workspace_access import require_workspace_read


router = APIRouter(prefix="/dd", tags=["dd"], dependencies=[Depends(require_owner_for_mutation), Depends(require_workspace_read)])


@router.get("/overview")
def get_dd_overview(
    diver_id: int | None = Query(None),
    scope: Literal["self", "all"] = Query("self"),
    db: Session = Depends(get_db),
) -> Dict:
    """Return a live, attempt-traceable DD view from the versioned formula."""
    return DDOverviewService(db).overview(diver_id=diver_id, scope=scope)


@router.get("/table")
def dd_table(response: Response) -> Dict:
    """Every official-formula DD at every height, for the DD lookup to keep
    offline. It changes only with the rulebook version (reference_id)."""
    response.headers["Cache-Control"] = "private, max-age=86400"
    return official_table()


@router.get("/lookup/{dive_code}/{height}")
def lookup_dd_value(
    dive_code: str,
    height: str,
) -> Dict:
    """
    Look up DD value for a specific dive code and height.

    Example: GET /api/v1/dd/lookup/101B/1m
    """
    dive_code = dive_code.strip().upper()
    height = height.strip().lower()

    try:
        result = calculate_official_dd(dive_code, height)
    except OfficialDDUndefined as error:
        raise HTTPException(
            status_code=404,
            detail={"code": "official_dd_not_defined", "message": str(error)},
        ) from error
    return result.as_dict()
