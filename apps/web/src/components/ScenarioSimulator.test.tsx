// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ScenarioSimulator } from "./ScenarioSimulator";

const simulate = vi.hoisted(() => vi.fn());
vi.mock("../lib/infra-api", () => ({
  infraApi: { simulate, getTreeSpecies: async () => ({ data: [] }) },
}));

const response = (title: string) => ({
  data: { candidates: [{ design_title: title, estimated_cost_crores: 3 }] },
});

function pending() {
  let resolve!: (result: ReturnType<typeof response>) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<ReturnType<typeof response>>((ok, fail) => {
    resolve = ok;
    reject = fail;
  });
  simulate.mockReturnValueOnce(promise);
  return { resolve, reject };
}

let root: Root;
let host: HTMLDivElement;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.useFakeTimers();
  simulate.mockReset();
  host = document.createElement("div");
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function startTwoRequests() {
  const first = pending();
  const second = pending();
  await act(async () => root.render(<ScenarioSimulator />));
  await act(async () => { vi.advanceTimersByTime(250); });
  const category = host.querySelector("select")!;
  act(() => {
    category.value = "park";
    category.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await act(async () => { vi.advanceTimersByTime(250); });
  expect(simulate).toHaveBeenCalledTimes(2);
  expect(simulate.mock.calls[1][0].project_type).toBe("park");
  return { first, second };
}

it.each(["success", "failure"])("keeps the new design after a late %s", async (outcome) => {
  const { first, second } = await startTwoRequests();
  await act(async () => second.resolve(response("New design")));
  expect(host.textContent).toContain("New design");
  await act(async () => {
    if (outcome === "success") first.resolve(response("Old design"));
    else first.reject(new Error("Old error"));
  });
  expect(host.textContent).toContain("New design");
  expect(host.textContent).not.toContain("Old error");
});

it("keeps loading until the current request settles and shows its error", async () => {
  const { first, second } = await startTwoRequests();
  await act(async () => first.resolve(response("Old design")));
  expect(host.textContent).toContain("Updating");
  expect(host.textContent).not.toContain("Old design");
  await act(async () => second.reject(new Error("Current error")));
  expect(host.textContent).toContain("Current error");
  expect(host.textContent).toContain("Recalculate");
});

it("uses one request when Recalculate is clicked during the debounce", async () => {
  const request = pending();
  await act(async () => root.render(<ScenarioSimulator />));
  act(() => host.querySelector("button")!.click());
  await act(async () => { vi.advanceTimersByTime(250); });
  expect(simulate).toHaveBeenCalledTimes(1);
  await act(async () => request.resolve(response("Manual design")));
  expect(host.textContent).toContain("Manual design");
  expect(host.textContent).toContain("Recalculate");
});

it("drops a queued request when the simulator unmounts", async () => {
  await act(async () => root.render(<ScenarioSimulator />));
  act(() => root.render(null));
  await act(async () => { vi.advanceTimersByTime(250); });
  expect(simulate).not.toHaveBeenCalled();
});
