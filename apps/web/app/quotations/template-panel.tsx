"use client";
import {ClauseReport,ClauseEditor,type Changes,type Governance} from "./clause-panel";
import {Checkbox,Alert,Button,Card,Input,Select,Space,Table} from "antd";
import {useRef,useState} from "react";
import {apiRequest,createIdempotentOperation} from "../../lib/api-client";
type Context={headers:()=>HeadersInit;run:(fn:()=>Promise<void>)=>Promise<void>;busy:boolean};
type Template={id:string;edition:number;state:string;version_no:number;sha256:string;content:{code:string;language:string;synthetic:boolean};review_evidence?:string};
type TextPair={name:string;description:string};
type Row={line_no:string;sku_no:string;mpn:string;zh?:TextPair;en?:TextPair;quantity:string;unit:string;unit_price:string;tax_rate:string;amount_incl_tax:string};
export type Preview={options?:Parameters<typeof ClauseEditor>[0]["options"];governance?:Governance;edition:number;preview_hash:string;previous_edition:number;changed_sections:string[];removed_sections:string[];sections:{number:string;key:string;zh?:string;en?:string}[];lines:Row[];missing:string[];differences:string[];shared:{net:string;tax:string;total:string;bank?:string}};
type Supplement={id:string;fields:Record<string,string>;sha256:string;evidence:string;reviewer?:string};
const base="/api/v1/contract-templates";
const library="/api/v1/contract-clauses";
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
function exampleStandard(lang:string){
 return JSON.stringify({code:"ACCEPTANCE",category:"acceptance",tag:"common",language:lang,risk_level:"MEDIUM",editable_mode:"CONTROLLED_TEXT",synthetic:true,wording:{title_zh:lang==="en"?"":"合成验收",body_zh:lang==="en"?"":"仅供测试，按约定验收。",title_en:lang==="zh"?"":"Acceptance",body_en:lang==="zh"?"":"Test only. Acceptance as agreed."}},null,2)
}
export function TemplateLibrary(props:Context){return <><Library {...props} standards/><Library {...props} standards={false}/></>}
function Library({headers,run,busy,standards}:Context&{standards:boolean}){
 const base=standards?library:"/api/v1/contract-templates" as const;
 const sample=standards?exampleStandard:example;
 const [available,load]=useState<Template[]>([]);

 const [mode,set]=useState("manage"),[items,list]=useState<Template[]>([]),[reason,note]=useState(""),[body,edit]=useState(sample("bilingual"));
 const send=useWrite(headers);
 async function refresh(){list((await apiRequest<Template[]>(`${base}?mode=${mode}`,{headers:headers()})).data)}
 async function create(){
 const content=JSON.parse(body);
 const previous=items.filter(x=>x.content.code===content.code&&x.content.language===content.language&&("contract_type" in x.content?x.content.contract_type:"main")===(content.contract_type??"main"));
 await send(base,{version_no:Math.max(0,...previous.map(x=>x.edition)),content});await refresh();
 }
 return <details><summary>{standards?"标准条款库":"合同内容模板"} · 维护 / 法务 / 发布</summary>
 <Space wrap><Select value={mode} onChange={v=>{set(v);list([])}} options={["manage","legal","publish"].map((value,i)=>({value,label:["维护","法务","发布"][i]}))}/>
 <Button onClick={()=>void run(refresh)}>读取版本</Button>
 <Input placeholder="操作原因或法务复核凭据" value={reason} onChange={e=>note(e.target.value)}/></Space>
 {mode==="manage"&&<><p>选择合成样本或复制既有内容，新版需重新送审。数字只能通过字段绑定。</p>
 {["zh","en","bilingual"].map((l,i)=><Button key={l} onClick={()=>edit(sample(l))}>{["中文","英文","中英对照"][i]}样本</Button>)}
 {!standards&&<><Button onClick={()=>void run(async()=>load((await apiRequest<Template[]>(library,{headers:headers()})).data))}>选择已启用标准</Button>
 <Button onClick={()=>void run(async()=>load((await apiRequest<Template[]>(`${library}?mode=manage`,{headers:headers()})).data.filter(t=>t.content.synthetic)))}>选择测试条款</Button>
 {available.map(t=><Button key={t.id} onClick={()=>void run(async()=>{const input=JSON.parse(body);input.pack=[...(input.pack??[]),{id:t.id,sha256:t.sha256}];edit(JSON.stringify(input,null,2))})}>追加 {label(t)}</Button>)}
 <p>按顺序固定版次。category_tags 填写分类 UUID 到 hardware、subscription 或 service 的映射。可选条款设置 optional，默认选择使用 default_selected。</p></>}
 <Input.TextArea rows={10} value={body} onChange={e=>edit(e.target.value)}/>
 <Button disabled={busy} onClick={()=>void run(create)}>新建内容版次</Button></>}
 {items.map(t=>{
 const action=mode==="manage"&&!t.content.synthetic&&t.state==="draft"?"submit":mode==="legal"&&t.state==="pending"?"review":mode==="publish"&&t.state==="approved"&&!t.content.synthetic?"activate":mode==="publish"&&t.state==="active"?"disable":null;
 return <Card size="small" key={t.id} title={label(t)}>
 <pre style={{whiteSpace:"pre-wrap"}}>{JSON.stringify(t.content,null,2)}</pre>
 <p>{t.id} · {t.sha256} {t.review_evidence}</p>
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
 {v.governance&&<ClauseReport plan={v.governance}/> }
 {v.missing.length>0&&<Alert type="warning" message={"缺项 "+v.missing.join("、")}/>}
 {v.differences.length>0&&<Alert type="error" message={"来源不一致 "+v.differences.join("、")}/>}</Card>
}
export function Binding({headers,run,busy,id,version,language,reload}:Context&{id:string;version:number;language:string;reload:()=>Promise<void>}){
 const path=`/api/v1/sales-contracts/${id}` as const;
 const [templates,set]=useState<Template[]>([]),[choice,pick]=useState<string>(),[preview,show]=useState<Preview>(),[reason,note]=useState("");
 const [fields,edit]=useState("{}"),[rows,list]=useState<Supplement[]>([]);
 const send=useWrite(headers);
 const [current,currentState]=useState<string[]>([]);
 const sample=templates.find(t=>t.id===choice)?.content.synthetic;
 const [edits,setEdits]=useState<Changes>({});
 const [confirmed,confirm]=useState<string[]>([]);
 const [options,setOptions]=useState<Parameters<typeof ClauseEditor>[0]["options"]>([]);
 const data={version_no:version,template_id:choice,edits};
 const prior=preview?.governance?.prior_changes??[];
 const reviewed=prior.every(x=>confirmed.includes(x.code));
 function reset(){setEdits({});confirm([]);setOptions([]);show(undefined)}

 async function refresh(){show(undefined);list((await apiRequest<Supplement[]>(`${path}/translations`,{headers:headers()})).data)}
 return <Card size="small" title="草稿条款绑定">
 <Approval key={id+":"+version} {...{headers,run,busy,id,version}}/>
 <Button onClick={()=>void run(async()=>currentState((await apiRequest<{blockers:string[]}>(`${path}/clause-requirements`,{headers:headers()})).data.blockers))}>复核当前版本审批依据</Button>
 {current.length>0&&<Alert type="warning" message={current.join("、")}/>}
 <details><summary>本版译文补充及独立核验</summary>
 <p>填写 JSON，支持 buyer_en、buyer_address_en、seller_en、seller_address_en、contact_en、payment_en、delivery_en、payment_zh、delivery_zh。</p>
 <Input.TextArea value={fields} onChange={e=>edit(e.target.value)}/>
 <Button disabled={busy||!reason.trim()} onClick={()=>void run(async()=>{await send(`${path}/translations`,{version_no:version,fields:JSON.parse(fields),evidence:reason});await refresh()})}>提交并记录来源</Button>
 <Button onClick={()=>void run(refresh)}>读取补充</Button>
 {rows.map(x=><p key={x.id}>{JSON.stringify(x.fields)} · {x.evidence} {x.reviewer?"已核验":<Button disabled={busy} onClick={()=>void run(async()=>{await send(`${path}/translations/review`,{version_no:version,translation_id:x.id,sha256:x.sha256});await refresh()})}>独立核验</Button>}</p>)}</details>
 <Input value={reason} placeholder="补充来源或绑定原因" onChange={e=>note(e.target.value)}/>
 <Space wrap><Button onClick={()=>void run(async()=>{set((await apiRequest<Template[]>(base,{headers:headers()})).data.filter(t=>t.content.language===language));pick(undefined);reset()})}>加载启用版</Button>
 <Button onClick={()=>void run(async()=>{set((await apiRequest<Template[]>(`${base}?mode=manage`,{headers:headers()})).data.filter(t=>t.content.language===language&&t.content.synthetic));pick(undefined);reset()})}>加载测试样本</Button>
 <Select placeholder="选择模板" style={{width:270}} value={choice} options={templates.map(t=>({value:t.id,label:label(t)}))} onChange={x=>{pick(x);reset()}}/>
 <Button disabled={busy||!choice} onClick={()=>void run(async()=>{const result=(await apiRequest<Preview>(`${path}/${sample?"sample-preview":"template-preview"}`,{method:"POST",headers:headers(),body:JSON.stringify(data)})).data;setOptions(result.options??[]);confirm([]);show(result)})}>预览差异</Button></Space>
 <ClauseEditor options={options} changes={edits} update={x=>{setEdits(x);show(undefined)}}/>
 {options.length>0&&!preview&&<p>修改后请重新预览。</p>}
 {preview&&<><Frozen value={preview}/>{prior.map(x=><Checkbox key={x.code} checked={confirmed.includes(x.code)} onChange={e=>confirm(e.target.checked?[...confirmed,x.code]:confirmed.filter(k=>k!==x.code))}>确认 {x.code} 以本次预览为准</Checkbox>)}<Button disabled={!reviewed||!!sample||busy||!!preview.differences.length||!reason.trim()} onClick={()=>void run(async()=>{await send(`${path}/bind-template`,{...data,reason,confirmed_codes:confirmed,preview_hash:preview.preview_hash});await reload()})}>确认绑定并追加草稿版本</Button></>}
 </Card>
}
type FlowReport={
 version_no:number;sequence:number;basis?:string;status:string;risk?:string;routes?:string[];
 blockers:string[];required?:Record<string,string[]>;risks?:{code:string;effective_risk:string;diff:string[];reason?:string}[];
 history:{route:string;actor:string;at:string;comment:string;status:string;evidence:{completed:string[];action:string}}[];
};
const roles:Record<string,string>={BUSINESS:"商务",BUSINESS_OWNER:"业务负责人",FINANCE:"财务",LEGAL:"法律审查",TRANSLATION_REVIEW:"翻译复核",MANAGEMENT:"总经理",SUBMIT:"申请",AUTO:"规则自动放行"};
function Approval({headers,run,busy,id,version}:Context&{id:string;version:number}){
 const [report,set]=useState<FlowReport>();
 const [comment,note]=useState("");
 const [ack,confirm]=useState(false);
 const [escalate,escalation]=useState(false);
 const [exception,override]=useState(false);
 const send=useWrite(headers);
 const path=`/api/v1/sales-contracts/${id}/approvals` as const;
 async function refresh(){
   set(undefined);escalation(false);note("");confirm(false);override(false);
   set((await apiRequest<FlowReport>(`${path}?version_no=${version}`,{headers:headers()})).data);
 }
 const pending=report?.status==="pending";
 const done=report?.history.at(-1)?.evidence.completed??[];
 const routes=new Set(report?.routes??[]);
 if(report?.risk==="MEDIUM")routes.add("MANAGEMENT");
 function button(action:string,route:string,label:string){
   const gm=route==="MANAGEMENT"&&action==="approve";
   return <Button disabled={busy||!comment.trim()||!!(gm&&!ack&&(exception||report?.risk==="HIGH"))}
    onClick={()=>void run(async()=>{
     if(!report?.basis)return;
     await send(path,{action,route,escalate:action==="submit"&&escalate,version_no:version,sequence:report.sequence,basis:report.basis,comment,exception:gm&&exception,acknowledge:gm&&ack});
     await refresh();
    })}>{label}</Button>;
 }
 return <Card title="合同审批" extra={<Button disabled={busy} onClick={()=>void run(refresh)}>核对版本及风险</Button>}>
 {report&&<>
 <p>版本 {report.version_no} · {report.status} · 风险 {report.risk??"未核实"}</p>
 {report.blockers.length>0&&<Alert type="warning" message={report.blockers.join("、")}/>}
 {report.risks?.map(r=><p key={r.code}>{r.code} · {r.effective_risk} · {r.diff.join("、")} {r.reason}</p>)}
 {Object.entries(report.required??{}).map(([role,items])=><p key={role}>{roles[role]} · {items.join("、")}</p>)}
 {report.history.map((h,i)=><p key={i}>{h.at} · {roles[h.route]} · {h.evidence.action} · {h.actor} · {h.comment}</p>)}
 {report.basis&&!["approved","rejected"].includes(report.status)&&<>
 <Input.TextArea value={comment} placeholder="填写申请、审批、例外或撤回原因" maxLength={1000} onChange={e=>note(e.target.value)}/>
 {!pending&&report.risk==="MEDIUM"&&<Checkbox checked={escalate} onChange={e=>escalation(e.target.checked)}>完成必需复核后提交总经理终审</Checkbox>}
 {pending&&button("withdraw","SUBMIT","撤回申请")}
 {!report.blockers.length&&(pending?<Space direction="vertical">
 {routes.has("MANAGEMENT")&&<><Checkbox checked={ack} onChange={e=>confirm(e.target.checked)}>已知悉全部风险</Checkbox><Checkbox checked={exception} onChange={e=>override(e.target.checked)}>总经理例外（含代提交终审）</Checkbox></>}
 {[...routes].filter(r=>!done.includes(r)).map(r=><Space key={r}>{roles[r]}{button("approve",r,"通过")}{button("reject",r,"驳回")}</Space>)}
 </Space>:button("submit","SUBMIT","提交审批"))}
 </>}
 </>}
 </Card>
}
