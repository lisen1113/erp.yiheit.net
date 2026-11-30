"use client";

import { Alert, Button, Card, Checkbox, Form, Input, Modal, Select, Space, Table, Tag, Typography } from "antd";
import type { components } from "@yihe/contracts";
import { useRef, useState } from "react";
import { apiRequest, createIdempotentOperation } from "../../lib/api-client";
import { createAuthSession } from "../../lib/auth-session";
import { permissionState } from "../../lib/authorization";

type Warehouse = components["schemas"]["WarehouseView"];
type WarehousePage = components["schemas"]["WarehousePage"];
type Kind = Warehouse["warehouse_type"];
type Grants = components["schemas"]["EffectivePermissions"];
const endpoint = "/api/v1/warehouses";
const kinds: Record<Kind, string> = {
  normal: "正常仓", inspection: "待检仓", defective: "不良仓", after_sales: "售后仓", transit: "在途仓",
};
const types = Object.entries(kinds).map(([value, label]) => ({value, label}));
const capabilities = [
  ["allow_receipt", "允许收货"], ["allow_issue", "允许发货"],
  ["allow_adjustment", "允许调整"], ["is_virtual", "虚拟仓"],
] as const;

export default function Warehouses() {
  const [auth] = useState(createAuthSession);
  const [grants, setGrants] = useState<Grants>();
  const [challenge, setChallenge] = useState<components["schemas"]["Challenge"]>();
  const [setupUri, setSetupUri] = useState<string>();
  const [items, setItems] = useState<Warehouse[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [edit, setEdit] = useState<Warehouse | null>();
  const [error, setError] = useState("");
  const [form] = Form.useForm();
  const [modal, modalContext] = Modal.useModal();
  const kind = Form.useWatch("warehouse_type", form) as Kind | undefined;
  const pending = useRef<{identity: string; operation: ReturnType<typeof createIdempotentOperation>} | null>(null);
  const headers = () => ({...auth.authorization(), "Content-Type": "application/json"});
  const can = (action: string) => !!grants && permissionState(grants, `warehouse.${action}`) === "allowed";
  function fail(e: unknown) { setError(e instanceof Error ? e.message : "操作失败。"); }

  async function load(nextPage: number, nextFilters: Record<string, string>) {
    const query = new URLSearchParams({...nextFilters, page: String(nextPage)});
    const result = await apiRequest<WarehousePage>(`${endpoint}?${query}`, {headers: headers()});
    setItems(result.data.items); setTotal(result.data.total); setPage(nextPage);
  }

  async function login(values: {username: string; password: string; otp: string}) {
    try {
      if (challenge) {
        const payload = {challenge: challenge.challenge, code: values.otp};
        if (setupUri) await auth.enableMfa(payload); else await auth.verifyMfa(payload);
      } else {
        const result = await auth.login({username: values.username, password: values.password});
        if (result.status !== "authenticated") {
          if (result.status === "mfa_setup_required") {
            const setup = await auth.setupMfa({challenge: result.challenge, password: values.password});
            setSetupUri(setup.otpauth_uri);
          }
          setChallenge(result);
          return;
        }
      }
      setChallenge(undefined); setSetupUri(undefined);
      setGrants((await apiRequest<Grants>("/api/v1/auth/me/permissions", {headers: headers()})).data);
      await load(1, {});
    } catch (e) { fail(e); }
  }

  function defaults(value: Kind) {
    form.setFieldsValue({allow_receipt: value !== "transit", allow_issue: value === "normal",
      allow_adjustment: value === "normal", is_virtual: value === "transit"});
  }

  function open(row: Warehouse | null) {
    setEdit(row);
    form.resetFields();
    if (row) form.setFieldsValue(row);
    else { form.setFieldsValue({warehouse_type: "normal"}); defaults("normal"); }
  }

  async function write(url: `/api/${string}`, method: "POST" | "PATCH", payload: object) {
    setError("");
    try {
      const body = JSON.stringify(payload);
      const identity = JSON.stringify([url, method, body]);
      if (pending.current?.identity !== identity) {
        pending.current = {identity, operation: createIdempotentOperation(url, {method, body, headers: headers()})};
      }
      await pending.current.operation.send();
      pending.current = null;
      setEdit(undefined);
      await load(page, filters);
    } catch (e) { fail(e); }
  }

  return <main>
    {modalContext}
    <Typography.Title level={2}>仓库管理</Typography.Title>
    {error && <Alert type="error" showIcon message={error} />}
    {!grants ? <Form layout="vertical" onFinish={login}>
      {setupUri && <Typography.Paragraph copyable>{setupUri}</Typography.Paragraph>}
      {challenge ? <Form.Item name="otp" label="动态验证码" rules={[{required: true}]}><Input /></Form.Item> : <>
        <Form.Item name="username" label="用户名" rules={[{required: true}]}><Input /></Form.Item>
        <Form.Item name="password" label="密码" rules={[{required: true}]}><Input.Password /></Form.Item>
      </>}
      <Button type="primary" htmlType="submit">登录</Button>
    </Form> : <>
      <Space wrap>
        <Input.Search aria-label="搜索仓库" placeholder="编码或名称" onSearch={search => {
          const next = {...filters, search}; setFilters(next); void load(1, next).catch(fail);
        }} />
        <Select aria-label="仓库类型筛选" allowClear placeholder="仓库类型" options={types}
          onChange={value => {
            const next = {...filters, warehouse_type: value ?? ""};
            if (!value) delete next.warehouse_type;
            setFilters(next); void load(1, next).catch(fail);
          }} />
        <Select aria-label="仓库状态筛选" allowClear placeholder="全部状态"
          options={[{value: "true", label: "启用"}, {value: "false", label: "停用"}]}
          onChange={value => {
            const next = {...filters, active: value ?? ""};
            if (value === undefined) delete next.active;
            setFilters(next); void load(1, next).catch(fail);
          }} />
        {can("create") && <Button type="primary" onClick={() => open(null)}>新建仓库</Button>}
        <Button onClick={() => void auth.logout().catch(fail).finally(() => {
          setGrants(undefined); setItems([]); setEdit(undefined); pending.current = null;
        })}>退出</Button>
      </Space>
      <Table<Warehouse> rowKey="id" dataSource={items} pagination={{current: page, total, pageSize: 25,
        showSizeChanger: false, onChange: current => void load(current, filters).catch(fail)}}
        columns={[
          {title: "仓库编码", dataIndex: "warehouse_no"}, {title: "名称", dataIndex: "name"},
          {title: "类型", render: (_, row) => kinds[row.warehouse_type]},
          {title: "地址", render: (_, row) => row.address ?? "—"},
          {title: "虚拟", render: (_, row) => row.is_virtual ? <Tag>虚拟仓</Tag> : "—"},
          ...capabilities.slice(0, 3).map(([field, title]) => ({title, render: (_: unknown, row: Warehouse) => row[field] ? "是" : "否"})),
          {title: "状态", render: (_, row) => row.is_active ? "启用" : "停用"},
          {title: "操作", render: (_, row) => <Space>
            {can("edit") && <Button onClick={() => open(row)}>编辑</Button>}
            {can("disable") && <Button onClick={() => modal.confirm({
              title: row.is_active ? "停用仓库" : "启用仓库",
              content: row.name,
              onOk: () => write(`${endpoint}/${row.id}/${row.is_active ? "disable" : "enable"}`, "POST", {version_no: row.version_no}),
            })}>{row.is_active ? "停用" : "启用"}</Button>}
          </Space>},
        ]} />
      {edit !== undefined && <Card title={edit ? "编辑仓库" : "新建仓库"}>
        <Form form={form} layout="vertical" onFinish={values => {
          if (edit) void write(`${endpoint}/${edit.id}`, "PATCH", {...values, version_no: edit.version_no});
          else void write(endpoint, "POST", values);
        }}>
          {!edit && <Form.Item name="warehouse_no" label="仓库编码" rules={[{required: true}]}><Input maxLength={32} /></Form.Item>}
          <Form.Item name="name" label="仓库名称" rules={[{required: true}]}><Input maxLength={100} /></Form.Item>
          <Form.Item name="warehouse_type" label="仓库类型" rules={[{required: true}]}>
            <Select options={types} onChange={defaults} />
          </Form.Item>
          <Form.Item name="address" label="地址"><Input maxLength={500} /></Form.Item>
          <Form.Item name="contact_name" label="联系人"><Input maxLength={100} /></Form.Item>
          <Form.Item name="contact_phone" label="联系号码"><Input maxLength={64} /></Form.Item>
          <Form.Item name="description" label="说明"><Input.TextArea maxLength={500} /></Form.Item>
          <Space wrap>{capabilities.map(([field, label]) =>
            <Form.Item key={field} name={field} valuePropName="checked">
              <Checkbox disabled={kind === "transit" || (field === "allow_issue" && kind !== "normal")}>{label}</Checkbox>
            </Form.Item>
          )}</Space>
          <Space><Button type="primary" htmlType="submit">保存</Button>
            <Button onClick={() => setEdit(undefined)}>取消</Button></Space>
        </Form>
      </Card>}
    </>}
  </main>;
}
