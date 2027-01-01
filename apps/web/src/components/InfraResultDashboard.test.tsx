import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it, vi } from "vitest";
import type { DesignCandidate } from "../lib/infra-api";
import { InfraResultDashboard } from "./InfraResultDashboard";

const chart = vi.hoisted(() => ({ data: [] as Record<string, string | number | null>[], domain: [] as number[] }));

vi.mock("recharts", () => ({
  ResponsiveContainer: ({ children }: { children: React.ReactNode }) => children,
  RadarChart: ({ data, children }: { data: typeof chart.data; children: React.ReactNode }) => {
    chart.data = data;
    return children;
  },
  PolarRadiusAxis: ({ domain }: { domain: number[] }) => {
    chart.domain = domain;
    return null;
  },
  PolarGrid: () => null,
  PolarAngleAxis: () => null,
  Radar: () => null,
  Legend: () => null,
  Tooltip: () => null,
}));

function candidate(rank: number, overrides: Partial<DesignCandidate> = {}): DesignCandidate {
  return {
    rank,
    is_recommended: rank === 1,
    estimated_cost_crores: 3,
    traffic_change_pct: 0,
    flood_risk_change_pct: 0,
    heat_reduction_c: 0,
    carbon_offset_t_per_yr: 0,
    cost_headroom_crores: 0,
    brief: "",
    ...overrides,
  };
}

function render(candidates: DesignCandidate[]) {
  return renderToStaticMarkup(<InfraResultDashboard result={{ success: true, candidates }} />);
}

function value(axis: string, label: string) {
  return chart.data.find((row) => row.axis === axis)?.[label];
}

it("scores opposite traffic and flood changes in the correct direction", () => {
  render([
    candidate(1, { traffic_change_pct: 10, flood_risk_change_pct: -10 }),
    candidate(2),
    candidate(3, { traffic_change_pct: -10, flood_risk_change_pct: 10 }),
  ]);
  expect(value("Traffic", "Recommended")).toBe(72);
  expect(value("Traffic", "Option 2")).toBe(50);
  expect(value("Traffic", "Option 3")).toBe(28);
  expect(value("Flood Safety", "Recommended")).toBe(90);
  expect(value("Flood Safety", "Option 2")).toBe(50);
  expect(value("Flood Safety", "Option 3")).toBe(10);
});

it("bounds every axis and uses a fixed 0–100 radial domain", () => {
  render([
    candidate(1, {
      traffic_change_pct: 1000, flood_risk_change_pct: -1000,
      heat_reduction_c: 1000, carbon_offset_t_per_yr: 1000, cost_headroom_crores: 1000,
    }),
    candidate(2, {
      traffic_change_pct: -1000, flood_risk_change_pct: 1000,
      heat_reduction_c: -1000, carbon_offset_t_per_yr: -1000, cost_headroom_crores: -1000,
    }),
  ]);
  for (const axis of ["Traffic", "Flood Safety", "Cooling", "Carbon", "Cost Fit"]) {
    expect(value(axis, "Recommended")).toBe(100);
    expect(value(axis, "Option 2")).toBe(0);
  }
  expect(chart.domain).toEqual([0, 100]);
});

it("does not turn missing or nonfinite measurements into favorable scores", () => {
  render([
    candidate(1, { cost_headroom_crores: undefined, traffic_change_pct: NaN, heat_reduction_c: Infinity }),
    candidate(2),
  ]);
  expect(value("Cost Fit", "Recommended")).toBeNull();
  expect(value("Traffic", "Recommended")).toBeNull();
  expect(value("Cooling", "Recommended")).toBeNull();
  expect(value("Cost Fit", "Option 2")).toBe(55);
  expect(value("Cooling", "Option 2")).toBe(0);
});
