import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import CompanyBankAccounts from "./page";

afterEach(() => {
  cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks();
  Reflect.deleteProperty(window, "matchMedia");
});

it("loads masked rows and only fetches a complete number on explicit action", async () => {
  Object.defineProperty(window, "matchMedia", {configurable: true, value: vi.fn(() => ({
    matches: false, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(),
  }))});
  const getStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation(node => getStyle(node));
  const inactive = {id: "account-2", account_code: "BANK-TEST-B"};
  const row = {id: "account-1", account_code: "BANK-TEST-A", account_name: "合成账户", bank_name: "合成银行",
    masked_account_no: "****0001", currency_code: "CNY", account_type: "GENERAL",
    opening_balance: "0.00", is_active: true, version_no: 2};
  const writes: {url: string; key: string | null; body: Record<string, unknown>}[] = [];
  let reveals = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/auth/login")) return Response.json({status: "authenticated", access_token: "synthetic-session"});
    if (url.endsWith("/permissions")) return Response.json({
      permissions: Object.fromEntries(["view_masked", "view_full", "default.set", "opening_balance.set"]
        .map(action => ["bank_account." + action, ["COMPANY"]])),
      mfa_required_for: [],
    });
    if (url.includes("/company-bank-accounts?")) return Response.json([row, {...row, ...inactive, masked_account_no: "****0002", is_active: false}]);
    if (url.endsWith("/full-account-number")) {
      reveals++;
      return Response.json({bank_account_no: "TEST-ACCOUNT-0001"});
    }
    writes.push({url, key: new Headers(init?.headers).get("Idempotency-Key"), body: JSON.parse(String(init?.body))});
    return Response.json({resource_id: row.id});
  }));
  render(<CompanyBankAccounts />);
  fireEvent.change(screen.getByLabelText("用户名"), {target: {value: "demo"}});
  fireEvent.change(screen.getByLabelText("密码"), {target: {value: "synthetic-password"}});
  fireEvent.click(screen.getByRole("button", {name: /登\s*录/}));
  expect(await screen.findByText("****0001")).toBeTruthy();
  expect(screen.queryByText("TEST-ACCOUNT-0001")).toBeNull();
  expect(reveals).toBe(0);
  fireEvent.click(screen.getAllByRole("button", {name: "查看完整账号"})[0]!);
  expect(await screen.findByText("TEST-ACCOUNT-0001")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", {name: "隐藏账号"}));
  expect(screen.queryByText("TEST-ACCOUNT-0001")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: "默认收款"}));
  fireEvent.click(screen.getByRole("button", {name: /确\s*认/}));
  await waitFor(() => expect(writes[0]?.url).toContain("set-default-receipt"));
  await waitFor(() => expect(screen.queryByText("设为默认收款账户")).toBeNull());
  fireEvent.click(screen.getByRole("button", {name: "设置期初"}));
  fireEvent.change(screen.getByLabelText("期初金额（CNY）"), {target: {value: "50.10"}});
  fireEvent.change(screen.getByLabelText("基准日"), {target: {value: "2026-01-01"}});
  fireEvent.change(screen.getByLabelText("原因"), {target: {value: "合成期初"}});
  fireEvent.click(screen.getByRole("button", {name: /确\s*认/}));
  await waitFor(() => expect(writes[1]?.url).toContain("request-opening-balance"));
  expect(writes[1]?.body).toEqual({amount: "50.10", as_of_date: "2026-01-01", reason: "合成期初", version_no: 2});
  expect(writes.every(item => item.key)).toBe(true);
}, 35000);
