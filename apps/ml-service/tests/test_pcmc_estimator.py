import unittest

from app.services.pcmc_estimator import PCMCEstimator


class TestEstimatorDispatch(unittest.TestCase):
    def setUp(self):
        self.estimator = PCMCEstimator()

    def test_specialized_models(self):
        e = self.estimator
        cases = (
            ("road", e.estimate_road, dict(length_km=1.2, width_increase_m=2)),
            ("metro", e.estimate_metro, dict(length_km=3, stations=2)),
            ("drainage", e.estimate_drainage, dict(length_km=4)),
            ("park", e.estimate_park, dict(area_hectares=0.75)),
            ("bridge", e.estimate_bridge, dict(length_km=0.5)),
            ("water_line", e.estimate_water_line, dict(length_km=5)),
        )
        for project_type, model, params in cases:
            with self.subTest(project_type=project_type):
                self.assertEqual(e.estimate(project_type, **params), model(**params))

    def test_general_site(self):
        e = self.estimator
        params = dict(area_hectares=0.75, budget_crores=5)
        expected = e.estimate_general(spatial_form="site", **params)
        for project_type in ("site", "campus", "ecological"):
            with self.subTest(project_type=project_type):
                self.assertEqual(e.estimate(project_type, **params), expected)
        self.assertEqual(e.estimate("custom", spatial_form="site", **params), expected)

    def test_general_corridor(self):
        e = self.estimator
        expected = e.estimate_general(spatial_form="corridor", length_km=1.2)
        for project_type in ("corridor", "cycleway"):
            with self.subTest(project_type=project_type):
                self.assertEqual(e.estimate(project_type, length_km=1.2), expected)

    def test_general_model_ignores_road_and_metro_options(self):
        e = self.estimator
        expected = e.estimate_general(length_km=1.2)
        self.assertEqual(e.estimate("cycleway", length_km=1.2, width_increase_m=2), expected)
        self.assertEqual(
            e.estimate("custom", length_km=1.2, stations=3, alignment="elevated"),
            expected,
        )

    def test_explicit_form_overrides_default(self):
        e = self.estimator
        self.assertEqual(
            e.estimate("campus", spatial_form="corridor", length_km=1.2),
            e.estimate_general(spatial_form="corridor", length_km=1.2),
        )

    def test_invalid_project_type(self):
        for project_type in (None, "", "  ", 42):
            with self.subTest(project_type=project_type), self.assertRaisesRegex(ValueError, "project_type"):
                self.estimator.estimate(project_type, length_km=1, width_increase_m=2)

    def test_invalid_spatial_form(self):
        with self.assertRaisesRegex(ValueError, "spatial_form"):
            self.estimator.estimate("custom", spatial_form="unknown")


class TestPermeablePavingCosts(unittest.TestCase):
    def setUp(self):
        self.estimator = PCMCEstimator()

    def test_road_permeable_paving_converts_inr_to_crore(self):
        # 1.0 km * 1.0 m * 100% = 1,000 m² at ₹3,000/m² = ₹30,00,000 = ₹0.30 Cr.
        # Base construction = 1.0 * 1.0 * 0.8 = 0.80 Cr -> total 1.10 Cr.
        result = self.estimator.estimate_road(
            length_km=1.0,
            width_increase_m=1.0,
            tree_strip_width_m=0,
            permeable_paving_pct=100,
            budget_crores=1.0,
        )
        self.assertEqual(result["permeable_area_m2"], 1000.0)
        self.assertEqual(result["estimated_cost_crores"], 1.1)
        self.assertEqual(result["cost_headroom_crores"], -0.1)

    def test_general_site_permeable_paving_converts_inr_to_crore(self):
        # 1.0 ha * 10,000 m²/ha * 100% * 0.45 = 4,500 m² at ₹2,500/m² = ₹1.125 Cr.
        # Base cost = 4.5 Cr -> total 5.625 Cr (headroom vs 5.0 Cr = -0.625 -> -0.62).
        result = self.estimator.estimate_general(
            spatial_form="site",
            area_hectares=1.0,
            tree_strip_width_m=0,
            permeable_paving_pct=100,
            capex_intensity=1.0,
            budget_crores=5.0,
        )
        self.assertEqual(result["permeable_area_m2"], 4500.0)
        self.assertEqual(result["estimated_cost_crores"], 5.62)
        self.assertEqual(result["cost_headroom_crores"], -0.62)

    def test_general_corridor_permeable_paving_converts_inr_to_crore(self):
        # 1.0 km * 1,000 m/km * 4.0 m * 100% = 4,000 m² at ₹2,500/m² = ₹1.00 Cr.
        # Base cost = 3.2 Cr -> total 4.20 Cr (headroom vs 4.0 Cr = -0.20).
        result = self.estimator.estimate_general(
            spatial_form="corridor",
            length_km=1.0,
            tree_strip_width_m=0,
            permeable_paving_pct=100,
            capex_intensity=1.0,
            budget_crores=4.0,
        )
        self.assertEqual(result["permeable_area_m2"], 4000.0)
        self.assertEqual(result["estimated_cost_crores"], 4.2)
        self.assertEqual(result["cost_headroom_crores"], -0.2)
