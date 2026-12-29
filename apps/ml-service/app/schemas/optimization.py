from pydantic import BaseModel, Field, field_validator

from app.schemas.query import StructuredQuery
from app.schemas.risk_analysis import RiskAnalysisResult
from app.schemas.scenario import Scenario

# Default bounds for cubic portfolio enumeration (sizes 1..3).
# At 40 scenarios: C(40, 1) + C(40, 2) + C(40, 3) = 10,700 combinations.
MAX_OPTIMIZATION_SCENARIOS = 40
MAX_OPTIMIZATION_COMBINATIONS = 10_700
MAX_COMBINATION_SIZE = 3
DEFAULT_TOP_K = 5


class OptimizationRequest(BaseModel):
    structured_query: StructuredQuery
    risk_analysis: RiskAnalysisResult
    scenarios: list[Scenario] = Field(
        max_length=MAX_OPTIMIZATION_SCENARIOS,
        description=(
            f"Candidate scenarios with unique IDs "
            f"(at most {MAX_OPTIMIZATION_SCENARIOS} by default)."
        ),
    )

    @field_validator("scenarios")
    @classmethod
    def validate_unique_scenario_ids(
        cls,
        scenarios: list[Scenario],
    ) -> list[Scenario]:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for scenario in scenarios:
            if scenario.id in seen:
                duplicates.add(scenario.id)
            else:
                seen.add(scenario.id)
        if duplicates:
            dup_list = ", ".join(sorted(duplicates))
            raise ValueError(
                f"Duplicate scenario IDs are not allowed: {dup_list}"
            )
        return scenarios


class OptimizedCombination(BaseModel):
    combination_id: str

    scenario_ids: list[str]
    scenario_names: list[str]

    total_cost: float = Field(ge=0)
    currency: str = "INR"

    estimated_flood_risk_reduction_percentage: float = Field(
        ge=0,
        le=100,
    )

    groundwater_recharge_benefit_percentage: float = Field(
        ge=0,
        le=100,
    )

    environmental_impact_score: float = Field(
        ge=0,
        le=100,
    )

    implementation_time_months: int = Field(ge=1)

    optimization_score: float = Field(
        ge=0,
        le=100,
    )

    recommendation_reason: str

    is_mock_estimate: bool = True


class OptimizationResponse(BaseModel):
    region: str
    problem_type: str

    budget: float | None
    currency: str

    combinations_evaluated: int
    optimization_weights: dict[str, float]
    recommended_combinations: list[OptimizedCombination]

    optimization_method: str
    is_mock_data: bool