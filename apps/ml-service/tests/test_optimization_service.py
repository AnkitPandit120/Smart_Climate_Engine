from itertools import combinations
import random
import time
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.schemas.optimization import (
    MAX_OPTIMIZATION_COMBINATIONS,
    MAX_OPTIMIZATION_SCENARIOS,
    OptimizationRequest,
)
from app.schemas.query import ProblemType, StructuredQuery
from app.schemas.risk_analysis import AssessmentStatus, RiskAnalysisResult, RiskLevel
from app.schemas.scenario import InterventionType, Scenario
from app.services.optimization_service import OptimizationService


def _make_query(
    budget: float | None = 500.0,
    priorities: list[str] | None = None,
) -> StructuredQuery:
    return StructuredQuery(
        region="Pune",
        problem_type=ProblemType.FLOODING,
        problem_description="Reduce urban flooding",
        budget=budget,
        currency="INR",
        priorities=priorities or [],
        confidence=0.9,
    )


def _make_risk() -> RiskAnalysisResult:
    return RiskAnalysisResult(
        region="Pune",
        problem_type="flooding",
        assessment_status=AssessmentStatus.ASSESSED,
        risk_score=80.0,
        risk_level=RiskLevel.HIGH,
        summary="High flood risk",
        risk_factors=[],
        data_source="test-fixture",
        is_mock_data=True,
    )


def _make_scenario(
    scenario_id: str,
    *,
    cost: float = 100.0,
    flood: float = 30.0,
    groundwater: float = 20.0,
    env_impact: float = 25.0,
    months: int = 12,
) -> Scenario:
    return Scenario(
        id=scenario_id,
        name=f"Scenario {scenario_id}",
        intervention_type=InterventionType.BIOSWALES,
        description="Test scenario",
        estimated_cost=cost,
        currency="INR",
        estimated_flood_risk_reduction_percentage=flood,
        groundwater_recharge_benefit_percentage=groundwater,
        environmental_impact_score=env_impact,
        implementation_time_months=months,
        advantages=["Effective"],
        limitations=["Costly"],
        is_mock_estimate=True,
    )


