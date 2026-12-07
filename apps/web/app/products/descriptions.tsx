"use client";

import { Alert, Button, Card, Form, Input, Select, Space, Tag, Typography } from "antd";
import type { components, operations } from "@yihe/contracts";
import { useRef, useState } from "react";
import { apiRequest, createIdempotentOperation } from "../../lib/api-client";
import { descriptionPreset, descriptionPresets } from "./description-presets";

type Template = components["schemas"]["TemplateView"];
type Preview = components["schemas"]["DescriptionPreview"];
type Variant = NonNullable<NonNullable<operations["previewSkuDescription"]["parameters"]["query"]>["variant"]>;
type Choice = { value: string; label: string };
type Props = {
  categories: Choice[];
  skus: Choice[];
  headers: () => Record<string, string>;
  editable: boolean;
  publishable: boolean;
};

const root = "/api/v1/product-descriptions";
const variants = {
  short_zh: "库存简述 · 中文",
  short_en: "库存简述 · 英文",
  detailed_zh: "商务详述 · 中文",
  detailed_en: "商务详述 · 英文",
} satisfies Record<Variant, string>;

export function Descriptions({ categories, skus, headers, editable, publishable }: Props) {
  const [category, setCategory] = useState<string>();
  const [sku, setSku] = useState<string>();
  const [templates, setTemplates] = useState<Template[]>([]);
  const [selected, setSelected] = useState<Template>();
  const [variant, setVariant] = useState<Variant>("short_zh");
  const [preview, setPreview] = useState<Preview>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [form] = Form.useForm<{ cpu?: string; variants: Record<Variant, string> }>();
  const pending = useRef<{ identity: string; send: () => Promise<unknown> }>(null);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await action(); }
    catch (value) { setError(value instanceof Error ? value.message : "请求失败。"); }
    finally { setBusy(false); }
  }

  async function load(categoryId: string) {
    const result = await apiRequest<Template[]>(`${root}/categories/${categoryId}/templates`, { headers: headers() });
    setTemplates(result.data);
  }

  function selectTemplate(row?: Template) {
    setSelected(row);
    setPreview(undefined);
    form.resetFields();
    if (!row) return;
    form.setFieldsValue({
      cpu: row.cpu_attribute ?? undefined,
      variants: Object.fromEntries(Object.entries(row.variants).map(([key, segments]) =>
        [key, (segments ?? []).map(segment => (segment.required === false ? "?" : "") + segment.text).join("\n")],
      )) as Record<Variant, string>,
    });
  }

  async function mutate(path: `/api/${string}`, method: "POST" | "PATCH", data: object) {
    const body = JSON.stringify(data);
    const identity = JSON.stringify([path, method, body]);
    if (pending.current?.identity !== identity) {
      const operation = createIdempotentOperation(path, { method, body, headers: headers() });
      pending.current = { identity, send: operation.send };
    }
    await pending.current.send();
    pending.current = null;
    selectTemplate();
    if (category) await load(category);
  }

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {error && <Alert type="error" message={error} />}
      <Card title="描述模板">
        <Space wrap>
          <Select aria-label="分类" placeholder="选择分类" options={categories} value={category} disabled={busy}
            style={{ minWidth: 220 }} onChange={id => {
              setCategory(id); setTemplates([]); selectTemplate();
              void run(() => load(id));
            }} />
          <Select aria-label="模板版本" placeholder="选择版本" value={selected?.id} disabled={busy}
            style={{ minWidth: 180 }} options={templates.map(row => ({
              value: row.id, label: `v${row.revision} · ${row.published_at ? "已发布" : "草稿"}`,
            }))}
            onChange={id => selectTemplate(templates.find(row => row.id === id))} />
          {editable && category && <Button disabled={busy} onClick={() => selectTemplate()}>新版本草稿</Button>}
          {publishable && selected && !selected.published_at && <Button loading={busy}
            onClick={() => void run(() => mutate(`${root}/templates/${selected.id}/publish`, "POST", { version_no: selected.version_no }))}>发布版本</Button>}
        </Space>
        {category && (editable || selected) && (
          <Form form={form} layout="vertical" disabled={busy || !editable || !!selected?.published_at}
            onFinish={values => void run(async () => {
              const definition = {
                cpu_attribute: values.cpu?.trim() || null,
                variants: Object.fromEntries(Object.entries(values.variants).map(([key, lines]) => [
                  key, lines.split("\n").map(line => line.trim()).filter(Boolean).map(line => ({
                    required: !line.startsWith("?"), text: line.startsWith("?") ? line.slice(1) : line,
                  })),
                ])),
              };
              if (selected) await mutate(`${root}/templates/${selected.id}`, "PATCH", { ...definition, version_no: selected.version_no });
              else await mutate(`${root}/categories/${category}/templates`, "POST", definition);
            })}>
            {!selected && editable && <Select aria-label="描述模板示例" placeholder="套用模板示例"
              value={undefined} disabled={busy} style={{ minWidth: 180 }}
              options={descriptionPresets.map(({ label }, value) => ({ label, value }))}
              onChange={(index: number) => form.setFieldsValue(descriptionPreset(descriptionPresets[index]))} />}
            <Typography.Paragraph>占位符须对应当前分类的属性键。每行填写一个片段。使用 {"{model}"}、{"{model_en}"} 或 {"{attr.cpu}"} 等占位符，以 ? 开头表示可选。</Typography.Paragraph>
            <Form.Item name="cpu" label="分类 CPU 属性键"><Input maxLength={64} /></Form.Item>
            {Object.entries(variants).map(([key, label]) => (
              <Form.Item key={key} name={["variants", key]} label={label} rules={[{ required: true }]}>
                <Input.TextArea rows={3} />
              </Form.Item>
            ))}
            {editable && !selected?.published_at && <Button htmlType="submit" type="primary">保存草稿</Button>}
          </Form>
        )}
      </Card>
      <Card title="SKU 描述预览">
        <Space wrap>
          <Select aria-label="SKU" showSearch optionFilterProp="label" placeholder="选择 SKU" options={skus} value={sku}
            style={{ minWidth: 220 }} disabled={busy} onChange={id => { setSku(id); setPreview(undefined); }} />
          <Select aria-label="描述类型" value={variant} options={Object.entries(variants).map(([value, label]) => ({ value, label }))}
            disabled={busy} onChange={(value: Variant) => { setVariant(value); setPreview(undefined); }} />
          <Button disabled={!sku} loading={busy} onClick={() => void run(async () => {
            setPreview(undefined);
            const query = new URLSearchParams({ variant });
            if (selected && (editable || publishable)) query.set("template_id", selected.id);
            const result = await apiRequest<Preview>(`${root}/skus/${sku}/preview?${query}`, { headers: headers() });
            setPreview(result.data);
          })}>生成预览</Button>
        </Space>
        {preview && <div>
          <Tag>模板 v{preview.template_revision}</Tag>
          {preview.manufacturer_part_no && <Tag>原厂料号 {preview.manufacturer_part_no}</Tag>}
          {!preview.complete && <Alert type="warning" message="规格待完善"
            description={[...preview.missing_fields, ...Object.entries(preview.attribute_errors).map(([field, reason]) => `${field} ${reason}`)].join("，")} />}
          <Typography.Paragraph>{preview.description}</Typography.Paragraph>
        </div>}
      </Card>
    </Space>
  );
}
