"use client";
import {ContractPanel} from "./contract-panel";
import { Alert, Button, Card, Form, Input, Select, Space, Table, Typography } from "antd";
import { useRef, useState } from "react";
import type { components } from "@yihe/contracts";
import { createAuthSession } from "../../lib/auth-session";
import { apiRequest, ApiRequestError, createIdempotentOperation } from "../../lib/api-client";

type Quote = components["schemas"]["QuoteInput"];
type Result = Quote & {version_id:string;header:{payment_days?:number;payment_origin?:string;project?:string;language:string;payment_terms:string;delivery_terms:string};id:string;quote_no:string;version_no:number;quote_date:string;amount_excl_tax:string;tax_amount:string;amount_incl_tax:string};
type Option = {label:string;value:string};
type Login = {username:string; password:string; otp:string};
const base = "/api/v1/quotations";
const initial = {tax_inclusive:true,language:"zh",lines:[{quantity:"1"}]};
export default function Quotations(){
 const [auth] = useState(createAuthSession);
 const [challenge,setChallenge]=useState<components["schemas"]["Challenge"]>();
 const [setup,setSetup]=useState("");
 const [ready,setReady]=useState(false);
 const [error,setError]=useState("");
 const [busy,setBusy]=useState(false);
 const [form]=Form.useForm();
 const [customers,setCustomers]=useState<Option[]>([]);
 const [contacts,setContacts]=useState<Option[]>([]);
 const [items,setItems]=useState<Option[]>([]);
 const [offset,setOffset]=useState(0);
 const [saved,setSaved]=useState<Result>();
 const [order,setOrder]=useState("");
 const [source,setSource]=useState("");
 const [lookup,setLookup]=useState("");
 const [version,setVersion]=useState("");
 const retry=useRef<{signature:string;send:()=>Promise<{data:{resource_id:string}}>}|null>(null);
 const headers=()=>({...auth.authorization(),"Content-Type":"application/json"});
 async function run(fn:()=>Promise<void>){
   setBusy(true);setError("");
   try{await fn();}catch(e){
     setError(e instanceof ApiRequestError ? [e.code,e.message].join(" ") : "请核对报价资料");
   }finally{setBusy(false);}
 }
 async function search(name:string){
   const result=await apiRequest<{items:{id:string;customer_no:string;partner:{name:string}}[]}>(`/api/v1/customers?name=${encodeURIComponent(name)}`,{headers:headers()});
   setCustomers(result.data.items.map(c=>({value:c.id,label:c.customer_no+" "+c.partner.name})));
 }
 async function customer(id:string){
   setContacts([]); form.setFieldValue("contact_id",undefined);
   const result=await apiRequest<{id:string;name:string;is_active:boolean}[]>(`/api/v1/customers/${id}/contacts`,{headers:headers()});
   if(form.getFieldValue("customer_id")===id)setContacts(result.data.filter(c=>c.is_active).map(c=>({value:c.id,label:c.name})));
 }
 async function loadItems(start:number){
   const result=await apiRequest<{id:string;sku_no:string;approved_name_cn:string;is_active:boolean;allow_sale:boolean}[]>(`/api/v1/products/skus?limit=100&offset=${start}`,{headers:headers()});
   const next=result.data.filter(x=>x.is_active&&x.allow_sale).map(x=>({value:x.id,label:x.sku_no+" "+x.approved_name_cn}));
   setItems(prev=>start?[...prev,...next]:next);setOffset(result.data.length===100?start+100:-1);
 }
 async function login(v:Login){
   if(challenge){
     const payload={challenge:challenge.challenge,code:v.otp};
     if(setup)await auth.enableMfa(payload);else await auth.verifyMfa(payload);
   }else{
     const result=await auth.login({username:v.username,password:v.password});
     if(result.status!=="authenticated"){
       if(result.status==="mfa_setup_required")setSetup((await auth.setupMfa({challenge:result.challenge,password:v.password})).otpauth_uri);
       setChallenge(result);return;
     }
   }
   setSetup("");setChallenge(undefined);setReady(true);await Promise.all([search(""),loadItems(0)]);
 }
 async function convert(q:Result){
   const path=`/api/v1/quotations/${q.id}/convert-to-order` as const;
   const input:components["schemas"]["ConvertQuotation"]={version_no:q.version_no,version_id:q.version_id};
   const body=JSON.stringify(input);
   const signature=path+body;
   if(retry.current?.signature!==signature)retry.current={signature,...createIdempotentOperation<{resource_id:string}>(path,{method:"POST",headers:headers(),body})};
   const response=await retry.current.send();
   retry.current=null;
   setOrder(response.data.resource_id);
   setSource("");
 }
 async function traceOrder(){
   const res=await apiRequest<{order_no:string;quotation_id:string;version_no:number}>(`/api/v1/quotations/orders/${encodeURIComponent(order)}/source`,{headers:headers()});
   await open(res.data.quotation_id,String(res.data.version_no));
   setSource(res.data.order_no);
 }
 async function open(id:string,v=""){
   const res=await apiRequest<Result>(`/api/v1/quotations/${encodeURIComponent(id)}${v?"?version_no="+encodeURIComponent(v):""}`,{headers:headers()});
   const q=res.data;setSaved(q);setLookup(id);setVersion(String(q.version_no));
   form.resetFields();form.setFieldsValue({customer_id:q.customer_id,language:q.header.language,project:q.header.project,payment_days:q.header.payment_days,payment_origin:q.header.payment_origin,payment_terms:q.header.payment_terms,delivery_terms:q.header.delivery_terms,tax_inclusive:q.tax_inclusive,valid_until:q.valid_until,lines:q.lines.map(({sku_id,quantity,unit_price})=>({sku_id,quantity,unit_price}))});
   await customer(q.customer_id);form.setFieldValue("contact_id",q.contact_id);
 }
 async function save(v:Quote){
   const path=saved? `/api/v1/quotations/${saved.id}/versions` as const:base;
   const body=JSON.stringify({...v,valid_until:v.valid_until||null,company_bank_account_id:v.company_bank_account_id||null,version_no:saved?.version_no});
   const signature=path+body;
   if(retry.current?.signature!==signature)retry.current={signature,...createIdempotentOperation<{resource_id:string}>(path,{method:"POST",headers:headers(),body})};
   const response=await retry.current.send();
   await open(response.data.resource_id);retry.current=null;
 }
 return <main style={{maxWidth:1180,margin:"32px auto",padding:16}}>
 <Typography.Title level={2}>销售报价 · CNY</Typography.Title>
 {error&&<Alert type="error" message={error}/>}
 {!ready?<Form onFinish={(v:Login)=>void run(()=>login(v))}>
 {setup&&<Typography.Paragraph copyable>{setup}</Typography.Paragraph>}
 {challenge?<Form.Item name="otp" label="动态验证码"><Input/></Form.Item>:<>
 <Form.Item name="username" label="账号"><Input/></Form.Item><Form.Item name="password" label="密码"><Input.Password/></Form.Item></>}
 <Button htmlType="submit" loading={busy}>登录</Button></Form>:<>
 <MarginPanel headers={headers} run={run} busy={busy} quote={saved} key={String(saved?.id)+":"+String(saved?.version_no)}/>
 <Space wrap><Input value={lookup} onChange={e=>setLookup(e.target.value)} placeholder="报价 ID"/>
 <Input value={version} onChange={e=>setVersion(e.target.value)} placeholder="版本（空为最新）"/>
 <Button disabled={busy||!lookup} onClick={()=>void run(()=>open(lookup,version))}>读取版本</Button>
 <Button disabled={busy} onClick={()=>{form.resetFields();setSaved(undefined);setContacts([]);setLookup("");setVersion("");}}>新报价</Button></Space>
 <Card size="small" title="报价转订单 · 整单一次">
 <Typography.Paragraph>仅限有效且客户已接受的最新版本。正式接受及审批来源尚未接入，缺少证明时系统阻止转换。</Typography.Paragraph>
 <Space wrap>
 {saved&&<Button disabled={busy} onClick={()=>void run(()=>convert(saved))}>转换 {saved.quote_no} · v{saved.version_no}</Button>}
 <Input placeholder="订单 ID" value={order} onChange={e=>{setOrder(e.target.value);setSource("")}}/>
 <Button disabled={busy||!order} onClick={()=>void run(traceOrder)}>查询来源报价版本</Button>{source&&<span>订单号 {source}</span>}
 </Space></Card>
 {order&&<OrderPanel id={order} key={order} headers={headers} run={run} busy={busy}/>}
 <ApprovalPanel key={saved?.version_id??"new"} saved={saved} headers={headers} run={run} values={()=>form.validateFields()} bind={id=>form.setFieldValue("low_request_id",id)} busy={busy}/>
 {saved&&<ContractPanel key={"contract"+saved.version_id} quote={saved} headers={headers} run={run} busy={busy} contacts={contacts}/>}
 {saved&&<PrintPanel key={saved.version_id} saved={saved} headers={headers} run={run}/>}
 {saved&&<Card title={saved.quote_no+" · v"+saved.version_no+" · "+saved.quote_date}>
 <Table rowKey="key" pagination={false} dataSource={saved.lines.map((x,i)=>({...x,key:i}))} columns={["sku_no","description","quantity","unit_price","tax_rate","amount_excl_tax","tax_amount","amount_incl_tax","adjustment"].map((k,i)=>({dataIndex:k,title:["SKU","描述","数量","单价","税率","未税","税额","含税","尾差"][i]}))}/>
 未税 {saved.amount_excl_tax}　税额 {saved.tax_amount}　含税合计 ¥{saved.amount_incl_tax}</Card>}
 <Card title={saved?"创建修订版本":"新建草稿"}>
 <Form form={form} layout="vertical" initialValues={initial} onFinish={(v:Quote)=>void run(()=>save(v))} disabled={busy}>
 <Space wrap>
 <Form.Item label="客户" name="customer_id" rules={[{required:true}]}><Select disabled={!!saved} style={{width:260}} showSearch filterOption={false} onSearch={v=>void search(v).catch(()=>setError("查询客户失败"))} onChange={id=>void run(()=>customer(id))} options={customers}/></Form.Item>
 <Form.Item label="联系人" name="contact_id"><Select allowClear style={{width:160}} options={contacts}/></Form.Item>
 <Form.Item label="有效至" name="valid_until"><Input type="date"/></Form.Item>
 <Form.Item label="成交单价口径" name="tax_inclusive"><Select options={[{value:true,label:"含税"},{value:false,label:"未税"}]}/></Form.Item>
 <Form.Item label="项目" name="project"><Input maxLength={150}/></Form.Item>
 <Form.Item label="描述语言" name="language"><Select options={[{value:"zh",label:"中文"},{value:"en",label:"英文"}]}/></Form.Item>
 </Space>
 <Form.Item name="company_bank_account_id" label="收款账户 ID（授权时选填，修订需重新确认）"><Input/></Form.Item>
 <Space wrap>
 <Form.Item name="payment_days" label="约定账期（天，留空沿用客户授权）" getValueFromEvent={e=>e.target.value===""?undefined:Number(e.target.value)}><Input type="number" min={0} step={1}/></Form.Item>
 <Form.Item name="payment_origin" label="账期起算" initialValue="standard"><Select style={{width:180}} options={[{value:"standard",label:"标准起算"},{value:"custom",label:"特殊起算（需双签）"}]}/></Form.Item>
 <Form.Item name="low_request_id" label="绑定的低价申请" normalize={v=>v||undefined}><Input readOnly allowClear/></Form.Item></Space>
 <Form.Item name="payment_terms" label="付款条件"><Input/></Form.Item>
 <Form.Item name="delivery_terms" label="交付条件"><Input/></Form.Item>
 <Form.List name="lines">{(fields,{add,remove})=><>
 {fields.map(f=><div key={f.key}><Space wrap>
 <Form.Item name={[f.name,"sku_id"]} label="标准 SKU" rules={[{required:true}]}><Select showSearch optionFilterProp="label" style={{width:300}} options={items}/></Form.Item>
 <Form.Item name={[f.name,"quantity"]} label="数量" rules={[{required:true}]}><Input inputMode="decimal"/></Form.Item>
 <Form.Item name={[f.name,"unit_price"]} label="折后单价" rules={[{required:true}]}><Input inputMode="decimal"/></Form.Item>
 <Button disabled={fields.length===1} onClick={()=>remove(f.name)}>移除</Button></Space></div>)}
 <Button onClick={()=>add({quantity:"1"})}>添加明细</Button>
 {offset>=0&&<Button onClick={()=>void run(()=>loadItems(offset))}>加载更多商品</Button>}</>}</Form.List>
 <p>保存后由服务器计算税额并冻结版本。修改后请以新版本回执为准。</p>
 <Button type="primary" htmlType="submit" loading={busy}>{saved?"保存新版本":"保存报价"}</Button>
 </Form></Card></>}</main>
}

