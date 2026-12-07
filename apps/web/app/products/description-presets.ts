type Field = readonly [key: string, zh: string, en: string];

const cpu = ["cpu", "处理器", "Processor"] as const;
const ram = ["ram", "内存", "Memory"] as const;
const ssd = ["ssd", "存储", "Storage"] as const;
const color = ["color", "颜色", "Color"] as const;
const storage = ["storage", "存储", "Storage"] as const;
const serviceType = ["service_type", "服务类型", "Service type"] as const;
const term = ["term", "期限", "Term"] as const;
const license = ["license", "授权类型", "License type"] as const;
const compatibility = ["compatibility", "兼容范围", "Compatibility"] as const;
const port = ["interface", "接口", "Interface"] as const;

type Preset = { label: string; cpu?: string; short: Field[]; detailed: Field[] };

export const descriptionPresets: Preset[] = [
  {
    label: "电脑 / Surface",
    cpu: "cpu",
    short: [cpu, ram, ssd, color],
    detailed: [cpu, ram, ssd, ["screen", "屏幕", "Display"], color,
      ["os", "操作系统", "Operating system"], ["connectivity", "连接方式", "Connectivity"]],
  },
  {
    label: "服务器",
    cpu: "cpu",
    short: [cpu, ram, storage],
    detailed: [cpu, ["cpu_count", "处理器数量", "Processor count"], ram, storage,
      ["raid", "RAID", "RAID"], ["nic", "网卡", "Network adapter"], ["warranty", "保修", "Warranty"]],
  },
  { label: "配件", short: [port, color], detailed: [compatibility, port, color] },
  { label: "软件订阅", short: [license, term], detailed: [license, term, ["billing", "计费周期", "Billing cycle"]] },
  { label: "技术服务", short: [serviceType, term], detailed: [serviceType, ["scope", "交付范围", "Scope"], term] },
];

export function descriptionPreset(preset: Preset) {
  const short = preset.short.map(([name]) => `{attr.${name}}`);
  const details = (language: "zh" | "en") => [
    language === "zh" ? "{brand} {model}" : "{brand} {model_en}",
    ...preset.detailed.map(([name, zh, en]) => `${language === "zh" ? zh : en} {attr.${name}}`),
    language === "zh" ? "?原厂料号 {mpn}" : "?MPN {mpn}",
  ].join("\n");
  return {
    cpu: preset.cpu,
    variants: {
      short_zh: ["{model}", ...short].join("\n"),
      short_en: ["{model_en}", ...short].join("\n"),
      detailed_zh: details("zh"),
      detailed_en: details("en"),
    },
  };
}
