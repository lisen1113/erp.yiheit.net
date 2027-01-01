"use client";
import {TemplateLibrary,Binding,Frozen,type Preview} from "./template-panel";
import {Alert, Button, Card, Input, Select, Space, Table} from "antd";
import {useRef, useState} from "react";
import type {components} from "@yihe/contracts";
import {apiRequest, createIdempotentOperation} from "../../lib/api-client";

type Draft=components["schemas"]["DraftContract"];
type Edit=components["schemas"]["EditContract"];
type Summary={id:string;contract_no:string;language:string;version_no:number;quotation_version_id:string;amount_incl_tax:string};
type Detail=Summary & {selected_version:number;source_stale:boolean;reason:string;created_at:string;
 snapshot:{binding?:Preview;missing:string[];payment_terms?:string;delivery_terms?:string;delivery_address?:string;signing_date?:string};
 parties:{buyer:{name:string;contact?:{name:string}};seller:{company_name:string}};
 lines:{line_no:string;name:string;quantity:string;unit_price:string;amount_incl_tax:string}[]};
const root="/api/v1/sales-contracts";
export function ContractPanel({quote,headers,run,busy,contacts}:{quote:{id:string;version_no:number;version_id:string;quote_no:string};headers:()=>HeadersInit;run:(fn:()=>Promise<void>)=>Promise<void>;busy:boolean;contacts:{value:string;label:string}[]}){
 const [language,lang]=useState<Draft["language"]>("zh");
 const [reason,setReason]=useState("");
 const [confirm,setConfirm]=useState(false);
 const [address,setAddress]=useState("");
 const [contact,setContact]=useState<string>();
 const [date,setDate]=useState("");
 const [rows,setRows]=useState<Summary[]>([]);
 const [offset,page]=useState(0);
 const [detail,setDetail]=useState<Detail>();
 const retry=useRef<{signature:string;send:()=>Promise<{data:{resource_id:string}}>}|null>(null);
 async function list(n:number){
   const res=await apiRequest<Summary[]>(`${root}?quotation_id=${quote.id}&limit=10&offset=${n}`,{headers:headers()});
   setRows(res.data);page(n);
 }
 async function read(id:string,v?:number){
   const res=await apiRequest<Detail>(`${root}/${id}${v?"?version_no="+v:""}`,{headers:headers()});
   setDetail(res.data);setReason("");setAddress("");setContact(undefined);setDate("");
 }
 async function submit(path:`/api/${string}`,input:Draft|Edit){
   const body=JSON.stringify(input);
   const signature=path+body;
   if(retry.current?.signature!==signature)retry.current={signature,...createIdempotentOperation<{resource_id:string}>(path,{method:"POST",headers:headers(),body})};
   const res=await retry.current.send();
   retry.current=null;
   await read(res.data.resource_id);await list(0);
 }
 return <Card title="销售合同 · 草稿">
 <TemplateLibrary headers={headers} run={run} busy={busy}/>
 <Alert type="warning" message="仅生成结构化草稿。合同审批及签发尚未接入，禁止对外使用。"/>
 <p>来源 {quote.quote_no} · 第 {quote.version_no} 版　销售合同 A4（占位）</p>
 <Space wrap>
 <Select value={language} onChange={lang} options={[{label:"中文",value:"zh"},{label:"英文",value:"en"},{label:"中英对照",value:"bilingual"}]}/>
 <label><input type="checkbox" checked={confirm} onChange={e=>setConfirm(e.target.checked)}/>确认从客户主档补充税号及注册地址</label>
 <Input placeholder="另建草稿或修订原因" value={reason} onChange={e=>setReason(e.target.value)}/>
 <Button disabled={busy} onClick={()=>void run(()=>submit(`/api/v1/quotations/${quote.id}/contract-drafts`,{quotation_version_id:quote.version_id,version_no:quote.version_no,template_code:"SALES.CONTRACT.CUSTOMER.A4",language,confirm_party_details:confirm,additional_reason:reason.trim()||undefined}))}>生成独立草稿</Button>
 <Button onClick={()=>void run(()=>list(0))}>查询本报价合同</Button></Space>
 {rows.map(row=><p key={row.id}><Button onClick={()=>void run(()=>read(row.id))}>{row.contract_no} · {row.language} · v{row.version_no} · ￥{row.amount_incl_tax}</Button></p>)}
 <Space><Button disabled={!offset} onClick={()=>void run(()=>list(offset-10))}>上一页</Button><Button disabled={rows.length!==10} onClick={()=>void run(()=>list(offset+10))}>下一页</Button></Space>
 {detail&&<Card title={detail.contract_no+" · v"+detail.selected_version}>
 <Space><Button disabled={detail.selected_version===1} onClick={()=>void run(()=>read(detail.id,detail.selected_version-1))}>上一版</Button>
 <Button disabled={detail.selected_version===detail.version_no} onClick={()=>void run(()=>read(detail.id,detail.selected_version+1))}>下一版</Button></Space>
 <p>{detail.created_at} · {detail.reason}</p>
 <p>买方 {detail.parties.buyer.name}　联系人 {detail.parties.buyer.contact?.name}　卖方 {detail.parties.seller.company_name}</p>
 <p>付款 {detail.snapshot.payment_terms}　交付 {detail.snapshot.delivery_terms}　地址 {detail.snapshot.delivery_address}　签订日期 {detail.snapshot.signing_date}</p>
 <Table rowKey="line_no" size="small" dataSource={detail.lines} columns={[{title:"商品",dataIndex:"name"},{title:"数量",dataIndex:"quantity"},{title:"报价单价",dataIndex:"unit_price"},{title:"含税金额",dataIndex:"amount_incl_tax"}]}/>
 <p>含税合计 ￥{detail.amount_incl_tax}</p>
 <Alert type="error" message={"正式合同待补项 "+detail.snapshot.missing.join("、")}/>
 {detail.snapshot.binding&&<Frozen value={detail.snapshot.binding}/>}
 {!detail.source_stale&&detail.selected_version===detail.version_no&&<Binding key={detail.id+detail.version_no} headers={headers} run={run} busy={busy} id={detail.id} version={detail.version_no} language={detail.language} reload={()=>read(detail.id)}/>}
 {detail.source_stale||detail.quotation_version_id!==quote.version_id||detail.selected_version!==detail.version_no?<p>来源已变化或正在查看历史版本，仅供追溯。</p>:<Space wrap>
 <Input placeholder="新交付地址" value={address} onChange={e=>setAddress(e.target.value)}/>
 <Input type="date" aria-label="签订日期" value={date} onChange={e=>setDate(e.target.value)}/>
 <Select style={{width:160}} placeholder="变更联系人" options={contacts} value={contact} onChange={setContact} allowClear/>
 <Button disabled={busy||!reason.trim()||!(address.trim()||date||contact)} onClick={()=>void run(()=>submit(`${root}/${detail.id}/versions`,{version_no:detail.version_no,delivery_address:address.trim()||undefined,contact_id:contact,signing_date:date||undefined,reason}))}>保存新版本</Button>
 </Space>}
 </Card>}
 </Card>
}