class TestOptimizationService(unittest.TestCase):
    def test_rejects_duplicate_scenario_ids_in_schema(self) -> None:
        scenarios = [_make_scenario("s1"), _make_scenario("s1")]
        with self.assertRaises(ValidationError) as ctx:
            OptimizationRequest(
                structured_query=_make_query(),
                risk_analysis=_make_risk(),
                scenarios=scenarios,
            )
        self.assertIn("s1", str(ctx.exception))

    def test_rejects_duplicate_scenario_ids_in_service(self) -> None:
        request = OptimizationRequest.model_construct(
            structured_query=_make_query(),
            risk_analysis=_make_risk(),
            scenarios=[_make_scenario("dup"), _make_scenario("dup")],
        )
        with self.assertRaises(ValueError) as ctx:
            OptimizationService().optimize(request)
        self.assertIn("dup", str(ctx.exception))

    def test_schema_enforces_max_scenarios_boundary(self) -> None:
        at_limit = [
            _make_scenario(f"s-{i:02d}")
            for i in range(MAX_OPTIMIZATION_SCENARIOS)
        ]
        request = OptimizationRequest(
            structured_query=_make_query(),
            risk_analysis=_make_risk(),
            scenarios=at_limit,
        )
        self.assertEqual(len(request.scenarios), MAX_OPTIMIZATION_SCENARIOS)

        over_limit = at_limit + [_make_scenario("s-extra")]
        with self.assertRaises(ValidationError):
            OptimizationRequest(
                structured_query=_make_query(),
                risk_analysis=_make_risk(),
                scenarios=over_limit,
            )

    def test_service_enforces_configurable_bounds_before_enumeration(self) -> None:
        # Scenario limit boundary
        service = OptimizationService(max_scenarios=3)
        three = [_make_scenario(f"s{i}") for i in range(3)]
        four = [_make_scenario(f"s{i}") for i in range(4)]
        ok = service.optimize(
            OptimizationRequest(
                structured_query=_make_query(),
                risk_analysis=_make_risk(),
                scenarios=three,
            )
        )
        self.assertEqual(ok.combinations_evaluated, 7)

        with patch(
            "app.services.optimization_service.combinations",
            side_effect=AssertionError("enumeration must not run"),
        ):
            with self.assertRaises(ValueError):
                service.optimize(
                    OptimizationRequest(
                        structured_query=_make_query(),
                        risk_analysis=_make_risk(),
                        scenarios=four,
                    )
                )

        # Combination count boundary: 3 scenarios -> 7 combos, 4 scenarios -> 14 combos
        combo_service = OptimizationService(
            max_scenarios=10,
            max_combinations=7,
        )
        self.assertEqual(
            combo_service.optimize(
                OptimizationRequest(
                    structured_query=_make_query(),
                    risk_analysis=_make_risk(),
                    scenarios=three,
                )
            ).combinations_evaluated,
            7,
        )
        with patch(
            "app.services.optimization_service.combinations",
            side_effect=AssertionError("enumeration must not run"),
        ):
            with self.assertRaises(ValueError):
                combo_service.optimize(
                    OptimizationRequest(
                        structured_query=_make_query(),
                        risk_analysis=_make_risk(),
                        scenarios=four,
                    )
                )

    def test_deterministic_tie_breaking_independent_of_input_order(self) -> None:
        # Identical metrics and costs across three scenarios: every singleton ties.
        scenarios = [
            _make_scenario("c", cost=100.0, flood=40.0, groundwater=30.0, env_impact=20.0, months=6),
            _make_scenario("a", cost=100.0, flood=40.0, groundwater=30.0, env_impact=20.0, months=6),
            _make_scenario("b", cost=100.0, flood=40.0, groundwater=30.0, env_impact=20.0, months=6),
        ]
        service = OptimizationService(top_k=3)

        first = service.optimize(
            OptimizationRequest(
                structured_query=_make_query(budget=100.0),
                risk_analysis=_make_risk(),
                scenarios=scenarios,
            )
        )
        second = service.optimize(
            OptimizationRequest(
                structured_query=_make_query(budget=100.0),
                risk_analysis=_make_risk(),
                scenarios=list(reversed(scenarios)),
            )
        )

        self.assertEqual(
            [item.scenario_ids for item in first.recommended_combinations],
            [["a"], ["b"], ["c"]],
        )
        self.assertEqual(
            [item.scenario_ids for item in second.recommended_combinations],
            [["a"], ["b"], ["c"]],
        )

    def test_tie_breaks_by_lower_cost_when_rounded_score_matches(self) -> None:
        # With budget=None, cost score is fixed at 50.0, so equal metrics and
        # different costs tie on score; the cheaper scenario must rank first.
        expensive = _make_scenario(
            "a", cost=300.0, flood=40.0, groundwater=30.0, env_impact=20.0, months=6
        )
        cheaper = _make_scenario(
            "z", cost=100.0, flood=40.0, groundwater=30.0, env_impact=20.0, months=6
        )
        result = OptimizationService(max_combination_size=1, top_k=2).optimize(
            OptimizationRequest(
                structured_query=_make_query(budget=None),
                risk_analysis=_make_risk(),
                scenarios=[expensive, cheaper],
            )
        )
        self.assertEqual(result.recommended_combinations[0].scenario_ids, ["z"])
        self.assertEqual(result.recommended_combinations[1].scenario_ids, ["a"])

    def test_matches_exhaustive_search_on_small_input(self) -> None:
        rng = random.Random(42)
        scenarios = [
            _make_scenario(
                f"s{i}",
                cost=round(rng.uniform(50, 220), 2),
                flood=round(rng.uniform(10, 60), 2),
                groundwater=round(rng.uniform(5, 50), 2),
                env_impact=round(rng.uniform(5, 45), 2),
                months=rng.randint(3, 24),
            )
            for i in range(8)
        ]
        budget = 420.0
        query = _make_query(budget=budget, priorities=["flood", "low cost"])
        risk = _make_risk()
        service = OptimizationService()

        actual = service.optimize(
            OptimizationRequest(
                structured_query=query,
                risk_analysis=risk,
                scenarios=scenarios,
            )
        )

        weights = {
            "flood": 0.35,
            "groundwater": 0.25,
            "environmental": 0.20,
            "cost": 0.10,
            "implementation": 0.10,
        }
        service._apply_priority_adjustments(weights, ["flood", "low cost"])
        weights = service._normalize_weights(weights)

        exhaustive = []
        for size in range(1, 4):
            for combo in combinations(scenarios, size):
                total_cost = sum(s.estimated_cost for s in combo)
                if total_cost > budget:
                    continue
                metrics = service._calculate_combined_metrics(combo)
                score = (
                    metrics["flood_reduction"] * weights["flood"]
                    + metrics["groundwater_benefit"] * weights["groundwater"]
                    + (100 - metrics["environmental_impact"]) * weights["environmental"]
                    + service._calculate_cost_score(total_cost, budget) * weights["cost"]
                    + service._calculate_implementation_score(
                        metrics["implementation_time_months"]
                    )
                    * weights["implementation"]
                )
                exhaustive.append(
                    (
                        round(score, 2),
                        round(total_cost, 2),
                        tuple(sorted(s.id for s in combo)),
                        [s.id for s in combo],
                    )
                )

        exhaustive.sort(key=lambda item: (-item[0], item[1], item[2]))
        expected_top = exhaustive[:5]

        self.assertEqual(actual.combinations_evaluated, len(exhaustive))
        self.assertEqual(
            [
                (
                    c.optimization_score,
                    c.total_cost,
                    c.scenario_ids,
                )
                for c in actual.recommended_combinations
            ],
            [(item[0], item[1], item[3]) for item in expected_top],
        )

    def test_no_affordable_combinations_and_empty_scenarios(self) -> None:
        service = OptimizationService()
        unaffordable = service.optimize(
            OptimizationRequest(
                structured_query=_make_query(budget=10.0),
                risk_analysis=_make_risk(),
                scenarios=[_make_scenario("s1", cost=100.0)],
            )
        )
        self.assertEqual(unaffordable.combinations_evaluated, 0)
        self.assertEqual(unaffordable.recommended_combinations, [])

        empty = service.optimize(
            OptimizationRequest(
                structured_query=_make_query(budget=500.0),
                risk_analysis=_make_risk(),
                scenarios=[],
            )
        )
        self.assertEqual(empty.combinations_evaluated, 0)
        self.assertEqual(empty.recommended_combinations, [])

    def test_bounded_input_benchmark(self) -> None:
        scenarios = [
            _make_scenario(
                f"s-{i:02d}",
                cost=50.0 + i,
                flood=15.0 + (i % 40),
                groundwater=10.0 + (i % 35),
                env_impact=10.0 + (i % 30),
                months=6 + (i % 18),
            )
            for i in range(MAX_OPTIMIZATION_SCENARIOS)
        ]
        request = OptimizationRequest(
            structured_query=_make_query(budget=1000.0),
            risk_analysis=_make_risk(),
            scenarios=scenarios,
        )
        start = time.perf_counter()
        result = OptimizationService().optimize(request)
        elapsed = time.perf_counter() - start

        self.assertEqual(result.combinations_evaluated, MAX_OPTIMIZATION_COMBINATIONS)
        self.assertEqual(len(result.recommended_combinations), 5)
        self.assertLess(elapsed, 2.0, f"bounded optimization took {elapsed:.3f}s")


if __name__ == "__main__":
    unittest.main()
