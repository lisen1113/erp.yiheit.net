"use client";
import { Alert, Button, Card, Form, Input, Select, Space, Table, Tag } from "antd";
import { useRef, useState } from "react";
import { apiRequest, createIdempotentOperation } from "../../lib/api-client";

const root = "/api/v1/products";
type Props = {
  headers: () => Record<string,string>;
  can: (permission:string)=>boolean;
  manage: boolean;
  approve: boolean;
  onError: (error:unknown)=>void;
};
type Unit = {id:string; code:string; name:string; version_no:number; active:boolean; similar:string[]; skus:string[]; categories:string[]};
export type Tax = {id:string; code:string; name:string; rate:string; version_no:number; starts:string; ends:string|null; active:boolean; status:string; pending_close:boolean; close_on:string|null; reason:string};
type Impact = {kind:string;code:string;rate:string;state:string;tax_version_id:string|null};
type Upload = {format:"csv";content_b64:string};
type Report = {valid:number;errors:{row:number;field:string;reason:string}[];review_rows:number[];preview_hash:string;version_no:number};
export function Directories({headers,can,manage,approve,onError}:Props) {
  const [units,setUnits]=useState<Unit[]>([]);
  const [rates,setRates]=useState<Tax[]>([]);
  const [impact,setImpact]=useState<Impact[]>([]);
  const [busy,setBusy]=useState(false);
  const [reason,setReason]=useState("");
  const [end,setEnd]=useState("");
  const [kind,setKind]=useState(can("create")?"units":"taxes");
  const [preview,setPreview]=useState<{file:Upload; report:Report}>();
  const [notice,setNotice]=useState("");
  const pending=useRef<{identity:string;op:ReturnType<typeof createIdempotentOperation>}|null>(null);
  async function load(){
    const config={headers:headers()};
    const [u,t,i]=await Promise.all([
      apiRequest<Unit[]>(`${root}/unit-impact`,config),
      apiRequest<Tax[]>(`${root}/tax-versions`,config),
      apiRequest<Impact[]>(`${root}/tax-impact`,config)
    ]);
    setUnits(u.data);setRates(t.data);setImpact(i.data);
  }
  async function run(fn:()=>Promise<void>){
    setBusy(true);setNotice("");
    try {await fn();}catch(e){onError(e);}finally{setBusy(false);}
  }
  function post(url:`/api/${string}`,payload:object){
    void run(async()=>{
      const body=JSON.stringify(payload);
      if(pending.current?.identity!==url+body) pending.current={identity:url+body,op:createIdempotentOperation(url,{method:"POST",body,headers:headers()})};
      await pending.current.op.send();
      pending.current=null;setReason("");setEnd("");setPreview(undefined);setNotice("操作已保存");
      await load();
    });
  }
  function decision(v:Tax,action:string){
    post(`${root}/tax-versions/${v.id}/decision`,{version_no:v.version_no,reason,action,ends:action==="request_close"?end:null});
  }
  async function template(){
    const response=await fetch(`${root}/directories/${kind}/template`,{headers:headers()});
    if(!response.ok) throw new Error("无法下载模板");
    const a=document.createElement("a");
    a.href=URL.createObjectURL(await response.blob()); a.download=kind+".csv";a.click();URL.revokeObjectURL(a.href);
  }
  async function inspect(file:File){
    setPreview(undefined);
    if(file.size>1048576) throw new Error("文件超过 1 MiB");
    let binary="";
    for(const b of new Uint8Array(await file.arrayBuffer()))binary+=String.fromCharCode(b);
    const data:Upload={format:"csv",content_b64:btoa(binary)};
    const result=await apiRequest<Report>(`${root}/directories/${kind}/preview`,{headers:headers(),method:"POST",body:JSON.stringify(data)});
    setPreview({file:data,report:result.data});
  }
  const blocked=busy||!reason.trim();
  return <Space direction="vertical" style={{width:"100%"}}>
    <Card title="单位与税率治理" extra={<Button loading={busy} onClick={()=>void run(load)}>加载 / 刷新清单</Button>}>
      {notice&&<Alert type="success" message={notice}/>}
      <Input aria-label="变更或复核原因" maxLength={200} placeholder="变更或复核原因（必填）" value={reason} onChange={e=>setReason(e.target.value)}/>
      <Table<Unit> dataSource={units} rowKey="id" size="small" columns={[
        {title:"单位",render:(_,u)=>u.code+" · "+u.name},
        {title:"同名待核对",render:(_,u)=>u.similar.join("、")},
        {title:"启用分类 / SKU 引用",render:(_,u)=>[...u.categories,...u.skus].join("、")||"无"},
        {title:"状态",render:(_,u)=><>{u.active?"启用":"停用"} {can("disable")&&<Button disabled={blocked||u.active&&!!(u.categories.length+u.skus.length)} onClick={()=>post(`${root}/units/${u.id}/status`,{version_no:u.version_no,active:!u.active,reason})}>{u.active?"停用":"启用"}</Button>}</>}
      ]}/>
    </Card>
    <Card title="税率版本与财务复核">
      {manage&&<>
        <Form layout="inline" onFinish={values=>post(`${root}/tax-versions`,{...values,ends:values.ends||null,reason})}>
          {["code","name","rate","starts","ends"].map((k,i)=><Form.Item key={k} name={k} label={["编码","含义","税率（如 0.13）","生效日","结束日"][i]} rules={[{required:i<4}]}><Input type={i>=3?"date":"text"} style={{width:140}}/></Form.Item>)}
          <Button htmlType="submit" disabled={blocked}>提交税率草稿</Button>
        </Form>
        <label>提前收口的最后有效日 <input type="date" value={end} onChange={e=>setEnd(e.target.value)}/></label>
      </>}
      <Table<Tax> dataSource={rates} size="small" rowKey="id" columns={[
        {title:"编码 / 含义",render:(_,v)=>v.code+" · "+v.name},
        {title:"税率",dataIndex:"rate"},
        {title:"有效期（含首尾）",render:(_,v)=>v.starts+" 至 "+(v.ends||"长期")},
        {title:"状态",render:(_,v)=><Tag>{v.pending_close?(v.close_on?"待收口 "+v.close_on:"待停用"):v.active?"生效中":v.status}</Tag>},
        {title:"原因",dataIndex:"reason"},
        {title:"操作",render:(_,v)=><Space>
          {approve&&(v.pending_close||v.status==="DRAFT")&&<>
            <Button disabled={blocked} onClick={()=>decision(v,"approve")}>批准</Button>
            <Button disabled={blocked} onClick={()=>decision(v,"reject")}>驳回</Button>
          </>}
          {manage&&v.status==="PUBLISHED"&&!v.pending_close&&<>
            <Button disabled={blocked||!end} onClick={()=>decision(v,"request_close")}>申请收口</Button>
            <Button disabled={blocked} onClick={()=>decision(v,"request_disable")}>申请停用</Button>
          </>}
        </Space>}
      ]}/>
    </Card>
    <Card title="存量影响清单（只读）">
      <Table<Impact> size="small" dataSource={impact} rowKey={r=>r.kind+r.code} columns={[
        {title:"来源",dataIndex:"kind"},{title:"编码",dataIndex:"code"},{title:"保留税率",dataIndex:"rate"},
        {title:"来源版本",dataIndex:"tax_version_id"},{title:"状态",render:(_,v)=>v.state==="LEGACY"?"历史未关联":v.state==="ACTIVE"?"有效":"已失效"}
      ]}/>
    </Card>
    {can("import")&&(can("create")||manage)&&<Card title="独立 CSV 导入 · 最多 500 行，单位只新增，税率只进草稿">
      <Space wrap>
        <Select disabled={busy} value={kind} onChange={v=>{setKind(v);setPreview(undefined);}} options={[{value:"units",label:"计量单位",disabled:!can("create")},{value:"taxes",label:"税率",disabled:!manage}]}/>
        <Button onClick={()=>void run(template)}>下载模板</Button>
        <input key={kind} type="file" accept=".csv" disabled={busy} onChange={e=>{const f=e.target.files?.[0];if(f)void run(()=>inspect(f));e.target.value="";}}/>
      </Space>
      {preview&&<>
        <p>通过 {preview.report.valid} 行，同名待复核行 {preview.report.review_rows.join("、")||"无"}</p>
        {preview.report.errors.map(e=><p key={e.row}>第 {e.row} 行 · {e.field} · {e.reason}</p>)}
        <Button disabled={busy||!!preview.report.errors.length||!preview.report.valid} onClick={()=>post(`${root}/directories/${kind}/commit`,{file:preview.file,preview_hash:preview.report.preview_hash,version_no:preview.report.version_no})}>核对后提交整批</Button>
      </>}
    </Card>}
  </Space>;
}
