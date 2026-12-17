"use client";

import { Alert, Button, Checkbox, Divider, Form, Input, Popconfirm, Space, Table, Tag } from "antd";
import { useRef, useState } from "react";
import type { components } from "@yihe/contracts";
import { apiRequest, ApiRequestError, createIdempotentOperation } from "../../lib/api-client";

type Contact = components["schemas"]["ContactView"];
type Props = { customer: string; headers: HeadersInit; edit: boolean; disable: boolean };
type Values = Pick<Contact, "name" | "mobile" | "email"> & {is_primary?: boolean};

export function Contacts({ customer, headers, edit, disable }: Props) {
  const path = ("/api/v1/customers/" + customer + "/contacts") as `/api/${string}`;
  const [rows, setRows] = useState<Contact[]>();
  const [editing, setEditing] = useState<Contact | null>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<{body: string; operation: ReturnType<typeof createIdempotentOperation>} | null>(null);
  const primary = rows?.find(row => row.is_primary);

  async function load() {
    const response = await apiRequest<Contact[]>(path, {headers, cache:"no-store"});
    setRows(response.data);
  }

  async function run(task: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await task();
    } catch (e) {
      if (e instanceof ApiRequestError && [401,403,404].includes(e.status)) {
        setRows(undefined);
        setEditing(undefined);
      }
      setError(e instanceof ApiRequestError && e.code === "CUSTOMER_CONTACT_DUPLICATE"
        ? "该客户已有同名且电话或邮箱相同的联系人，请核对。"
        : e instanceof ApiRequestError && e.status === 409
        ? "记录或主联系人已变化，请刷新后核对。"
        : e instanceof Error ? e.message : "操作失败");
    } finally {
      setBusy(false);
    }
  }

  async function submit(data: object) {
    const body = JSON.stringify(data);
    if (pending.current?.body !== body) {
      const requestHeaders = new Headers(headers);
      requestHeaders.set("Content-Type", "application/json");
      pending.current = {body, operation:createIdempotentOperation(path,{method:"POST",body,headers:requestHeaders})};
    }
    await pending.current.operation.send();
    pending.current = null;
    setEditing(undefined);
    setRows(undefined);
    await load();
  }

  function change(row: Contact, action: string) {
    return run(() => submit({action, id:row.id, version_no:row.version_no,
      expected_primary_id:action==="primary" ? primary?.id ?? null : undefined}));
  }

  async function download(format: string) {
    const res = await fetch(path+"/template?format="+format,{headers});
    if (!res.ok) throw Error("模板下载失败");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await res.blob());
    a.download = "客户联系人."+format;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  async function upload(file: File) {
    if (file.size > 2097152) throw Error("文件超过 2 MiB");
    const content = await new Promise<string>((resolve,reject)=>{
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1]);
      reader.onerror = () => reject(Error("文件读取失败"));
      reader.readAsDataURL(file);
    });
    await submit({action:"import",format:file.name.split(".").pop()?.toLowerCase(),content});
  }

  return <>
    <Divider orientation="left">客户联系人</Divider>
    <Space wrap>
      <Button loading={busy} onClick={()=>{setEditing(undefined); void run(load);}}>{rows?"刷新联系人":"查看联系人"}</Button>
      {rows && edit && <Button disabled={busy} type="primary" onClick={()=>setEditing(null)}>新增联系人</Button>}
    </Space>
    {error && <Alert type="error" message={error}/>}
    {rows && <>
      {rows.some(r=>r.review_ids?.length) && <Alert type="warning" message="发现同名或共用联系方式的记录，请人工核对。系统不会自动合并。"/>}
      <Table<Contact> rowKey="id" size="small" dataSource={rows} pagination={{pageSize:8}} columns={[
        {title:"姓名",render:(_,r)=><>{r.name} {r.is_primary && <Tag color="blue">主联系人</Tag>}{!r.is_active && <Tag>停用</Tag>}</>},
        {title:"联系方式",render:(_,r)=><>{r.mobile || "—"}<br/>{r.email || "—"}</>},
        {title:"疑似重复",render:(_,r)=>rows.filter(x=>r.review_ids?.includes(x.id)).map(x=>x.name).join("、") || "—"},
        {title:"操作",render:(_,r)=><Space wrap>
          {edit && r.is_active && <>
            <Button size="small" disabled={busy} onClick={()=>setEditing(r)}>编辑联系人</Button>
            <Popconfirm title={r.is_primary?"取消主联系人？":"将 "+r.name+" 设为主联系人？"} onConfirm={()=>change(r,r.is_primary?"unmark":"primary")}>
              <Button size="small" disabled={busy}>{r.is_primary?"取消主标记":"设为主联系人"}</Button>
            </Popconfirm>
          </>}
          {disable && <Popconfirm title={r.is_active?"停用后不会自动递补主联系人，确认停用？":"确认启用为普通联系人？"} onConfirm={()=>change(r,r.is_active?"disable":"enable")}>
            <Button size="small" disabled={busy}>{r.is_active?"停用":"启用"}</Button>
          </Popconfirm>}
        </Space>}
      ]}/>
      {editing !== undefined && edit && <Form key={editing?.id || "new"} layout="vertical" initialValues={editing ?? {}}
        onFinish={(v:Values)=>run(()=>submit(editing
          ? {action:"edit",id:editing.id,version_no:editing.version_no,name:v.name,mobile:v.mobile,email:v.email}
          : {action:"create",...v}))}>
        <Form.Item name="name" label="联系人姓名" rules={[{required:true,whitespace:true}]}><Input maxLength={100}/></Form.Item>
        <Form.Item name="mobile" label="手机"><Input maxLength={32}/></Form.Item>
        <Form.Item name="email" label="邮箱"><Input maxLength={200}/></Form.Item>
        {!editing && !primary && <Form.Item name="is_primary" valuePropName="checked"><Checkbox>设为主联系人</Checkbox></Form.Item>}
        <Space><Button htmlType="submit" loading={busy}>保存联系人</Button><Button onClick={()=>setEditing(undefined)}>取消</Button></Space>
      </Form>}
      {edit && <details><summary>批量新增联系人</summary>
        <p>仅写入本客户。最多 500 行，手机按文本填写，主联系人填 1 或 0。整批校验通过后保存。</p>
        <Space wrap>{["csv","xlsx"].map(f=><Button key={f} onClick={()=>run(()=>download(f))}>{f.toUpperCase()} 模板</Button>)}
          <input type="file" accept=".csv,.xlsx" disabled={busy} onChange={e=>{
            const file=e.target.files?.[0]; e.target.value="";
            if(file && confirm("确认导入 "+file.name+" 到本客户？")) void run(()=>upload(file));
          }}/>
        </Space>
      </details>}
    </>}
  </>;
}
