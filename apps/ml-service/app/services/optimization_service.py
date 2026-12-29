import heapq
from itertools import combinations
import math

from app.schemas.optimization import (
    DEFAULT_TOP_K,
    MAX_COMBINATION_SIZE,
    MAX_OPTIMIZATION_COMBINATIONS,
    MAX_OPTIMIZATION_SCENARIOS,
    OptimizationRequest,
    OptimizationResponse,
    OptimizedCombination,
)
from app.schemas.risk_analysis import AssessmentStatus, RiskLevel
from app.schemas.scenario import Scenario

DEFAULT_CURRENCY = "INR"
SUPPORTED_CURRENCIES = frozenset({"INR", "USD", "EUR", "GBP"})


def _is_worse_key(
    left: tuple[float, float, tuple[str, ...]],
    right: tuple[float, float, tuple[str, ...]],
) -> bool:
    """Return True if ``left`` ranks strictly worse than ``right``."""
    if left[0] != right[0]:
        return left[0] < right[0]  # lower rounded optimization score is worse
    if left[1] != right[1]:
        return left[1] > right[1]  # higher rounded total cost is worse
    return left[2] > right[2]  # lexicographically larger scenario IDs is worse


class _CandidateEntry:
    """Min-heap wrapper ordered from worst candidate to best candidate."""

    __slots__ = (
        "sort_key",
        "combo",
        "total_cost",
        "rounded_cost",
        "metrics",
        "optimization_score",
        "rounded_score",
    )

    def __init__(
        self,
        sort_key: tuple[float, float, tuple[str, ...]],
        combo: tuple[Scenario, ...],
        total_cost: float,
        rounded_cost: float,
        metrics: dict,
        optimization_score: float,
        rounded_score: float,
    ) -> None:
        self.sort_key = sort_key
        self.combo = combo
        self.total_cost = total_cost
        self.rounded_cost = rounded_cost
        self.metrics = metrics
        self.optimization_score = optimization_score
        self.rounded_score = rounded_score

    def __lt__(self, other: "_CandidateEntry") -> bool:
        return _is_worse_key(self.sort_key, other.sort_key)


