import { Button, Pagination, Select, Space, Table } from "antd";
import { useState } from "react";
import { apiRequest } from "../../lib/api-client";

type FrozenRow = {
  source_row?: number;
  row?: number; sku_no?: string; manufacturer_part_no?: string; field?: string; message?: string;
  input?: { sku_no: string; manufacturer_part_no?: string; approved_name_cn: string };
};
type Page = { items: FrozenRow[]; total: number };

export function ImportRows({ batchId, headers, onError }: {
  batchId: string;
  headers: () => Record<string, string>;
  onError: (error: unknown) => void;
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
      {value: "passed", label: "通过"}, {value: "errors", label: "全部错误"}, {value: "conflicts", label: "冲突"},
    ]} onChange={value => { setFilter(value); void loadRows(1, value); }} />
    {result && <>
      <Table<FrozenRow> rowKey={(row, index) => String(index) + String(row.source_row ?? row.row ?? "")} dataSource={result.items}
        pagination={false} loading={loading} columns={[
          { title: "Excel 行号", render: (_, row) => row.source_row ?? row.row ?? "—" },
          { title: "SKU", render: (_, row) => row.input?.sku_no ?? row.sku_no ?? "" },
          { title: "原厂料号", render: (_, row) => row.input?.manufacturer_part_no ?? row.manufacturer_part_no ?? "—" },
          { title: "名称", render: (_, row) => row.input?.approved_name_cn ?? [row.field, row.message].filter(Boolean).join(" · ") },
        ]} />
      <Pagination current={page} total={result.total} pageSize={pageSize}
        showSizeChanger={false} disabled={loading} onChange={next => void loadRows(next)} />
    </>}
  </Space>;
}
