"use client";

import { Alert, Button, Card, Descriptions, Input, Select, Space, Table, Tag } from "antd";
import type { components } from "@yihe/contracts";
import { useRef, useState } from "react";
import { apiRequest, createIdempotentOperation } from "../../lib/api-client";

const root = "/api/v1/products";
type Schemas = components["schemas"];
type Candidate = Schemas["Candidate"];
type Merge = Schemas["MergeView"];
type Impact = Schemas["Impact"];
type Redirect = Schemas["Redirect"];
type Choice = { value: string; label: string };
type Preview = { preview_id: string; expires_at: string; impact: Impact };
type Props = {
  skus: Choice[];
  headers: () => Record<string, string>;
  can: (permission: string) => boolean;
  refreshSkus?: () => Promise<void>;
};
const reasons = {
  EXACT_MPN: "同品牌原厂料号匹配",
  SPEC_FINGERPRINT: "规格指纹匹配",
  SUSPECTED_DUPLICATE: "名称或别名疑似重复",
};
const factLabels: Record<string, string> = {
  inventory: "库存", serial: "SN", batch: "批次", open_orders: "未完成订单", historical: "历史交易",
};
const statuses: Record<string, string> = {
  SUBMITTED: "待审核", APPROVED: "已批准", REJECTED: "已驳回", COMMITTED: "已合并",
};

function ImpactDetails({ impact }: { impact: Impact }) {
  return <>
    {!!impact.blockers.length && <Alert type="warning" message="当前禁止合并"
      description={impact.blockers.map(value => (
        <Tag key={value}>{value}</Tag>
      ))} />}
    <Descriptions size="small" column={2} items={[
      ...([["来源", impact.source], ["目标", impact.target]] as const).map(([label, sku]) => ({
        key: label,
        label,
        children: <span>{sku.sku_no} · {sku.brand} · {sku.model} · {sku.manufacturer_part_no || "无 MPN"} · {sku.tracking_mode}</span>,
      })),
      { key: "diff", label: "差异字段", children: impact.differing_fields.join("、") || "无" },
      { key: "history", label: "来源 / 目标历史引用", children: (
        <span>旧商品映射 {impact.source_mappings} / {impact.target_mappings} · 描述快照 {impact.source_snapshots} / {impact.target_snapshots}</span>
      ) },
      ...Object.entries(factLabels).map(([key, label]) => {
        const source = impact.source_facts[key];
        const target = impact.target_facts[key];
        return {
          key, label, children: (
            <span>{source === "UNKNOWN" || target === "UNKNOWN" ? <Tag color="warning">尚未核验</Tag> : null}
              {source} / {target}
            </span>
          ),
        };
      }),
    ]} />
  </>;
}