type MarginProps={headers:()=>Record<string,string>;run:(fn:()=>Promise<void>)=>Promise<void>;busy:boolean;quote?:Result}
type Rule={id:string;proposal_id?:string;effective_from:string;minimum_rate:string;escalation_amount:string;status:string;reason:string}
type Entry={at:string;actor:string;status:string;reason?:string;submission?:string;estimate_reason?:string;levels?:string[];total?:{margin:string;rate:string|null};lines?:{line_no:number;net:string;cost:string;margin:string;risk:string}[];costs:{line_no:number;estimated_cost:string;basis:string}[]}
type ReviewState={version_no:number;status:string;margin_valid:boolean;history?:Entry[]}
function MarginPanel({headers,run,busy,quote}:MarginProps){
 const [rules,setRules]=useState<Rule[]>([]);
 const [state,setState]=useState<ReviewState>();
 const [reason,setReason]=useState("");
 const [claimed,setClaimed]=useState<boolean>();
 const [costs,setCosts]=useState<Record<number,{estimated_cost?:string;basis?:string}>>({});
 const url="/api/v1/quotations/margin/rules";
 const path=base+"/"+quote?.id+"/margin";
 const loadRules=async()=>setRules((await apiRequest<Rule[]>(url,{headers:headers()})).data);
 const load=async(detail:boolean)=>{if(quote)setState((await apiRequest<ReviewState>(`/api/v1/quotations/${quote.id}/margin?version=${quote.version_no}&detail=${detail}`,{headers:headers()})).data)};
 async function post(target:string,value:unknown){
   await createIdempotentOperation(target as `/api/${string}`,{method:"POST",headers:headers(),body:JSON.stringify(value)}).send();
 }
 function decide(id:string,decision:string){
   void run(async()=>{await post(url+"/"+id,{decision,reason,version_no:1});setReason("");await loadRules()})
 }
 function act(action:string){
   if(!state||!quote)return;
   void run(async()=>{
     await post(path,{action,reason,quotation_version:quote.version_no,version_no:state.version_no,
       ...(action==="estimate"?{rebate_claimed:claimed,costs:quote.lines.map((_,i)=>({line_no:i+1,...costs[i]}))}:{})});
     setReason("");await load(Boolean(state.history));
   })
 }
 const disabled=busy||!reason.trim();
 const latest=state?.history?.[0];
 return <Card size="small" title="内部毛利评审 · CNY">
 <details><summary>公司规则 · 业务提出，财务独立核准</summary>
 <Form layout="inline" onFinish={v=>void run(async()=>{await post(url,{...v,version_no:1});await loadRules()})}>
 <Form.Item name="effective_from" label="生效日"><Input type="date" required/></Form.Item>
 <Form.Item name="minimum_rate" label="最低毛利率（小数）"><Input required/></Form.Item>
 <Form.Item name="escalation_amount" label="升级金额（未税）"><Input required/></Form.Item>
 <Form.Item name="reason" label="依据"><Input required/></Form.Item>
 <Button disabled={busy} htmlType="submit">提出规则</Button></Form>
 <Button disabled={busy} onClick={()=>void run(loadRules)}>查询规则</Button>
 {rules.map(x=><p key={x.id}>{x.effective_from} · 最低 {x.minimum_rate} · 升级 ¥{x.escalation_amount} · {x.reason} · {x.status}
 {x.status==="PROPOSED"&&!rules.some(y=>y.proposal_id===x.id)&&<><Button disabled={disabled} onClick={()=>decide(x.id,"APPROVED")}>核准</Button><Button disabled={disabled} onClick={()=>decide(x.id,"REJECTED")}>驳回</Button></>}</p>)}
 </details>
 <Input value={reason} placeholder="本次操作原因（含特殊审批商业理由及风险承担）" onChange={e=>setReason(e.target.value)}/>
 {quote&&<>
 <Space wrap><Button disabled={busy} onClick={()=>void run(()=>load(false))}>评审状态</Button>
 <Button disabled={busy} onClick={()=>void run(()=>load(true))}>授权查看成本与历史</Button>
 {state&&<span>{state.status} · {state.margin_valid?"毛利校验有效":"尚未放行"}</span>}
 {state&&<Button disabled={disabled||!state.version_no} onClick={()=>act("submit")}>提交评审</Button>}</Space>
 {state?.history&&<>
 {quote.lines.map((_,i)=><Space key={i}>第 {i+1} 行
 <Input placeholder="预计未税单位成本" onChange={e=>setCosts({...costs,[i]:{...costs[i],estimated_cost:e.target.value}})}/>
 <Input placeholder="来源及依据" onChange={e=>setCosts({...costs,[i]:{...costs[i],basis:e.target.value}})}/></Space>)}
 <Space wrap><Select placeholder="返利声明" onChange={v=>setClaimed(v==="yes")} options={[{label:"无返利依据",value:"no"},{label:"有待核验返利，挂起",value:"yes"}]}/>
 <Button disabled={disabled||claimed===undefined} onClick={()=>act("estimate")}>保存成本依据并重置评审</Button>
 {state.status==="PENDING"&&<><Button disabled={disabled} onClick={()=>act("approve")}>批准本级</Button><Button disabled={disabled} onClick={()=>act("reject")}>驳回</Button></>}</Space>
 {latest?.total&&<p>预计商品毛利 ¥{latest.total.margin} · 毛利率 {latest.total.rate??"无收入"} · 审批路径 {latest.levels?.join(" → ")} · 预计返利和经营毛利未核定</p>}
 {state.history.map(x=><details key={x.at}><summary>{x.at} · {x.actor} · {x.status} · {x.reason||x.submission||x.estimate_reason}</summary>
 {x.costs.map(c=><p key={c.line_no}>第 {c.line_no} 行 · 单位成本 {c.estimated_cost} · {c.basis}</p>)}
 {x.lines?.map(l=><p key={l.line_no}>第 {l.line_no} 行 · 收入 {l.net} · 成本 {l.cost} · 毛利 {l.margin} · {l.risk}</p>)}</details>)}
 </>}
 </>}</Card>
}

