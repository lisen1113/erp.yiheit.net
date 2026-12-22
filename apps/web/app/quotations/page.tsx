"use client";
import { Alert, Button, Card, Form, Input, Select, Space, Table, Typography } from "antd";
import { useRef, useState } from "react";
import type { components } from "@yihe/contracts";
import { createAuthSession } from "../../lib/auth-session";
import { apiRequest, ApiRequestError, createIdempotentOperation } from "../../lib/api-client";

type Quote = components["schemas"]["QuoteInput"];
type Result = Quote & {header:{language:string;payment_terms:string;delivery_terms:string};id:string;quote_no:string;version_no:number;quote_date:string;amount_excl_tax:string;tax_amount:string;amount_incl_tax:string};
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
 async function open(id:string,v=""){
   const res=await apiRequest<Result>(`/api/v1/quotations/${encodeURIComponent(id)}${v?"?version_no="+encodeURIComponent(v):""}`,{headers:headers()});
   const q=res.data;setSaved(q);setLookup(id);setVersion(String(q.version_no));
   form.resetFields();form.setFieldsValue({customer_id:q.customer_id,language:q.header.language,payment_terms:q.header.payment_terms,delivery_terms:q.header.delivery_terms,tax_inclusive:q.tax_inclusive,valid_until:q.valid_until,lines:q.lines.map(({sku_id,quantity,unit_price})=>({sku_id,quantity,unit_price}))});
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
 <Space wrap><Input value={lookup} onChange={e=>setLookup(e.target.value)} placeholder="报价 ID"/>
 <Input value={version} onChange={e=>setVersion(e.target.value)} placeholder="版本（空为最新）"/>
 <Button disabled={busy||!lookup} onClick={()=>void run(()=>open(lookup,version))}>读取版本</Button>
 <Button disabled={busy} onClick={()=>{form.resetFields();setSaved(undefined);setContacts([]);setLookup("");setVersion("");}}>新报价</Button></Space>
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
 <Form.Item label="描述语言" name="language"><Select options={[{value:"zh",label:"中文"},{value:"en",label:"英文"}]}/></Form.Item>
 </Space>
 <Form.Item name="company_bank_account_id" label="收款账户 ID（授权时选填，修订需重新确认）"><Input/></Form.Item>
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
