import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import Warehouses from "./page";

afterEach(() => {
  cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks();
  Reflect.deleteProperty(window, "matchMedia");
});

it("lists a virtual transit warehouse and edits and disables it with versioned writes", async () => {
  Object.defineProperty(window, "matchMedia", { configurable: true, value: vi.fn(() => ({
    matches: false, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })) });
  const getStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation(node => getStyle(node));
  let row = {id: "wh-1", warehouse_no: "WH-TRANSIT", name: "合成在途仓", warehouse_type: "transit",
    is_virtual: true, allow_receipt: false, allow_issue: false, allow_adjustment: false, is_active: true, version_no: 1};
  const writes: { url: string; key: string | null; values: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/auth/login")) return Response.json({status: "authenticated", access_token: "synthetic-session"});
    if (url.endsWith("/permissions")) return Response.json({
      permissions: Object.fromEntries(["view","create","edit","disable"].map(action => [`warehouse.${action}`, ["COMPANY"]])),
      mfa_required_for: [],
    });
    if (url.includes("/warehouses?")) return Response.json({items: [row], total: 1});
    const values = JSON.parse(String(init?.body));
    writes.push({url, key: new Headers(init?.headers).get("Idempotency-Key"), values});
    row = {...row, ...values, is_active: !url.endsWith("/disable"), version_no: row.version_no + 1};
    return Response.json({resource_id: row.id});
  }));
  render(<Warehouses />);
  fireEvent.change(screen.getByLabelText("用户名"), {target: {value: "demo"}});
  fireEvent.change(screen.getByLabelText("密码"), {target: {value: "synthetic-password"}});
  fireEvent.click(screen.getByRole("button", {name: /登\s*录/}));
  expect(await screen.findByText("WH-TRANSIT")).toBeTruthy();
  expect(screen.getByText("虚拟仓")).toBeTruthy();
  expect(screen.queryByText("库存数量")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: /编\s*辑/}));
  fireEvent.change(screen.getByLabelText("仓库名称"), {target: {value: "改名在途仓"}});
  fireEvent.click(screen.getByRole("button", {name: /保\s*存/}));
  expect(await screen.findByText("改名在途仓")).toBeTruthy();
  const table = screen.getByRole("table");
  fireEvent.click(within(table).getByRole("button", {name: /停\s*用/}));
  const modal = await screen.findByRole("dialog");
  fireEvent.click(within(modal).getByRole("button", {name: /确\s*定|OK/i}));
  await waitFor(() => expect(writes[1]?.url).toContain("/disable"));
  expect(writes.map(item => item.values.version_no)).toEqual([1, 2]);
  expect(writes.every(item => item.key)).toBe(true);
}, 25000);