type OrderState = {
  order_no:string;status:string;version_no:number;approval:string;amount_incl_tax:string;
  dimensions:Record<string,string>;source:string|null;observed_at:string|null;
  history:{version_no:number;previous:string;current:string;at:string;actor:string;action:string}[]
}
const labels: Record<string,string> = { reserve:"锁库",release:"释放",
  draft:"草稿",pending_approval:"待审核",approved:"已审核",executing:"执行中",partial:"部分完成",
  completed:"已完成",closed:"已关闭",void:"作废",submit:"提交",withdraw:"撤回",approve:"审核",
  reject:"驳回",sync:"核验履约",close:"关闭",unapprove:"反审核",logistics:"物流",receivable:"应收",
  payment:"收款",invoice:"发票",UNKNOWN:"待核验",not_submitted:"未提交",pending:"待审",withdrawn:"已撤回",
  revoked:"已反审核",rejected:"已驳回",not_required:"无需审批"
}
const actions:Record<string,string[]> = {
  draft:["submit","void"],pending_approval:["withdraw","approve","reject"],
  approved:["sync","unapprove"],executing:["sync"],partial:["sync"],completed:["close"]
}
function OrderPanel({id,headers,run,busy}:MarginProps & {id:string}){
 const [state,setState]=useState<OrderState>();
 const [reason,setReason]=useState("");
 const path = `/api/v1/sales-orders/${encodeURIComponent(id)}` as const;
 const load=async()=>setState((await apiRequest<OrderState>(path,{headers:headers()})).data);
 const retryOrder=useRef<{signature:string;send:()=>Promise<unknown>}|null>(null);
 function apply(action:string){
   if(!state)return;
   const body=JSON.stringify({version_no:state.version_no,reason:reason.trim()});
   const signature=action+body;
   void run(async()=>{
     if(retryOrder.current?.signature!==signature)
       retryOrder.current={signature,...createIdempotentOperation(`${path}/${action}`,{method:"POST",headers:headers(),body})};
     try {await retryOrder.current.send()} catch(e) {
       if(e instanceof ApiRequestError && e.status===409) retryOrder.current=null;
       throw e
     }
     setReason("");setState(undefined);await load();
   })
 }
 const show=(key:string)=>labels[key]??key;
 return <Card title="销售订单状态" extra={<Button disabled={busy} onClick={()=>void run(load)}>读取订单</Button>}>
 {state&&<Space direction="vertical" style={{width:"100%"}}>
 <strong>{state.order_no} · v{state.version_no} · {show(state.status)} · 审批 {show(state.approval)} · ¥{state.amount_incl_tax}</strong>
 <Space wrap>{Object.entries(state.dimensions).map(([k,v])=><span key={k}>{show(k)} {show(v)}</span>)}</Space>
 {state.source&&<span>核验凭据 {state.source} · {state.observed_at}</span>}
 <Alert type="info" message="审核须重新核验信控。履约和关闭须有对应凭据，待核验时相关操作将被阻止。"/>
 {actions[state.status]&&<Space wrap><Input maxLength={500} placeholder="操作原因（必填）" value={reason} onChange={e=>setReason(e.target.value)}/>
 {actions[state.status].map(a=><Button key={a} danger={["void","unapprove","close"].includes(a)} disabled={busy||!reason.trim()} onClick={()=>apply(a)}>{show(a)}</Button>)}</Space>}
 <ReservationPanel path={path} key={"lock"+state.version_no} reload={load} headers={headers} busy={busy} run={run}/>
 <CreditReview key={state.version_no} path={path} version={state.version_no} run={run} busy={busy} headers={headers}/>
 <Table rowKey="version_no" size="small" dataSource={state.history} columns={[
 {title:"版本",dataIndex:"version_no"},{title:"操作",dataIndex:"action",render:show},
 {title:"原状态",dataIndex:"previous",render:show},{title:"新状态",dataIndex:"current",render:show},
 {title:"操作人",dataIndex:"actor"},{title:"时间",dataIndex:"at"}]}/>
 </Space>}
 </Card>
}

