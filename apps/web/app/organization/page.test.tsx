import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import Organization from "./page";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Reflect.deleteProperty(window, "matchMedia");
});

it("lists pending departments without offering an edit action", async () => {
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    value: vi.fn(() => ({
      matches: false, addListener: vi.fn(), removeListener: vi.fn(),
      addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })),
  });
  const getStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((node) => getStyle(node));
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.endsWith("/auth/login")) return Response.json({
      status: "authenticated", access_token: "synthetic-browser-session",
    });
    if(path.endsWith("/organization/records")) return Response.json({
      department:[{id:"pending",code:"UNASSIGNED",name:"待分配部门",pending_assignment:true,is_active:true}],
      employee:[],department_grant:[],capabilities:[{manage:true,subtree:false,handover:false}]
    });
    throw new Error(path);
  });
  vi.stubGlobal("fetch",fetchMock);
  render(<Organization/>);
  fireEvent.change(screen.getByLabelText("用户名"),{target:{value:"synthetic"}});
  fireEvent.change(screen.getByLabelText("密码"),{target:{value:"synthetic-pass"}});
  fireEvent.click(screen.getByRole("button",{name:/登\s*录/}));
  expect(await screen.findByText("待分配部门",{}, {timeout:10000})).toBeTruthy();
  expect(screen.getByRole("button",{name:/编\s*辑/}).hasAttribute("disabled")).toBe(true);
});