export function SkuDedup({ skus, headers, can, refreshSkus }: Props) {
  const [source, setSource] = useState<string>();
  const [target, setTarget] = useState<string>();
  const [matches, setMatches] = useState<Candidate[]>([]);
  const [preview, setPreview] = useState<Preview>();
  const [merges, setMerges] = useState<Merge[]>([]);
  const [reason, setReason] = useState("");
  const [rejection, setRejection] = useState("");
  const [code, setCode] = useState("");
  const [resolved, setResolved] = useState<Redirect>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<{ identity: string; operation: ReturnType<typeof createIdempotentOperation> }>(null);

  async function run(work: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await work(); }
    catch (error) { setError(error instanceof Error ? error.message : "请求失败。"); }
    finally { setBusy(false); }
  }

  async function history() {
    setMerges((await apiRequest<Merge[]>(`${root}/sku-merges`, { headers: headers() })).data);
  }

  async function write(path: `/api/${string}`, input: object) {
    const body = JSON.stringify(input);
    const identity = JSON.stringify([path, body]);
    if (pending.current?.identity !== identity) {
      pending.current = { identity, operation: createIdempotentOperation(path, { headers: headers(), body, method: "POST" }) };
    }
    await pending.current.operation.send();
    pending.current = null;
    setPreview(undefined);
    if (path.endsWith("/commit")) {
      setSource(undefined);
      setTarget(undefined);
      setMatches([]);
      await refreshSkus?.();
    }
    await history();
  }

  const pair = { source_sku_id: source, target_sku_id: target };
  return <Space direction="vertical" style={{ width: "100%" }}>
    {error && <Alert type="error" message={error} />}
    <Card title="SKU去重治理">
      <Space wrap>
        <Select aria-label="来源 SKU" placeholder="来源 SKU" options={skus} value={source} showSearch
          optionFilterProp="label" style={{minWidth: 200}} disabled={busy}
          onChange={value => { setSource(value); setTarget(undefined); setMatches([]); setPreview(undefined); }} />
        <Button disabled={!source || busy} onClick={() => void run(async () => {
          setMatches((await apiRequest<Candidate[]>(`${root}/duplicate-check`, {
            method: "POST", headers: headers(), body: JSON.stringify({ sku_id: source }),
          })).data);
        })}>查找重复候选</Button>
        <Select aria-label="目标 SKU" placeholder="目标 SKU" value={target} showSearch optionFilterProp="label"
          options={skus.filter(row => row.value !== source)} style={{minWidth: 200}} disabled={busy}
          onChange={value => { setTarget(value); setPreview(undefined); }} />
        {can("merge.submit") && <Button disabled={!source || !target || busy} onClick={() => void run(async () => {
          setPreview(undefined);
          setPreview((await apiRequest<Preview>(`${root}/sku-merges/preview`, {
            method: "POST", headers: headers(), body: JSON.stringify(pair),
          })).data);
        })}>分析合并影响</Button>}
      </Space>
      <Table rowKey={row => row.sku.id} dataSource={matches} pagination={{ pageSize: 8 }} columns={[
        { title: "候选 SKU", render: (_, row) => `${row.sku.sku_no} · ${row.sku.name}` },
        { title: "匹配依据", render: (_, row) => reasons[row.reason] },
        { title: "差异", render: (_, row) => row.differing_fields.join("、") || "无" },
        { title: "目标", render: (_, row) => <Button disabled={busy} onClick={() => {
          setTarget(row.sku.id); setPreview(undefined);
        }}>选为目标</Button> },
      ]} />
      {preview && <>
        <ImpactDetails impact={preview.impact} />
        {!preview.impact.blockers.length && <Space>
          <Input aria-label="合并申请原因" placeholder="合并申请原因" maxLength={500} value={reason}
            onChange={e => setReason(e.target.value)} />
          <Button disabled={!reason.trim() || busy} onClick={() => void run(() => write(`${root}/sku-merges`, {
            ...pair, preview_id: preview.preview_id, reason: reason.trim(),
          }))}>提交独立审核</Button>
        </Space>}
      </>}
    </Card>
    <Card title="合并申请与历史" extra={<Button disabled={busy} onClick={() => void run(history)}>加载记录</Button>}>
      {can("merge.approve") && <Input aria-label="驳回原因" placeholder="驳回时填写原因" maxLength={500}
        value={rejection} onChange={e => setRejection(e.target.value)} />}
      <Table rowKey="id" dataSource={merges}
        expandable={{ expandedRowRender: row => <ImpactDetails impact={row.impact_snapshot} /> }}
        columns={[
          { title: "来源 → 目标", render: (_, row) => `${row.impact_snapshot.source.sku_no} → ${row.impact_snapshot.target.sku_no}` },
          { title: "状态", render: (_, row) => statuses[row.status] ?? row.status },
          { title: "原因", render: (_, row) => row.rejection_reason ?? row.reason },
          { title: "操作", render: (_, row) => <Space>
            {row.status === "SUBMITTED" && can("merge.approve") && <>
              <Button disabled={busy} onClick={() => void run(() => write(`${root}/sku-merges/${row.id}/approve`,
                { version_no: row.version_no }))}>批准</Button>
              <Button disabled={busy || !rejection.trim()} onClick={() => void run(() => write(`${root}/sku-merges/${row.id}/reject`,
                { version_no: row.version_no, reason: rejection.trim() }))}>驳回</Button>
            </>}
            {row.status === "APPROVED" && can("merge.execute") && <Button disabled={busy}
              onClick={() => void run(() => write(`${root}/sku-merges/${row.id}/commit`,
                { version_no: row.version_no }))}>执行合并</Button>}
          </Space> },
        ]} />
    </Card>
    <Card title="旧 SKU 查询">
      <Space>
        <Input aria-label="旧 SKU 编码" placeholder="旧 SKU 编码" value={code} onChange={e => {
          setCode(e.target.value); setResolved(undefined);
        }} />
        <Button disabled={busy || !code.trim()} onClick={() => void run(async () => {
          setResolved(undefined);
          const query = new URLSearchParams({ code: code.trim() });
          setResolved((await apiRequest<Redirect>(`${root}/sku-redirect?${query}`, { headers: headers() })).data);
        })}>查询重定向</Button>
        {resolved && <Tag>{resolved.original_code} → {resolved.canonical_code}</Tag>}
      </Space>
    </Card>
  </Space>;
}