type CreditRecord={
 kind:"request"|"decision"|"hold"|"release"; request_id:string; version_no:number;
 actor:string;at:string;reason:string;limit?:string;ar?:string;used?:string;net?:string;
 total?:string;excess?:string;overdue?:string;approved?:boolean;until?:string
}
function CreditReview({path,version,busy,headers,run}:MarginProps & {path:string;version:number}){
 const [items,setItems]=useState<CreditRecord[]>([]);
 const [reason,setReason]=useState("");
 const [until,setUntil]=useState("");
 const load=async()=>{
   setItems([]);
   setItems((await apiRequest<CreditRecord[]>(`${path}/credit/history` as `/api/${string}`,{headers:headers()})).data)
 };
 const current=items.find(x=>x.version_no===version&&x.kind==="request");
 const pending=current&&!items.some(x=>x.kind==="decision"&&x.request_id===current.request_id);
 function decide(decision:"approve"|"reject"){
   if(!current)return;
   void run(async()=>{
     const body=JSON.stringify({request_id:current.request_id,decision,reason:reason.trim(),
       version_no:version,valid_until:decision==="approve"?new Date(until+":00+08:00").toISOString():null});
     await createIdempotentOperation(`${path}/credit/decision` as `/api/${string}`,{method:"POST",headers:headers(),body}).send();
     setReason("");setUntil("");await load()
   })
 }
 return <Card size="small" title="客户信控 · 含税人民币" extra={<Button disabled={busy} onClick={()=>void run(load)}>查询信控记录</Button>}>
 <p>超限时请查询专项申请。财务批准后仍须重新审核订单。没有记录不代表可用额度充足。</p>
 {pending&&current&&<Space direction="vertical">
 <strong>待审申请 {current.request_id} · 超限 ¥{current.excess}</strong>
 <span>额度 {current.limit}　未结应收 {current.ar}（含逾期 {current.overdue}）　其他占用 {current.used}　本单 {current.net}　预计占用 {current.total}</span>
 <Space wrap><Input placeholder="审批原因" value={reason} maxLength={500} onChange={e=>setReason(e.target.value)}/>
 <label>批准有效至（北京时间）<input type="datetime-local" value={until} onChange={e=>setUntil(e.target.value)}/></label>
 <Button disabled={busy||!reason.trim()||!until} onClick={()=>decide("approve")}>批准本次超限</Button>
 <Button danger disabled={busy||!reason.trim()} onClick={()=>decide("reject")}>驳回申请</Button></Space></Space>}
 {items.length>0&&<Table size="small" rowKey={x=>x.kind+x.request_id} dataSource={items} columns={[
 {title:"版本",dataIndex:"version_no"},{title:"事项",render:(_,x)=>x.kind==="decision"?(x.approved?"批准":"驳回"):({request:"申请",hold:"占用",release:"释放"})[x.kind]},
 {title:"预计占用",dataIndex:"total"},{title:"超限",dataIndex:"excess"},{title:"原因",dataIndex:"reason"},
 {title:"操作人",dataIndex:"actor"},{title:"时间",dataIndex:"at"},{title:"有效至",dataIndex:"until"}]}/>}
 </Card>
}

