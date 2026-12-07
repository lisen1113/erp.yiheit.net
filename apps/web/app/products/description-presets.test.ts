import { expect, test } from "vitest";
import { descriptionPreset, descriptionPresets } from "./description-presets";

test("电脑库存简述按型号、CPU、内存、存储和颜色排列", () => {
  const values = descriptionPreset(descriptionPresets[0]);
  expect(values.cpu).toBe("cpu");
  expect(values.variants.short_zh.split("\n")).toEqual([
    "{model}", "{attr.cpu}", "{attr.ram}", "{attr.ssd}", "{attr.color}",
  ]);
  expect(values.variants.short_en).toContain("{model_en}\n{attr.cpu}");
  expect(values.variants.detailed_en).toContain("Display {attr.screen}");
  expect(values.variants.detailed_zh).toContain("原厂料号 {mpn}");
});

test("软件订阅和技术服务保留自己的描述字段", () => {
  const subscription = descriptionPreset(descriptionPresets[3]);
  const service = descriptionPreset(descriptionPresets[4]);
  expect(subscription.variants.detailed_en).toContain("Billing cycle {attr.billing}");
  expect(service.variants.detailed_zh).toContain("交付范围 {attr.scope}");
  expect(subscription.variants.short_zh).not.toContain("{attr.cpu}");
  expect(service.variants.short_en).not.toContain("{attr.cpu}");
});
