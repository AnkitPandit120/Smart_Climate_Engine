import unittest

from fastapi import HTTPException

from app.api.routes.optimization import optimize_scenarios
from app.schemas.optimization import OptimizationRequest
from app.schemas.query import ProblemType, StructuredQuery
from app.schemas.risk_analysis import AssessmentStatus, RiskAnalysisResult, RiskLevel
from app.schemas.scenario import InterventionType, Scenario
from app.services.optimization_service import OptimizationService


def _risk() -> RiskAnalysisResult:
    return RiskAnalysisResult(
        region="Pune",
        problem_type=ProblemType.FLOODING.value,
        assessment_status=AssessmentStatus.ASSESSED,
        risk_score=70.0,
        risk_level=RiskLevel.HIGH,
        risk_factors=[],
        summary="High flood risk",
        is_mock_data=True,
        data_source="test-fixture",
    )


def _query(budget: float | None = 2000.0, currency: str | None = "INR") -> StructuredQuery:
    return StructuredQuery(
        region="Pune",
        problem_type=ProblemType.FLOODING,
        problem_description="Reduce flood risk in Pune",
        budget=budget,
        currency=currency,
        confidence=0.9,
    )


def _scenario(scenario_id: str, cost: float, currency: str | None = "INR") -> Scenario:
    kwargs = {}
    if currency is not None:
        kwargs["currency"] = currency
    return Scenario(
        id=scenario_id,
        name=f"Scenario {scenario_id}",
        intervention_type=InterventionType.BIOSWALES,
        description="Test intervention",
        estimated_cost=cost,
        estimated_flood_risk_reduction_percentage=20.0,
        groundwater_recharge_benefit_percentage=30.0,
        environmental_impact_score=10.0,
        implementation_time_months=6,
        advantages=["Low impact"],
        limitations=["Requires space"],
        **kwargs,
    )


class TestOptimizationCurrencyValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.service = OptimizationService()

    def test_defaults_to_inr_and_explains_with_inr(self) -> None:
        req = OptimizationRequest(
            structured_query=_query(budget=2000.0, currency=None),
            risk_analysis=_risk(),
            scenarios=[_scenario("s1", 1000.0, currency=None), _scenario("s2", 1000.0, currency=None)],
        )
        res = self.service.optimize(req)
        self.assertEqual(res.currency, "INR")
        self.assertEqual(res.combinations_evaluated, 3)
        for combo in res.recommended_combinations:
            self.assertEqual(combo.currency, "INR")
            self.assertIn(f"INR {combo.total_cost:,.0f}", combo.recommendation_reason)
            self.assertNotIn("₹", combo.recommendation_reason)

    def test_uniform_non_inr_currency_normalizes_and_uses_actual_currency_in_explanation(self) -> None:
        req = OptimizationRequest(
            structured_query=_query(budget=2000.0, currency=" usd "),
            risk_analysis=_risk(),
            scenarios=[_scenario("s1", 1000.0, currency="USD"), _scenario("s2", 1000.0, currency="usd")],
        )
        res = self.service.optimize(req)
        self.assertEqual(res.currency, "USD")
        self.assertEqual(res.combinations_evaluated, 3)
        pair = next(c for c in res.recommended_combinations if len(c.scenario_ids) == 2)
        self.assertEqual(pair.currency, "USD")
        self.assertEqual(pair.total_cost, 2000.0)
        self.assertIn("USD 2,000", pair.recommendation_reason)
        self.assertNotIn("₹", pair.recommendation_reason)
        self.assertNotIn("INR", pair.recommendation_reason)

    def test_mixed_currencies_rejected_with_value_error_and_http_400(self) -> None:
        req = OptimizationRequest(
            structured_query=_query(budget=2000.0, currency="INR"),
            risk_analysis=_risk(),
            scenarios=[_scenario("s1", 1000.0, currency="USD"), _scenario("s2", 1000.0, currency="INR")],
        )
        with self.assertRaisesRegex(ValueError, "Currency mismatch"):
            self.service.optimize(req)

        with self.assertRaises(HTTPException) as ctx:
            optimize_scenarios(req)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("USD", str(ctx.exception.detail))
        self.assertIn("INR", str(ctx.exception.detail))

    def test_unsupported_and_blank_currencies_rejected(self) -> None:
        for bad_budget_currency, bad_scenario_currency in (
            ("XYZ", "XYZ"),
            ("", "INR"),
            ("   ", "INR"),
            ("INR", "BTC"),
            ("INR", ""),
        ):
            with self.subTest(budget=bad_budget_currency, scenario=bad_scenario_currency):
                req = OptimizationRequest(
                    structured_query=_query(budget=2000.0, currency=bad_budget_currency),
                    risk_analysis=_risk(),
                    scenarios=[_scenario("s1", 1000.0, currency=bad_scenario_currency)],
                )
                with self.assertRaises(ValueError):
                    self.service.optimize(req)

    def test_budget_filtering_applies_in_validated_currency(self) -> None:
        req = OptimizationRequest(
            structured_query=_query(budget=1500.0, currency="EUR"),
            risk_analysis=_risk(),
            scenarios=[_scenario("s1", 1000.0, currency="EUR"), _scenario("s2", 1000.0, currency="EUR")],
        )
        res = self.service.optimize(req)
        self.assertEqual(res.currency, "EUR")
        self.assertEqual(res.combinations_evaluated, 2)
        for combo in res.recommended_combinations:
            self.assertEqual(combo.currency, "EUR")
            self.assertLessEqual(combo.total_cost, 1500.0)
            self.assertIn("EUR 1,000", combo.recommendation_reason)

    def test_unsupported_currency_rejected_even_when_risk_unassessed(self) -> None:
        unassessed = RiskAnalysisResult(
            region="Pune",
            problem_type=ProblemType.URBAN_HEAT.value,
            assessment_status=AssessmentStatus.NOT_ASSESSED,
            risk_score=None,
            risk_level=RiskLevel.UNKNOWN,
            risk_factors=[],
            summary="Not assessed",
            is_mock_data=True,
            data_source="test-fixture",
        )
        req = OptimizationRequest(
            structured_query=_query(budget=2000.0, currency="XYZ"),
            risk_analysis=unassessed,
            scenarios=[],
        )
        with self.assertRaisesRegex(ValueError, "Unsupported currency"):
            self.service.optimize(req)


if __name__ == "__main__":
    unittest.main()
