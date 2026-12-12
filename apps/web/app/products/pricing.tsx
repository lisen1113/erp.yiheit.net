import { Button, Card, Form, Input, InputNumber, Select, Space, Table } from "antd";
import { useState } from "react";
import { apiRequest, createIdempotentOperation } from "../../lib/api-client";
import type { components } from "@yihe/contracts";

type Choice = { value: string; label: string };
type Price = components["schemas"]["PriceView"];
type Book = components["schemas"]["PricingListView"];
type Props = {
  skus: Choice[];
  headers: () => Record<string, string>;
  can: (permission: string) => boolean;
  onError: (error: unknown) => void;
};

const root = "/api/v1/pricing";

export function Pricing({ skus, headers, can, onError }: Props) {
  const [sku, setSku] = useState<string>();
  const [books, setBooks] = useState<Book[]>([]);
  const [rows, setRows] = useState<Price[]>([]);
  const [replacements, setReplacements] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  async function load(selected?: string) {
    const result = await apiRequest<Book[]>(`${root}/lists`, { headers: headers() });
    setBooks(result.data);
    setRows(selected ? (await apiRequest<Price[]>(`${root}/skus/${selected}/versions`, {
      headers: headers(),
    })).data : []);
  }

  async function perform(work: () => Promise<void>) {
    setBusy(true);
    try { await work(); }
    catch (error) { onError(error); }
    finally { setBusy(false); }
  }

  async function post(path: `/api/${string}`, payload: object) {
    await createIdempotentOperation(path, {
      method: "POST", headers: headers(), body: JSON.stringify(payload),
    }).send();
    await load(sku);
  }

  return <Space direction="vertical" style={{ width: "100%" }}>
    <Card title="价格表与价格版本">
      <Space>
        <Select aria-label="价格 SKU" placeholder="选择 SKU" value={sku} options={skus}
          style={{ width: 240 }} showSearch optionFilterProp="label" disabled={busy}
          onChange={selected => { setSku(selected); void perform(() => load(selected)); }} />
        <Button loading={busy} onClick={() => void perform(() => load(sku))}>刷新价格</Button>
      </Space>
      {can("edit") && <>
        <Form layout="inline" disabled={busy} onFinish={values => void perform(() => post(`${root}/lists`, values))}>
          <Form.Item label="价格表编码" name="code" rules={[{ required: true }]}><Input /></Form.Item>
          <Form.Item label="价格表名称" name="name" rules={[{ required: true }]}><Input /></Form.Item>
          <Button htmlType="submit">建价格表</Button>
        </Form>
        {sku && <Form layout="vertical" disabled={busy}
          initialValues={{ price_type: "GUIDE_RETAIL", price_source: "MANUAL" }}
          onFinish={values => void perform(() => post(`${root}/versions`, {
            ...values, sku_id: sku, unit_price_excl_tax: values.unit_price_excl_tax ?? null,
            expiry_date: values.expiry_date || null,
          }))}>
          <Form.Item label="价格表" name="price_list_id" rules={[{ required: true }]}>
            <Select options={books.map(book => ({ value: book.id, label: `${book.code} · ${book.name}` }))} />
          </Form.Item>
          <Form.Item label="价格类型" name="price_type"><Select options={[
            {value: "GUIDE_RETAIL", label: "指导零售价"}, {value: "CHANNEL", label: "渠道价"},
            {value: "MIN_FLOOR", label: "最低限价"},
          ]} /></Form.Item>
          <Form.Item label="未税单价（CNY）" name="unit_price_excl_tax"><InputNumber min={0} stringMode /></Form.Item>
          <Form.Item label="生效日" name="effective_date" rules={[{ required: true }]}><Input type="date" /></Form.Item>
          <Form.Item label="失效日" name="expiry_date"><Input type="date" /></Form.Item>
          <Form.Item label="价格来源" name="price_source"><Select options={[
            {value: "MANUAL", label: "人工维护"}, {value: "MANUFACTURER_PUBLIC", label: "原厂公开"},
            {value: "INTERNAL_CHANNEL", label: "内部渠道参考"}, {value: "INTERNAL_FLOOR", label: "内部最低限价"},
          ]} /></Form.Item>
          <Button htmlType="submit">创建价格草稿</Button>
        </Form>}
      </>}
      <Table<Price> rowKey="id" dataSource={rows} pagination={{ pageSize: 10 }} columns={[
        { title: "类型", dataIndex: "price_type" },
        { title: "版本", dataIndex: "price_version" },
        { title: "未税单价", render: (_, row) => row.unit_price_excl_tax ?? "未设置" },
        { title: "生效日", dataIndex: "effective_date" },
        { title: "失效日", render: (_, row) => row.expiry_date ?? "持续有效" },
        { title: "状态", dataIndex: "approval_status" },
        { title: "发布", render: (_, row) => row.approval_status === "DRAFT" && can("catalog.approve") &&
          <Space>
            <Select aria-label="收口的旧版本" placeholder="选择要收口的旧版本" allowClear style={{ width: 190 }}
              options={rows.filter(old => old.price_type === row.price_type && old.approval_status === "PUBLISHED")
                .map(old => ({ value: old.id, label: `v${old.price_version} · ${old.effective_date}` }))}
              onChange={value => setReplacements({...replacements, [row.id]: value})} />
            <Button disabled={busy} onClick={() => void perform(() => post(`${root}/versions/${row.id}/publish`, {
              version_no: row.version_no, replace_version_id: replacements[row.id] ?? null,
            }))}>批准发布</Button>
          </Space> },
      ]} />
    </Card>
  </Space>;
}
