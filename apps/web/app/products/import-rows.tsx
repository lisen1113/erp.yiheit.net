import { Button, Input, Pagination, Select, Space, Table } from "antd";
import { useState } from "react";
import { apiRequest } from "../../lib/api-client";

export type DuplicateDecision = { row: number; decision: "NEW" | "SKIP" | "REFER"; reason: string };
type FrozenRow = {
  operation?: string; warnings?: string[]; aliases?: string[]; new_brand_name?: string;
  candidates?: { sku_id: string; sku_no: string; reason: string }[];
  source_row?: number;
  row?: number; sku_no?: string; manufacturer_part_no?: string; field?: string; message?: string;
  input?: { sku_no: string; manufacturer_part_no?: string; approved_name_cn: string; approved_name_en?: string; spec_name?: string; attributes?: Record<string, unknown>; version_no?: number };
};
type Page = { items: FrozenRow[]; total: number };

export function ImportRows({ batchId, headers, onError, decisions, onDecisions, reviewable }: {
  batchId: string;
  headers: () => Record<string, string>;
  onError: (error: unknown) => void;
  decisions: Record<number, DuplicateDecision>;
  onDecisions: (value: Record<number, DuplicateDecision>) => void;
  reviewable: boolean;
}) {
  const [result, setResult] = useState<Page>();
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState("passed");
  const pageSize = 50;

  async function loadRows(next: number, selected = filter) {
    setLoading(true);
    try {
      const offset = (next - 1) * pageSize;
      const response = await apiRequest<Page>(
        `/api/v1/product-import/batches/${batchId}/rows?offset=${offset}&limit=${pageSize}&result=${selected}`,
        { headers: headers() },
      );
      setResult(response.data);
      setPage(next);
    } catch (error) {
      onError(error);
    } finally {
      setLoading(false);
    }
  }

  return <Space direction="vertical" style={{ width: "100%" }}>
    <Button loading={loading} onClick={() => void loadRows(1)}>查看冻结的标准化商品</Button>
    <Select aria-label="结果筛选" value={filter} disabled={loading} options={[
      {value: "passed", label: "预览与草稿"}, {value: "errors", label: "全部错误"}, {value: "conflicts", label: "冲突"}, {value: "suspected", label: "疑似重复"},
    ]} onChange={value => { setFilter(value); void loadRows(1, value); }} />
    {result && <>
      <Table<FrozenRow> rowKey={(row, index) => String(index) + String(row.source_row ?? row.row ?? "")} dataSource={result.items}
        pagination={false} loading={loading} columns={[
          { title: "Excel 行号", render: (_, row) => row.source_row ?? row.row ?? "—" },
          { title: "审核内容", render: (_, row) => row.input ? [row.operation ?? "CREATE", row.new_brand_name && "待审品牌 "+row.new_brand_name, ...(row.aliases ?? []), ...(row.warnings ?? []).map(w=>"仅存草稿 · "+w)].filter(Boolean).join(" / ") : "—" },
          { title: "SKU", render: (_, row) => row.input?.sku_no ?? row.sku_no ?? "" },
          { title: "原厂料号", render: (_, row) => row.input?.manufacturer_part_no ?? row.manufacturer_part_no ?? "—" },
          { title: "名称", render: (_, row) => row.input?.approved_name_cn ?? [row.field, row.message].filter(Boolean).join(" · ") },
          { title: "规格复核", render: (_, row) => row.input && <details><summary>{row.input.approved_name_en || "英文名待补"} {row.input.version_no && "v"+row.input.version_no}</summary>{row.input.spec_name}<pre>{JSON.stringify(row.input.attributes, null, 2)}</pre></details> },
          { title: "匹配依据", render: (_, row) => row.candidates?.map(candidate =>
            <div key={candidate.sku_id}>{candidate.sku_no} · {candidate.reason}</div>) },
          { title: "独立审核", render: (_, row) => {
            if (!reviewable || !row.candidates?.length || row.source_row === undefined) return null;
            const number = row.source_row;
            const value = decisions[number] ?? { row: number, decision: "NEW", reason: "" };
            return <Space>
              <Select aria-label={`第 ${number} 行处理方式`} value={value.decision}
                options={[{value: "NEW", label: "作为新 SKU"}, {value: "SKIP", label: "取消此行"}, {value: "REFER", label: "转 T023"}]}
                onChange={decision => onDecisions({...decisions, [number]: {...value, decision}})} />
              <Input aria-label={`第 ${number} 行审核原因`} maxLength={500} value={value.reason}
                onChange={event => onDecisions({...decisions, [number]: {...value, reason: event.target.value}})} />
            </Space>;
          } },
        ]} />
      <Pagination current={page} total={result.total} pageSize={pageSize}
        showSizeChanger={false} disabled={loading} onChange={next => void loadRows(next)} />
    </>}
  </Space>;
}