type LockItem={line_id:string;warehouse_id:string;quantity:string;serial_id?:string}
type Locks={version_no:number;logistics:string;lines:{line_id:string;line_no:number;sku_id:string;quantity:string;reserved:string}[];active:(LockItem&{id:string;expired:boolean;expires_at?:string})[]}
function ReservationPanel({path,headers,busy,run,reload}:MarginProps & {path:string;reload:()=>Promise<void>}){
 const [info,setInfo]=useState<Locks>();
 const [conflict,setConflict]=useState("");
 const [batch,setBatch]=useState<LockItem[]>([]);
 const [item,setItem]=useState<LockItem>({line_id:"",warehouse_id:"",quantity:"1"});
 const [expires,setExpires]=useState("");
 const [note,setNote]=useState("");
 const [amounts,setAmounts]=useState<Record<string,string>>({});
 const retry=useRef<{signature:string;send:()=>Promise<unknown>}|null>(null);
 function submit(row?:Locks["active"][number]){
  if(!info)return;
  const url=`${path}/${row?"release":"reserve"}` as `/api/${string}`;
  const value=row?{reservation_id:row.id,quantity:amounts[row.id]??row.quantity}:
    {items:batch,expires_at:expires?new Date(expires+":00+08:00").toISOString():null};
  const body=JSON.stringify({...value,version_no:info.version_no,reason:note.trim()});
  const signature=url+body;
  void run(async()=>{
    if(retry.current?.signature!==signature)
      retry.current={signature,...createIdempotentOperation(url,{method:"POST",headers:headers(),body})};
    try {await retry.current.send()} catch(e){
      if(e instanceof ApiRequestError && e.status===409){
        retry.current=null;
        setConflict(e.fieldErrors.map(x=>x.message).join(" · ")||"请重新读取订单预留")
      }
      throw e
    }
    setConflict("");
    setInfo(undefined);setBatch([]);setNote("");await reload()
  })
 }
 return <Card title="库存锁定" size="small" extra={<Button disabled={busy} onClick={()=>void run(async()=>{
   setInfo(undefined);setBatch([]);setInfo((await apiRequest<Locks>(`${path}/reservations` as `/api/${string}`,{headers:headers()})).data)
 })}>读取订单预留</Button>}>
 <p>订单预留不代表实际库存。库存或履约数据待核验时不能锁库。每台序列号商品单独添加一行。</p>
 {conflict&&<Alert type="error" message={conflict}/>}
 {info&&<Space direction="vertical" style={{width:"100%"}}>
 <strong>预留进度 · {info.logistics} · v{info.version_no}</strong>
 <Input placeholder="锁定或释放原因（必填）" maxLength={500} value={note} onChange={e=>setNote(e.target.value)}/>
 <Space wrap>
 <Select style={{width:330}} placeholder="选择订单行" value={item.line_id||undefined} onChange={v=>setItem({...item,line_id:v})}
 options={info.lines.map(l=>({value:l.line_id,label:`行 ${l.line_no} · 已锁 ${l.reserved} / ${l.quantity} · ${l.sku_id}`}))}/>
 <Input placeholder="仓库 ID" value={item.warehouse_id} onChange={e=>setItem({...item,warehouse_id:e.target.value.trim()})}/>
 <Input placeholder="SN 实例 ID（逐台）" value={item.serial_id??""} onChange={e=>setItem({...item,serial_id:e.target.value.trim()||undefined})}/>
 <Input placeholder="数量" value={item.quantity} onChange={e=>setItem({...item,quantity:e.target.value})}/>
 <Button disabled={busy||!item.line_id||!item.warehouse_id||!item.quantity} onClick={()=>{setBatch([...batch,item]);setItem({...item,serial_id:undefined})}}>加入本批</Button>
 </Space>
 {batch.map((x,i)=><div key={i}>行 {info.lines.find(l=>l.line_id===x.line_id)?.line_no} · {x.warehouse_id} · {x.serial_id??"数量"} × {x.quantity}
 <Button size="small" onClick={()=>setBatch(batch.filter((_,j)=>j!==i))}>移除</Button></div>)}
 <Space wrap><label>到期时间（北京时间，可空）<input type="datetime-local" value={expires} onChange={e=>setExpires(e.target.value)}/></label>
 <Button type="primary" disabled={busy||!batch.length||!note.trim()} onClick={()=>submit()}>整批锁定</Button></Space>
 <Table size="small" rowKey="id" dataSource={info.active} columns={[
 {title:"行",render:(_,x)=>info.lines.find(l=>l.line_id===x.line_id)?.line_no},
 {title:"仓库",dataIndex:"warehouse_id"},{title:"SN",dataIndex:"serial_id"},{title:"锁定量",dataIndex:"quantity"},
 {title:"有效期",render:(_,x)=>x.expired?"到期待释放":x.expires_at??"长期"},
 {title:"释放量",render:(_,x)=><Input style={{width:100}} value={amounts[x.id]??x.quantity} onChange={e=>setAmounts({...amounts,[x.id]:e.target.value})}/>},
 {title:"操作",render:(_,x)=><Button disabled={busy||!note.trim()} onClick={()=>submit(x)}>释放</Button>}]}/>
 </Space>}
 </Card>
}

