"use client";
import {Alert,Button,Card,Input,Select,Space,Table} from "antd";
import {useRef,useState} from "react";
import {apiRequest,createIdempotentOperation} from "../../lib/api-client";
type Context={headers:()=>HeadersInit;run:(fn:()=>Promise<void>)=>Promise<void>;busy:boolean};
type Template={id:string;edition:number;state:string;version_no:number;sha256:string;content:{code:string;language:string;synthetic:boolean};review_evidence?:string};
type TextPair={name:string;description:string};
type Row={line_no:string;sku_no:string;mpn:string;zh?:TextPair;en?:TextPair;quantity:string;unit:string;unit_price:string;tax_rate:string;amount_incl_tax:string};
export type Preview={edition:number;preview_hash:string;previous_edition:number;changed_sections:string[];removed_sections:string[];sections:{number:string;key:string;zh?:string;en?:string}[];lines:Row[];missing:string[];differences:string[];shared:{net:string;tax:string;total:string;bank?:string}};
type Supplement={id:string;fields:Record<string,string>;sha256:string;evidence:string;reviewer?:string};
const base="/api/v1/contract-templates";
function useWrite(headers:Context["headers"]){
 const last=useRef<{signature:string;send:()=>Promise<unknown>}|null>(null);
 return async (path:`/api/${string}`,input:unknown)=>{
 const body=JSON.stringify(input),signature=path+body;
 if(last.current?.signature!==signature)last.current={signature,...createIdempotentOperation(path,{method:"POST",headers:headers(),body})};
 await last.current.send();last.current=null;
 };
}
function example(lang:string){
 const clause=(key:string,zh:string,en:string)=>({key,zh:lang==="en"?"":zh,en:lang==="zh"?"":en});
 return JSON.stringify({code:"LAB",synthetic:true,language:lang,priority:lang==="bilingual"?"zh":null,clauses:[
 clause("PARTIES","测试专用 {contract_no} {date} 买方 {buyer} 卖方 {seller}","Test only {contract_no} {date} Buyer {buyer} Seller {seller}"),
 clause("GOODS","商品 {items} 合计 {currency} {total}","Products {items} Total {currency} {total}"),
 clause("TERMS","付款 {payment} 交付 {delivery} 账户 {bank}","Payment {payment} Delivery {delivery} Account {bank}"),
 ...(lang==="bilingual"?[clause("PRIORITY","{priority}","{priority}")]:[])]},null,2);
}
export function TemplateLibrary({headers,run,busy}:Context){
 const [mode,set]=useState("manage"),[items,list]=useState<Template[]>([]),[reason,note]=useState(""),[body,edit]=useState(example("bilingual"));
 const send=useWrite(headers);
 async function refresh(){list((await apiRequest<Template[]>(`${base}?mode=${mode}`,{headers:headers()})).data)}
 async function create(){
 const content=JSON.parse(body);
 const previous=items.filter(x=>x.content.code===content.code&&x.content.language===content.language&&("contract_type" in x.content?x.content.contract_type:"main")===(content.contract_type??"main"));
 await send(base,{version_no:Math.max(0,...previous.map(x=>x.edition)),content});await refresh();
 }
 return <details><summary>合同条款库 · 维护 / 法务 / 发布</summary>
 <Space wrap><Select value={mode} onChange={v=>{set(v);list([])}} options={["manage","legal","publish"].map((value,i)=>({value,label:["维护","法务","发布"][i]}))}/>
 <Button onClick={()=>void run(refresh)}>读取版本</Button>
 <Input placeholder="操作原因或法务复核凭据" value={reason} onChange={e=>note(e.target.value)}/></Space>
 {mode==="manage"&&<><p>选择合成样本或复制既有内容，新版需重新送审。数字只能通过字段绑定。</p>
 {["zh","en","bilingual"].map((l,i)=><Button key={l} onClick={()=>edit(example(l))}>{["中文","英文","中英对照"][i]}样本</Button>)}
 <Input.TextArea rows={10} value={body} onChange={e=>edit(e.target.value)}/>
 <Button disabled={busy} onClick={()=>void run(create)}>新建内容版次</Button></>}
 {items.map(t=>{
 const action=mode==="manage"&&!t.content.synthetic&&t.state==="draft"?"submit":mode==="legal"&&t.state==="pending"?"review":mode==="publish"&&t.state==="approved"&&!t.content.synthetic?"activate":mode==="publish"&&t.state==="active"?"disable":null;
 return <Card size="small" key={t.id} title={label(t)}>
 <pre style={{whiteSpace:"pre-wrap"}}>{JSON.stringify(t.content,null,2)}</pre>
 <p>{t.sha256} {t.review_evidence}</p>
 {mode==="manage"&&<Button onClick={()=>edit(JSON.stringify(t.content,null,2))}>复制内容</Button>}
 {action&&<Button disabled={busy||!reason.trim()} onClick={()=>void run(async()=>{await send(`${base}/${t.id}/actions`,{action,version_no:t.version_no,sha256:t.sha256,reason});note("");await refresh()})}>{{submit:"提交",review:"法务核准",activate:"启用",disable:"停用"}[action]}</Button>}</Card>})}</details>
}
function label(t:Template){return [t.content.code,t.content.language,"v"+t.edition,t.state,t.content.synthetic?"仅测试":""].join(" · ")}
export function Frozen({value:v}:{value:Preview}){
 return <Card size="small" title={`条款 v${v.previous_edition} → v${v.edition} · DRAFT_ONLY`}>
 <p>变更 {[...v.changed_sections,...v.removed_sections].join("、")||"无"}</p>
 {v.sections.map(s=><div key={s.key}><b>{s.number}. {s.key}</b><div>{s.zh}</div><div>{s.en}</div></div>)}
 <Table<Row> size="small" rowKey="line_no" scroll={{x:860}} dataSource={v.lines} columns={[{title:"SKU",dataIndex:"sku_no"},{title:"MPN",dataIndex:"mpn"},{title:"名称与规格",render:(_,r)=><>{[r.zh,r.en].map((p,i)=>p&&<div key={i}>{p.name} · {p.description}</div>)}</>},...["quantity","unit","unit_price","tax_rate","amount_incl_tax"].map((dataIndex,i)=>({title:["数量","单位","单价","税率","含税金额"][i],dataIndex}))]}/>
 <p>未税 {v.shared.net}　税额 {v.shared.tax}　含税 {v.shared.total} CNY　{v.shared.bank}</p>
 {v.missing.length>0&&<Alert type="warning" message={"缺项 "+v.missing.join("、")}/>}
 {v.differences.length>0&&<Alert type="error" message={"来源不一致 "+v.differences.join("、")}/>}</Card>
}
export function Binding({headers,run,busy,id,version,language,reload}:Context&{id:string;version:number;language:string;reload:()=>Promise<void>}){
 const path=`/api/v1/sales-contracts/${id}` as const;
 const [templates,set]=useState<Template[]>([]),[choice,pick]=useState<string>(),[preview,show]=useState<Preview>(),[reason,note]=useState("");
 const [fields,edit]=useState("{}"),[rows,list]=useState<Supplement[]>([]);
 const send=useWrite(headers);
 const sample=templates.find(t=>t.id===choice)?.content.synthetic;
 const data={version_no:version,template_id:choice};
 async function refresh(){show(undefined);list((await apiRequest<Supplement[]>(`${path}/translations`,{headers:headers()})).data)}
 return <Card size="small" title="草稿条款绑定">
 <details><summary>本版译文补充及独立核验</summary>
 <p>填写 JSON，支持 buyer_en、buyer_address_en、seller_en、seller_address_en、contact_en、payment_en、delivery_en、payment_zh、delivery_zh。</p>
 <Input.TextArea value={fields} onChange={e=>edit(e.target.value)}/>
 <Button disabled={busy||!reason.trim()} onClick={()=>void run(async()=>{await send(`${path}/translations`,{version_no:version,fields:JSON.parse(fields),evidence:reason});await refresh()})}>提交并记录来源</Button>
 <Button onClick={()=>void run(refresh)}>读取补充</Button>
 {rows.map(x=><p key={x.id}>{JSON.stringify(x.fields)} · {x.evidence} {x.reviewer?"已核验":<Button disabled={busy} onClick={()=>void run(async()=>{await send(`${path}/translations/review`,{version_no:version,translation_id:x.id,sha256:x.sha256});await refresh()})}>独立核验</Button>}</p>)}</details>
 <Input value={reason} placeholder="补充来源或绑定原因" onChange={e=>note(e.target.value)}/>
 <Space wrap><Button onClick={()=>void run(async()=>{set((await apiRequest<Template[]>(base,{headers:headers()})).data.filter(t=>t.content.language===language));pick(undefined);show(undefined)})}>加载启用版</Button>
 <Button onClick={()=>void run(async()=>{set((await apiRequest<Template[]>(`${base}?mode=manage`,{headers:headers()})).data.filter(t=>t.content.language===language&&t.content.synthetic));pick(undefined);show(undefined)})}>加载测试样本</Button>
 <Select placeholder="选择模板" style={{width:270}} value={choice} options={templates.map(t=>({value:t.id,label:label(t)}))} onChange={x=>{pick(x);show(undefined)}}/>
 <Button disabled={busy||!choice} onClick={()=>void run(async()=>show((await apiRequest<Preview>(`${path}/${sample?"sample-preview":"template-preview"}`,{method:"POST",headers:headers(),body:JSON.stringify(data)})).data))}>预览差异</Button></Space>
 {preview&&<><Frozen value={preview}/><Button disabled={!!sample||busy||!!preview.differences.length||!reason.trim()} onClick={()=>void run(async()=>{await send(`${path}/bind-template`,{...data,reason,preview_hash:preview.preview_hash});await reload()})}>确认绑定并追加草稿版本</Button></>}
 </Card>
}