class OptimizationService:

    def __init__(
        self,
        *,
        max_scenarios: int = MAX_OPTIMIZATION_SCENARIOS,
        max_combinations: int = MAX_OPTIMIZATION_COMBINATIONS,
        max_combination_size: int = MAX_COMBINATION_SIZE,
        top_k: int = DEFAULT_TOP_K,
    ) -> None:
        if max_scenarios < 0:
            raise ValueError("max_scenarios must be non-negative.")
        if max_combinations < 0:
            raise ValueError("max_combinations must be non-negative.")
        if max_combination_size < 1:
            raise ValueError("max_combination_size must be at least 1.")
        if top_k < 1:
            raise ValueError("top_k must be at least 1.")

        self.max_scenarios = max_scenarios
        self.max_combinations = max_combinations
        self.max_combination_size = max_combination_size
        self.top_k = top_k

    def _validate_scenarios(self, scenarios: list[Scenario]) -> None:
        if len(scenarios) > self.max_scenarios:
            raise ValueError(
                f"Too many scenarios ({len(scenarios)}); "
                f"maximum allowed is {self.max_scenarios}."
            )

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

        max_size = min(self.max_combination_size, len(scenarios))
        total_possible = sum(
            math.comb(len(scenarios), size)
            for size in range(1, max_size + 1)
        )
        if total_possible > self.max_combinations:
            raise ValueError(
                f"Scenario combination count ({total_possible}) exceeds "
                f"maximum allowed ({self.max_combinations})."
            )

    def optimize(self, request: OptimizationRequest) -> OptimizationResponse:
        scenarios = request.scenarios
        self._validate_scenarios(scenarios)

        budget = request.structured_query.budget
        currency = self._validate_currency(
            request.structured_query.currency,
            scenarios,
        )
        priorities = [
            p.lower()
            for p in (request.structured_query.priorities or [])
        ]

        if (
            request.risk_analysis.assessment_status == AssessmentStatus.NOT_ASSESSED
            or request.risk_analysis.risk_level == RiskLevel.UNKNOWN
            or request.risk_analysis.risk_score is None
        ):
            return OptimizationResponse(
                region=request.structured_query.region or "Unknown",
                problem_type=request.risk_analysis.problem_type,
                budget=budget,
                currency=currency,
                combinations_evaluated=0,
                optimization_weights={},
                recommended_combinations=[],
                optimization_method=(
                    "Not applicable: hazard risk is unassessed and cannot be "
                    "scored or treated as safe."
                ),
                is_mock_data=True,
            )

        # ---------------------------------------------------------
        # 1. Calculate optimization weights
        # ---------------------------------------------------------

        weights = {
            "flood": 0.35,
            "groundwater": 0.25,
            "environmental": 0.20,
            "cost": 0.10,
            "implementation": 0.10,
        }

        self._apply_priority_adjustments(weights, priorities)

        # Make sure weights are valid and sum to 1.
        weights = self._normalize_weights(weights)

        # ---------------------------------------------------------
        # 2. Evaluate combinations using a bounded top-K min-heap
        # ---------------------------------------------------------

        top_heap: list[_CandidateEntry] = []
        combinations_evaluated = 0
        max_size = min(self.max_combination_size, len(scenarios))

        for size in range(1, max_size + 1):
            for combo in combinations(scenarios, size):

                total_cost = sum(
                    scenario.estimated_cost
                    for scenario in combo
                )

                # Skip combinations above budget
                if budget is not None and total_cost > budget:
                    continue

                combinations_evaluated += 1

                metrics = self._calculate_combined_metrics(combo)

                cost_score = self._calculate_cost_score(
                    total_cost,
                    budget,
                )

                implementation_score = self._calculate_implementation_score(
                    metrics["implementation_time_months"]
                )

                optimization_score = (
                    metrics["flood_reduction"] * weights["flood"]
                    + metrics["groundwater_benefit"] * weights["groundwater"]
                    + (100 - metrics["environmental_impact"]) * weights["environmental"]
                    + cost_score * weights["cost"]
                    + implementation_score * weights["implementation"]
                )

                rounded_score = round(optimization_score, 2)
                rounded_cost = round(total_cost, 2)
                canonical_ids = tuple(
                    sorted(scenario.id for scenario in combo)
                )
                sort_key = (rounded_score, rounded_cost, canonical_ids)

                if len(top_heap) < self.top_k:
                    heapq.heappush(
                        top_heap,
                        _CandidateEntry(
                            sort_key=sort_key,
                            combo=combo,
                            total_cost=total_cost,
                            rounded_cost=rounded_cost,
                            metrics=metrics,
                            optimization_score=optimization_score,
                            rounded_score=rounded_score,
                        ),
                    )
                elif _is_worse_key(top_heap[0].sort_key, sort_key):
                    heapq.heapreplace(
                        top_heap,
                        _CandidateEntry(
                            sort_key=sort_key,
                            combo=combo,
                            total_cost=total_cost,
                            rounded_cost=rounded_cost,
                            metrics=metrics,
                            optimization_score=optimization_score,
                            rounded_score=rounded_score,
                        ),
                    )

        # ---------------------------------------------------------
        # 3. Materialize top K candidates in deterministic order
        # ---------------------------------------------------------

        top_heap.sort(reverse=True)
        recommended = [
            OptimizedCombination(
                combination_id=f"combination-{rank:03d}",
                scenario_ids=[
                    scenario.id
                    for scenario in entry.combo
                ],
                scenario_names=[
                    scenario.name
                    for scenario in entry.combo
                ],
                total_cost=entry.rounded_cost,
                currency=currency,
                estimated_flood_risk_reduction_percentage=round(
                    entry.metrics["flood_reduction"],
                    2,
                ),
                groundwater_recharge_benefit_percentage=round(
                    entry.metrics["groundwater_benefit"],
                    2,
                ),
                environmental_impact_score=round(
                    entry.metrics["environmental_impact"],
                    2,
                ),
                implementation_time_months=entry.metrics[
                    "implementation_time_months"
                ],
                optimization_score=entry.rounded_score,
                recommendation_reason=self._generate_reason(
                    combo=entry.combo,
                    total_cost=entry.total_cost,
                    currency=currency,
                    metrics=entry.metrics,
                    optimization_score=entry.optimization_score,
                    budget=budget,
                    priorities=priorities,
                ),
                is_mock_estimate=True,
            )
            for rank, entry in enumerate(top_heap, start=1)
        ]

        return OptimizationResponse(
            region=request.structured_query.region or "Unknown",
            problem_type=request.risk_analysis.problem_type,
            budget=budget,
            currency=currency,
            combinations_evaluated=combinations_evaluated,

            optimization_weights={
                key: round(value, 4)
                for key, value in weights.items()
            },

            recommended_combinations=recommended,

            optimization_method=(
                "Weighted multi-objective optimization with "
                "diminishing-return intervention effects"
            ),

            is_mock_data=True,
        )

    # =============================================================
    # COMBINED INTERVENTION EFFECTS
    # =============================================================

    def _calculate_combined_metrics(
        self,
        combo: tuple[Scenario, ...],
    ) -> dict:

        # ---------------------------------------------------------
        # Flood reduction
        #
        # Instead of:
        #
        # 35 + 20 + 30 = 85
        #
        # use diminishing returns:
        #
        # combined = 1 - (1-a)(1-b)(1-c)
        #
        # This models overlapping effects.
        # ---------------------------------------------------------

        flood_remaining = 1.0

        for scenario in combo:
            reduction = (
                scenario.estimated_flood_risk_reduction_percentage
                / 100
            )

            flood_remaining *= (1 - reduction)

        flood_reduction = (1 - flood_remaining) * 100

        # ---------------------------------------------------------
        # Groundwater benefit
        #
        # Same diminishing-return principle.
        # ---------------------------------------------------------

        groundwater_remaining = 1.0

        for scenario in combo:
            benefit = (
                scenario.groundwater_recharge_benefit_percentage
                / 100
            )

            groundwater_remaining *= (1 - benefit)

        groundwater_benefit = (
            1 - groundwater_remaining
        ) * 100

        # ---------------------------------------------------------
        # Environmental impact
        #
        # We use weighted average based on intervention count.
        # ---------------------------------------------------------

        environmental_impact = (
            sum(
                scenario.environmental_impact_score
                for scenario in combo
            )
            / len(combo)
        )

        # ---------------------------------------------------------
        # Implementation time
        #
        # For now, assume interventions can be partially parallelized.
        # The longest intervention determines the overall duration.
        # ---------------------------------------------------------

        implementation_time = max(
            scenario.implementation_time_months
            for scenario in combo
        )

        return {
            "flood_reduction": min(100, flood_reduction),
            "groundwater_benefit": min(100, groundwater_benefit),
            "environmental_impact": min(100, environmental_impact),
            "implementation_time_months": implementation_time,
        }

    # =============================================================
    # COST SCORE
    # =============================================================

    def _calculate_cost_score(
        self,
        total_cost: float,
        budget: float | None,
    ) -> float:

        if budget is None or budget <= 0:
            return 50.0

        budget_usage = total_cost / budget

        # A solution using 10% of budget gets 90.
        # A solution using 100% gets 0.
        score = (1 - budget_usage) * 100

        return max(0, min(100, score))

    # =============================================================
    # IMPLEMENTATION SCORE
    # =============================================================

    def _calculate_implementation_score(
        self,
        implementation_time_months: int,
    ) -> float:

        # 36 months is treated as the upper reference point.
        score = (
            1
            - implementation_time_months / 36
        ) * 100

        return max(0, min(100, score))

    # =============================================================
    # PRIORITIES
    # =============================================================
    
    def _apply_priority_adjustments(
        self,
        weights: dict,
        priorities: list[str],
    ):

        priority_text = " ".join(priorities)

        # Stronger emphasis for explicitly requested priorities.
        if (
            "flood" in priority_text
            or "flood reduction" in priority_text
        ):
            weights["flood"] += 0.15

        if (
            "groundwater" in priority_text
            or "water" in priority_text
        ):
            weights["groundwater"] += 0.15

        if (
            "environment" in priority_text
            or "sustainable" in priority_text
            or "low impact" in priority_text
        ):
            weights["environmental"] += 0.15

        if (
            "cost" in priority_text
            or "budget" in priority_text
            or "low cost" in priority_text
        ):
            weights["cost"] += 0.15

        if (
            "fast" in priority_text
            or "quick" in priority_text
            or "short term" in priority_text
        ):
            weights["implementation"] += 0.15

    # =============================================================
    # NORMALIZE WEIGHTS
    # =============================================================

    def _normalize_weights(self, weights: dict) -> dict:

        # Prevent negative values
        for key in weights:
            weights[key] = max(0.01, weights[key])

        total = sum(weights.values())

        return {
            key: value / total
            for key, value in weights.items()
        }

    # =============================================================
    # COMBINATION ID
    # =============================================================

    def _generate_combination_id(
        self,
        combo: tuple[Scenario, ...],
        existing: list,
    ) -> str:

        number = len(existing) + 1

        return f"combination-{number:03d}"

    # =============================================================
    # CURRENCY VALIDATION
    # =============================================================

    def _normalize_currency(
        self,
        raw_currency: str | None,
        *,
        default: str | None = None,
        context: str,
    ) -> str:
        if raw_currency is None:
            if default is not None:
                return default
            raise ValueError(f"Missing currency for {context}.")
        if not isinstance(raw_currency, str):
            raise ValueError(f"Invalid currency for {context}: {raw_currency!r}.")
        normalized = raw_currency.strip().upper()
        if not normalized:
            raise ValueError(f"Currency for {context} must not be empty.")
        if normalized not in SUPPORTED_CURRENCIES:
            supported = ", ".join(sorted(SUPPORTED_CURRENCIES))
            raise ValueError(
                f"Unsupported currency '{normalized}' for {context}. "
                f"Supported currencies: {supported}."
            )
        return normalized

    def _validate_currency(
        self,
        raw_budget_currency: str | None,
        scenarios: list[Scenario],
    ) -> str:
        budget_currency = self._normalize_currency(
            raw_budget_currency,
            default=DEFAULT_CURRENCY,
            context="budget",
        )
        for scenario in scenarios:
            scenario_currency = self._normalize_currency(
                scenario.currency,
                context=f"scenario '{scenario.id}'",
            )
            if scenario_currency != budget_currency:
                raise ValueError(
                    f"Currency mismatch: budget uses {budget_currency}, "
                    f"but scenario '{scenario.id}' uses {scenario_currency}. "
                    "All portfolio costs must share a single currency."
                )
        return budget_currency

    # =============================================================
    # EXPLANATION
    # =============================================================

    def _generate_reason(
        self,
        combo: tuple[Scenario, ...],
        total_cost: float,
        currency: str,
        metrics: dict,
        optimization_score: float,
        budget: float | None,
        priorities: list[str],
    ) -> str:

        names = ", ".join(
            scenario.name
            for scenario in combo
        )

        reason = (
            f"The combination of {names} achieved an "
            f"optimization score of {optimization_score:.2f}/100. "
            f"It has an estimated total cost of "
            f"{currency} {total_cost:,.0f}, estimated flood-risk reduction "
            f"of {metrics['flood_reduction']:.1f}%, and estimated "
            f"groundwater-recharge benefit of "
            f"{metrics['groundwater_benefit']:.1f}%. "
            f"Its average environmental impact score is "
            f"{metrics['environmental_impact']:.1f}/100 and "
            f"estimated implementation time is "
            f"{metrics['implementation_time_months']} months."
        )

        if budget is not None:
            budget_percentage = (
                total_cost / budget
            ) * 100

            reason += (
                f" The combination uses approximately "
                f"{budget_percentage:.1f}% of the available budget."
            )

        if priorities:
            reason += (
                f" The optimization also considers the specified "
                f"priorities: {', '.join(priorities)}."
            )

        reason += (
            " These values are mock estimates and require "
            "real-world validation."
        )

        return reason

# service instance
optimization_service = OptimizationService()