type PrintRow={id:string;kind:string;code:string;status:string;version_no:number;sha256?:string;missing:string[];invalidated:boolean};
type Edition={is_active:boolean;language:string;edition:number;logo_ready:boolean};
function PrintPanel({saved,headers,run}:{saved:Result;headers:()=>HeadersInit;run:(fn:()=>Promise<void>)=>Promise<void>}){
 const [rows,setRows]=useState<PrintRow[]>([]);
 const [reason,setReason]=useState("");
 const [lang,setLang]=useState("zh");
 const [catalog,setCatalog]=useState<components["schemas"]["Registry"]>();
 const [domain,setDomain]=useState("全部");
 const [templates,setTemplates]=useState<Edition[]>();
 const [sku,setSku]=useState(false);
 const prefix=`/api/v1/documents/quotation/${saved.id}` as const;
 const refresh=async()=>setRows((await apiRequest<PrintRow[]>(`${base}/${saved.id}/prints?revision_id=${saved.version_id}`,{headers:headers()})).data);
 const list=async()=>setTemplates((await apiRequest<Edition[]>("/api/v1/quotation-templates",{headers:headers()})).data);
 function submit(path:`/api/${string}`,value:object){
   void run(async()=>{
     await createIdempotentOperation(path,{method:"POST",headers:headers(),body:JSON.stringify(value)}).send();
     if(path.endsWith("/publish"))await list();else await refresh();
   });
 }
 function request(preview:boolean,copy?:string){
    submit(`${prefix}/${preview?"print-preview":"render"}`,{revision_id:saved.version_id,version_no:saved.version_no,copy_of:copy});
 }
 async function download(row:PrintRow){
   const res=await fetch(`/api/v1/document-renders/${row.id}/pdf`,{headers:headers(),cache:"no-store"});
   if(!res.ok)throw new Error();
   const bytes=await res.arrayBuffer();
   const hash=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes)),b=>b.toString(16).padStart(2,"0")).join("");
   if(hash!==row.sha256)throw new Error();
   const a=document.createElement("a");
   a.href=URL.createObjectURL(new Blob([bytes],{type:"application/pdf"}));
   a.download=row.code+".pdf";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
 }
 const edition=templates?.find(t=>t.language===lang);
 return <Card title="报价 PDF · 版本与校验">
 <Space wrap><Button onClick={()=>request(true)}>水印预览</Button><Button onClick={()=>request(false)}>申请正式原件</Button>
 <Button onClick={()=>void run(refresh)}>刷新打印记录</Button>
 <Input placeholder="原件失效原因" value={reason} onChange={e=>setReason(e.target.value)}/></Space>
 <p>完整审批或正式资料缺失时仅可预览。下载前自动核对 SHA-256。</p>
 {rows.map(r=><Card key={r.id} size="small" title={r.kind+" · "+(r.invalidated?"已失效":r.status)}>
 校验码 {r.code}　SHA-256 {r.sha256??"—"}
 {r.missing.length>0&&<p>正式版缺项 {r.missing.join("、")}</p>}
 {r.status==="ready"&&<Space wrap><Button onClick={()=>void run(()=>download(r))}>校验并下载</Button>
 {r.kind==="original"&&<><Button onClick={()=>request(false,r.id)}>生成状态副本</Button>
 <Button danger disabled={!reason.trim()||r.invalidated} onClick={()=>submit(`/api/v1/document-renders/${r.id}/invalidate`,{version_no:r.version_no,reason})}>失效原件</Button></>}</Space>}</Card>)}
 <Button onClick={()=>void run(list)}>管理模板</Button>
 <Button onClick={()=>void run(async()=>setCatalog((await apiRequest<components["schemas"]["Registry"]>("/api/v1/print-catalog",{headers:headers()})).data))}>打印目录与版本记录</Button>
 {catalog&&<Card title="全单据打印目录">
 <p>仅报价已接入，仍需通过审批和权限校验。预留权限不授予打印能力。</p>
 <Select style={{width:190}} value={domain} onChange={setDomain} options={["全部",...new Set(catalog.entries.flatMap(e=>e.domains))].map(value=>({value,label:value}))}/>
 <Table size="small" rowKey="template_code" dataSource={catalog.entries.filter(e=>domain==="全部"||e.domains.includes(domain))}
 columns={[{title:"单据",dataIndex:"name"},{title:"模板编码",dataIndex:"template_code"},{title:"纸型",dataIndex:"paper_size"},{title:"接入状态",render:(_,e)=>e.state==="LIVE"?"已接入":e.state==="SAMPLE"?"仅合成样张":"仅登记"}]}
 expandable={{expandedRowRender:e=><div>
 <p>{e.domains.join(" / ")} · {e.device} · {e.orientation} · {e.languages.join(" / ")}</p>
 <p>必填 {e.required.join("、")}　默认脱敏 {e.masked.join("、")}　禁止 {e.forbidden.join("、")}</p>
 <p>{Object.entries(e.permissions).map(([action,right])=>action+" → "+right).join(" · ")}</p>
 {catalog.history.filter(v=>v.template_code===e.template_code).map(v=><p key={v.id}>{v.language} v{v.edition} · {v.is_active?"发布":"停用"} · {v.created_at} · {v.created_by} · {v.resource_version} / {v.field_policy}</p>)}
 </div>}}/></Card>}
 {templates&&<Space wrap><Select value={lang} options={[{label:"中文",value:"zh"},{label:"English",value:"en"}]} onChange={setLang}/>
 {edition?.is_active&&<Button danger onClick={()=>submit("/api/v1/quotation-templates/publish",{language:lang,version_no:edition.edition,is_active:false})}>停用后续选版</Button>}
 当前版本 {edition?.edition??0} {edition&&!edition.is_active?"已停用":""} · {edition?.logo_ready?"已有标志":"待核准标志"}
 <label><input type="checkbox" checked={sku} onChange={e=>setSku(e.target.checked)}/>显示内部编码</label>
 <Button onClick={()=>submit("/api/v1/quotation-templates/publish",{language:lang,show_sku:sku,version_no:edition?.edition??0})}>发布新版（仅影响后续保存）</Button></Space>}
 </Card>
}

