import {Alert,Card,Checkbox,Input,Select,Space,Tag} from "antd";

type Texts={title_zh:string;title_en:string;body_zh:string;body_en:string};
type Edit={reason:string;wording?:Texts;parameter?:string;selected?:boolean;position?:number;level?:number};
export type Changes=Record<string,Edit>;
type Values=Texts&{level:number;selected:boolean;position:number};
type Instance={number?:string;effective_risk:string;code:string;edition:number;actual:Values;base:Values;reason?:string;diff:(keyof Values)[];standard:{category:string;risk_level:string;editable_mode:string;parameters:Record<string,Texts>}};
export type Governance={risk:string|null;tags:string[];required:Record<string,string[]>;instances:Instance[];blockers:string[];prior_changes:{code:string;actual:Values;reason:string}[];sha256:string};
const roles:Record<string,string>={LEGAL:"法务",FINANCE:"财务",BUSINESS:"商务",BUSINESS_OWNER:"业务负责人",MANAGEMENT:"管理层",TRANSLATION_REVIEW:"双语等义复核"};
export function ClauseReport({plan:p}:{plan:Governance}){
 return <Card size="small" title={"条款核对 · 偏离风险 "+(p.risk??"未发现偏离")}>
 <p>适用范围 {p.tags.join(" / ")}</p>
 {p.instances.map(x=><Card key={x.code} size="small" title={(x.number??"–")+" · "+x.code+" · v"+x.edition+" · "+x.standard.category}>
 <Tag>{x.effective_risk}</Tag><Tag>{x.standard.editable_mode}</Tag>
 {!x.actual.selected&&<Tag color="red">已移除</Tag>}
 <p>{x.actual.title_zh}　{x.actual.body_zh}</p><p>{x.actual.title_en}　{x.actual.body_en}</p>
 {x.diff.map(k=><p key={k}>{k}　<del>{String(x.base[k])}</del> → <ins>{String(x.actual[k])}</ins></p>)}
 {x.reason&&<p>修改原因　{x.reason}</p>}</Card>)}
 {p.prior_changes.length>0&&<details open><summary>上一版偏离，须逐项核对</summary>{p.prior_changes.map(x=><p key={x.code}>{x.code} · {x.reason} · {JSON.stringify(x.actual)}</p>)}</details>}
 <h4>审批需求 · 尚未送审</h4>
 {Object.entries(p.required).map(([role,why])=><p key={role}>{roles[role]??role}　{why.join("、")}</p>)}
 <Alert type="warning" message="仅供草稿核对，缺失事实及未接入审批阻止推进" description={p.blockers.join("、")}/>
 <small style={{overflowWrap:"anywhere"}}>{p.sha256}</small></Card>
}
type Option={code:string;level:number;optional:boolean;default_selected:boolean;standard:Instance["standard"]&{wording:Texts}};
export function ClauseEditor({options,changes,update}:{options:Option[];changes:Changes;update:(c:Changes)=>void}){
 return <>{options.map(({code,standard:s,optional,default_selected})=>{
 const change=changes[code];
 function set(patch:Partial<Edit>){update({...changes,[code]:{...(change??{reason:""}),...patch}})}
 if(s.editable_mode==="LOCKED")return <p key={code}>{code} · 已锁定</p>;
 return <details key={code}><summary>{code} · {s.risk_level} · {s.wording.title_zh||s.wording.title_en}</summary>
 <Checkbox checked={!!change} onChange={e=>{if(e.target.checked)set({});else{const copy={...changes};delete copy[code];update(copy)}}}>提出偏离</Checkbox>
 {change&&<><Input placeholder="逐条填写原因" value={change.reason} onChange={e=>set({reason:e.target.value})}/>
 {s.editable_mode==="PARAMETER_ONLY"?<Select style={{minWidth:240}} placeholder="选择已审参数" options={Object.entries(s.parameters).map(([value,w])=>({value,label:value+" "+w.body_zh+" "+w.body_en}))} onChange={parameter=>set({parameter})}/>:<>
 {optional&&<Space wrap><Checkbox checked={change.selected??default_selected} onChange={e=>set({selected:e.target.checked})}>纳入</Checkbox>
 <Input type="number" min={1} max={100} placeholder="序号" onChange={e=>set({position:Number(e.target.value)||undefined})}/>
 <Input type="number" min={1} max={3} placeholder="层级" onChange={e=>set({level:Number(e.target.value)||undefined})}/></Space>}
 {(Object.keys(s.wording) as (keyof Texts)[]).filter(k=>s.wording[k]).map(k=><label key={k}>{k}<Input.TextArea value={(change.wording??s.wording)[k]} onChange={e=>set({wording:{...(change.wording??s.wording),[k]:e.target.value}})}/></label>)}</>}</>}</details>
 })}</>
}