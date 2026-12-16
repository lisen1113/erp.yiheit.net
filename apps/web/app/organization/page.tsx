"use client";

import { Alert, Button, Card, Checkbox, Form, Input, Select, Space, Table, Tabs } from "antd";
import { useRef, useState } from "react";
import type { components } from "@yihe/contracts";
import { apiRequest, createIdempotentOperation } from "../../lib/api-client";
import { createAuthSession } from "../../lib/auth-session";

const base = "/api/v1/organization";
const labels = {department:"部门", employee:"员工", department_grant:"子树授权", handover:"业务交接"};
type Kind = keyof typeof labels;
type Row = {id:string; version_no:number; name:string; kind:string; employee_id:string;
  department_id:string; parent_id?:string; pending_assignment?:boolean; is_active:boolean;
  employee_no?:string; code?:string; user_id?:string; permission?:string};
type Records = Record<Exclude<Kind,"handover">,Row[]> & {capabilities:{manage:boolean;subtree:boolean;handover:boolean}[]};
type Impact = {preview:string; departments:number; employees:number; gained_grants:string[]; lost_grants:string[]};
const rules = [{required:true,message:"请填写此项"}];

export default function Organization(){
  const [auth] = useState(createAuthSession);
  const [challenge,setChallenge] = useState<components["schemas"]["Challenge"]>();
  const [uri,setUri] = useState("");
  const [data,setData] = useState<Records>();
  const [kind,setKind] = useState<Kind>("department");
  const [editing,setEditing] = useState<Row>();
  const [items,setItems] = useState<Row[]>([]);
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const [form] = Form.useForm();
  const last = useRef<{key:string; operation:ReturnType<typeof createIdempotentOperation>} | null>(null);
  const headers = () => ({...auth.authorization(),"Content-Type":"application/json"});
  async function run(action:()=>Promise<void>){
    setBusy(true);setError("");
    try{await action()}catch(e){setError(e instanceof Error?e.message:"操作失败")}finally{setBusy(false)}
  }
  async function refresh(){
    const result=(await apiRequest<Records>("/api/v1/organization/records",{headers:headers()})).data;
    const access=result.capabilities[0];
    if(!access.manage && (kind==="department"||kind==="employee")){
      setKind(access.subtree?"department_grant":"handover");
      if(!access.subtree) await pending();
    }
    setData(result);
  }
  async function login(v:{username:string;password:string;otp:string}){
    if(challenge){
      const input={challenge:challenge.challenge,code:v.otp};
      if(uri) await auth.enableMfa(input); else await auth.verifyMfa(input);
    }else{
      const result=await auth.login({username:v.username,password:v.password});
      if(result.status!=="authenticated"){
        if(result.status==="mfa_setup_required") setUri((await auth.setupMfa({challenge:result.challenge,password:v.password})).otpauth_uri);
        setChallenge(result);return;
      }
    }
    setUri("");setChallenge(undefined);await refresh();
  }
  function edit(row?:Row){
    setEditing(row);form.resetFields();
    if(row) form.setFieldsValue(kind==="handover"?{}:row);
  }
  async function pending(employee?:string){
    const query=employee?"?employee="+employee:"";
    setItems((await apiRequest<Row[]>(("/api/v1/organization/handover"+query) as "/api/v1/organization/handover",{headers:headers()})).data);
  }
  async function send(path:"records"|"handover"|"import",payload:object){
    const body=JSON.stringify(payload),key=path+body;
    if(last.current?.key!==key) last.current={key,operation:createIdempotentOperation("/api/v1/organization/"+path as "/api/v1/organization/records",{method:"POST",headers:headers(),body})};
    await last.current.operation.send(); last.current=null;
    edit();await refresh();if(path==="handover") await pending();
  }
  async function save(values:Record<string,unknown>){
    if(kind==="handover") delete values.is_active;
    if(editing){
      values.id=editing.id;values.version_no=editing.version_no;
      if(kind==="handover") values.kind=editing.kind;
      if(kind==="employee" && editing.is_active && !values.is_active && !confirm("停用将立即撤销登录会话、子树授权和产品负责人授权，确认继续？"))return;
      if(kind==="department" && (values.parent_id??null)!==(editing.parent_id??null)){
        const query=new URLSearchParams({department:editing.id});
        if(values.parent_id) query.set("parent",String(values.parent_id));
        const {data:i}=await apiRequest<Impact>(("/api/v1/organization/move-preview?"+query) as "/api/v1/organization/move-preview",{headers:headers()});
        if(!confirm("移动影响 "+i.departments+" 个部门、"+i.employees+" 位员工。新增授权 "+i.gained_grants.length+"，失去授权 "+i.lost_grants.length+"。确认移动？"))return;
        values.preview=i.preview;
      }
    }
    await send(kind==="handover"?"handover":"records",values);
  }
  async function download(format:string){
    const res=await fetch(base+"/template?kind="+kind+"&format="+format,{headers:headers()});
    if(!res.ok) throw Error("模板下载失败，请核对权限");
    const a=document.createElement("a");a.href=URL.createObjectURL(await res.blob());a.download=kind+"."+format;a.click();URL.revokeObjectURL(a.href);
  }
  async function upload(file:File){
    if(file.size>2097152) throw Error("文件超过 2 MiB");
    const reader=new FileReader();
    const content=await new Promise<string>((resolve,reject)=>{reader.onload=()=>resolve(String(reader.result).split(",")[1]);reader.onerror=reject;reader.readAsDataURL(file)});
    await send("import",{kind,format:file.name.split(".").pop()?.toLowerCase(),content});
  }
  const options=(rows:Row[])=>rows.filter(r=>r.is_active&&!r.pending_assignment).map(r=>({value:r.id,label:r.name+" · "+(r.employee_no||r.code)}));
  const departments=options(data?.department??[]), people=options(data?.employee??[]);
  return <main><Card title="部门与员工">
    {error&&<Alert type="error" message={error}/>}
    {!data?<Form onFinish={v=>run(()=>login(v))}>{challenge?<>{uri&&<code>{uri}</code>}<Form.Item name="otp" label="动态验证码" rules={rules}><Input/></Form.Item></>:<>
      <Form.Item name="username" label="用户名" rules={rules}><Input/></Form.Item><Form.Item name="password" label="密码" rules={rules}><Input.Password/></Form.Item></>}
      <Button htmlType="submit" loading={busy}>登录</Button></Form>:<>
      <Tabs activeKey={kind} items={Object.entries(labels).filter(([key])=>key==="department_grant"?data.capabilities[0].subtree:key==="handover"?data.capabilities[0].handover:data.capabilities[0].manage).map(([key,label])=>({key,label}))} onChange={k=>{edit();setKind(k as Kind);setItems([]);if(k==="handover")void run(()=>pending())}}/>
      {(kind==="department"||kind==="employee")&&<Space>
        {["csv","xlsx"].map(f=><Button key={f} onClick={()=>run(()=>download(f))}>{f.toUpperCase()} 模板</Button>)}
        <label>批量新增 <input type="file" disabled={busy} accept=".csv,.xlsx" onChange={e=>{const file=e.target.files?.[0];e.target.value="";if(file)void run(()=>upload(file))}}/></label>
      </Space>}
      {kind==="handover"&&<Select style={{width:300}} allowClear placeholder="未分派事项或选择在职员工预览" options={people} onChange={v=>{edit();void run(()=>pending(v))}}/>}
      <Table<Row> rowKey="id" dataSource={kind==="handover"?items:data[kind]} columns={[
        {title:"编码 / 用户 / 事项",render:(_,r)=>r.code||r.employee_no||r.user_id||r.id},
        {title:"名称 / 权限 / 类型",render:(_,r)=>r.name||r.permission||r.kind},
        {title:"上级 / 部门 / 原负责人",render:(_,r)=>kind==="handover"?data.employee.find(e=>e.id===r.employee_id)?.name:data.department.find(d=>d.id===(r.department_id||r.parent_id))?.name},
        {title:"状态",render:(_,r)=>kind==="handover"?"待交接":r.pending_assignment?"待分配":r.is_active?"启用":"停用"},
        {title:"操作",render:(_,r)=><Button disabled={r.pending_assignment||busy} onClick={()=>edit(r)}>{kind==="handover"?"指定接手人":"编辑"}</Button>}
      ]}/>
      <Form form={form} layout="vertical" preserve={false} initialValues={{is_active:true}} onFinish={v=>run(()=>save(v))}>
        {kind==="department"&&<><Form.Item name="code" label="部门编码" rules={rules}><Input/></Form.Item>
        <Form.Item name="parent_id" label="上级部门"><Select allowClear options={departments.filter(d=>d.value!==editing?.id)}/></Form.Item>
        <Form.Item name="manager_id" label="部门负责人"><Select allowClear options={people}/></Form.Item></>}
        {kind==="employee"&&<><Form.Item name="employee_no" label="员工编号" rules={rules}><Input/></Form.Item>
        <Form.Item name="mobile" label="手机"><Input/></Form.Item><Form.Item name="email" label="邮箱"><Input/></Form.Item>
        <Form.Item name="is_salesperson" valuePropName="checked"><Checkbox>销售人员</Checkbox></Form.Item></>}
        {(kind==="employee"||kind==="department")&&<Form.Item name="name" label="名称" rules={rules}><Input/></Form.Item>}
        {kind==="department_grant"&&<><Form.Item name="user_id" label="用户 UUID" rules={rules}><Input disabled={!!editing}/></Form.Item>
        <Form.Item name="permission" label="子树业务权限" rules={rules}><Select disabled={!!editing} options={["customer","supplier"].flatMap(k=>["view","edit","create","disable"].map(a=>({value:k+"."+a})))}/></Form.Item></>}
        {(kind==="employee"||kind==="department_grant")&&<Form.Item name="department_id" label="所属部门" rules={rules}><Select options={departments}/></Form.Item>}
        {kind==="handover"?<><Form.Item name="employee_id" label="接手员工" rules={rules}><Select options={people}/></Form.Item><Form.Item name="reason" label="交接原因" rules={rules}><Input/></Form.Item></>:<Form.Item name="is_active" valuePropName="checked"><Checkbox>启用</Checkbox></Form.Item>}
        <Space><Button type="primary" disabled={kind==="handover"&&!editing} loading={busy} htmlType="submit">{editing?"确认变更":"新增"}</Button><Button onClick={()=>edit()}>重置</Button></Space>
      </Form>
    </>}
  </Card></main>
}