type ApprovalView={version_no:number;status:string;gates:Record<string,string>;pending:string[];days:number;baseline:number;credit:Record<string,string>|null;special?:Record<string,string>};
type PreView={version_no:number;action:string;owner?:string;lines:{line_no:number;sku:string;quantity:string;net:string;floor?:string;signed:boolean}[]};
const approvalLabels:Record<string,string>={credit:"信用",floor:"最低价",terms:"账期",special:"特殊付款",margin:"毛利",finance:"财务",business:"业务负责人",overdue:"逾期",excess:"超限",draft:"未提交",pending:"待审",approved:"已通过",unknown:"缺少可信依据",stale:"已失效或需重评",not_required:"无需审批",rejected:"已驳回",withdrawn:"已撤回"};
function ApprovalPanel({saved,headers,run,values,bind,busy}:{saved?:Result;headers:()=>HeadersInit;run:(fn:()=>Promise<void>)=>Promise<void>;values:()=>Promise<Quote>;bind:(id:string)=>void;busy:boolean}){
 const [reason,note]=useState("");
 const [joint,show]=useState<ApprovalView>();
 const [requestId,selectRequest]=useState("");
 const [owner,assign]=useState("");
 const [pre,setPre]=useState<PreView>();
 const low=`${base}/low-requests` as const;
 const review=`${base}/${saved?.id}/approval` as const;
 const disabled=busy||!reason.trim();
 async function reload(){
   const res=await apiRequest<ApprovalView>(`${review}?revision_id=${saved?.version_id}`,{headers:headers()});
   show(res.data);
 }
 async function lookup(id:string){
   const res=await apiRequest<PreView>(`${low}/${encodeURIComponent(id)}`,{headers:headers()});
   setPre(res.data);
 }
 async function post(path:`/api/${string}`,data:object){
   const res=await createIdempotentOperation<{resource_id:string}>(path,{method:"POST",headers:headers(),body:JSON.stringify({...data,reason})}).send();
   return res.data.resource_id;
 }
 function decide(action:string,gate?:string){
   void run(async()=>{await post(review,{action,gate,revision_id:saved?.version_id,version_no:joint?.version_no});await reload()});
 }
 function sign(action:string,line_no?:number){
   void run(async()=>{await post(`${low}/${encodeURIComponent(requestId)}`,{action,line_no,owner_id:action==="assign"?owner:undefined,version_no:pre?.version_no});await lookup(requestId)});
 }
 async function prepare(){
   const v=await values();
   const id=await post(low,{quotation_id:saved?.id,version_no:saved?.version_no??0,quote:{...v,low_request_id:null,valid_until:v.valid_until||null,company_bank_account_id:v.company_bank_account_id||null}});
   selectRequest(id);await lookup(id);
 }
 return <Card title="报价审批" size="small"><Space direction="vertical" style={{width:"100%"}}>
 <Input value={reason} onChange={e=>note(e.target.value)} maxLength={100} placeholder="本次操作原因（必填）"/>
 <Typography.Text strong>低价预申请</Typography.Text>
 <Space wrap><Button disabled={disabled} onClick={()=>void run(prepare)}>按当前表单申请</Button>
 <Input value={requestId} style={{width:340}} placeholder="预申请 ID" onChange={e=>{selectRequest(e.target.value.trim());setPre(undefined)}}/>
 <Button disabled={!requestId||busy} onClick={()=>void run(()=>lookup(requestId))}>读取申请</Button></Space>
 {pre&&<><Space wrap>版本 {pre.version_no} · {pre.action} · 出货负责人 {pre.owner??"待指派"}
 <Input placeholder="出货负责人用户 ID" value={owner} onChange={e=>assign(e.target.value.trim())}/>
 <Button disabled={disabled||!owner} onClick={()=>sign("assign")}>独立指派（清除原签署）</Button></Space>
 {pre.lines.map(l=><Space wrap key={l.line_no}>第 {l.line_no} 行 · {l.sku} · 数量 {l.quantity} · 未税价 {l.net} {l.floor&&" · 限价 "+l.floor}
 {l.signed?"已签署":<><Button disabled={disabled} onClick={()=>sign("approve",l.line_no)}>批准低价</Button><Button danger disabled={disabled} onClick={()=>sign("reject",l.line_no)}>驳回</Button></>}</Space>)}
 <Button disabled={!pre.lines.every(l=>l.signed)||pre.action==="low_bound"} onClick={()=>bind(requestId)}>带入本次保存</Button></>}
 {saved&&<><Space wrap><Typography.Text strong>联合审批 · V{saved.version_no}</Typography.Text><Button disabled={busy} onClick={()=>void run(reload)}>检查五项门禁</Button></Space>
 {joint&&<><Space wrap>{approvalLabels[joint.status]} · 约定 {joint.days} 天 / 授权 {joint.baseline} 天
 <Button disabled={disabled} onClick={()=>decide("submit")}>提交或重评</Button><Button disabled={disabled} onClick={()=>decide("withdraw")}>撤回</Button></Space>
 <Space wrap>{Object.entries(joint.gates).map(([g,s])=><Alert key={g} type={s==="unknown"?"warning":"info"} message={approvalLabels[g]+" · "+approvalLabels[s]}/>)}</Space>
 {joint.credit&&<p>额度 {joint.credit.limit} · 预计占用 {joint.credit.total??"未知"} · 超限 {joint.credit.excess??"未知"} · 逾期 {joint.credit.overdue??"未知"}</p>}
 {joint.special&&<p>标准条件 {joint.special.standard} · 约定预付比例 {joint.special.prepayment} · 最低比例 {joint.special.minimum}</p>}
 {joint.status==="pending"&&joint.pending.map(g=><Space key={g}>{g.split(".").map(k=>approvalLabels[k]).join(" / ")}
 <Button disabled={disabled} onClick={()=>decide("approve",g)}>批准该项</Button><Button danger disabled={disabled} onClick={()=>decide("reject",g)}>驳回本轮</Button></Space>)}</>}</>}
 </Space></Card>
}
