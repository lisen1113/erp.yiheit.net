import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { SkuDedup } from "./sku-dedup";

vi.mock("../../lib/api-client", () => ({
  apiRequest: vi.fn(async () => ({ data: [] })),
}));

test("SKU governance shows history and old codes without review actions for a viewer", () => {
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false, addListener: vi.fn(), removeListener: vi.fn(),
  })));
  render(<SkuDedup skus={[]} headers={() => ({})} can={() => false} />);
  expect(screen.getByText("SKU去重治理")).toBeTruthy();
  expect(screen.getByText("合并申请与历史")).toBeTruthy();
  expect((screen.getByRole("button", { name: "查询重定向" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.queryByRole("button", { name: "分析合并影响" })).toBeNull();
  fireEvent.change(screen.getByRole("textbox", { name: "旧 SKU 编码" }), {
    target: { value: "OLD-SKU" },
  });
  expect((screen.getByRole("button", { name: "查询重定向" }) as HTMLButtonElement).disabled).toBe(false);
}, 30000);
