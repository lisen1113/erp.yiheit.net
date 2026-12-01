"use client";

import { Alert, Button, Card, Descriptions, Form, Input, Space, Typography } from "antd";
import Link from "next/link";
import { useRef, useState } from "react";
import type { components } from "@yihe/contracts";
import { apiRequest, createIdempotentOperation } from "../../lib/api-client";
import { createAuthSession } from "../../lib/auth-session";
import { permissionState } from "../../lib/authorization";

const path = "/api/v1/company-profile";
const ordinary = {
  short_name_en: "英文简称", office_address_cn: "中文办公地址", office_address_en: "英文办公地址",
  receipt_address: "收货地址", shipping_address: "发货地址", postal_code: "邮编", telephone: "电话", website: "官网",
} as const;
const controlled = {
  legal_name_cn: "中文法定名称", legal_name_en: "英文法定名称", short_name_cn: "中文简称",
  registered_address_cn: "中文注册地址", registered_address_en: "英文注册地址",
  tax_no: "税号", unified_social_credit_code: "统一社会信用代码",
} as const;
type Profile = components["schemas"]["ProfileView"];
type Change = components["schemas"]["CompanyProfileChangeView"];
type Grants = components["schemas"]["EffectivePermissions"];
type Challenge = components["schemas"]["Challenge"];
type Field = keyof typeof ordinary | keyof typeof controlled;
type Editor = "ordinary" | "controlled" | {change: Change; action: "approve" | "reject"};

export default function CompanyProfile() {
  const [auth] = useState(createAuthSession);
  const [challenge, setChallenge] = useState<Challenge>();
  const [setupUri, setSetupUri] = useState<string>();
  const [grants, setGrants] = useState<Grants>();
  const [profile, setProfile] = useState<Profile>();
  const [changes, setChanges] = useState<Change[]>([]);
  const [editor, setEditor] = useState<Editor>();
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const pending = useRef<{signature: string; operation: ReturnType<typeof createIdempotentOperation>} | null>(null);
  const headers = () => ({...auth.authorization(), "Content-Type": "application/json"});
  const can = (code: string) => !!grants && permissionState(grants, code) === "allowed";
  const fail = (e: unknown) => setError(e instanceof Error ? e.message : "操作失败。");

  async function load() {
    const [current, requests] = await Promise.all([
      apiRequest<Profile>(path, {headers: headers()}),
      apiRequest<Change[]>(`${path}/change-requests`, {headers: headers()}),
    ]);
    setProfile(current.data);
    setChanges(requests.data);
  }

  async function login(values: {username: string; password: string; otp: string}) {
    setError("");
    try {
      if (challenge) {
        const payload = {challenge: challenge.challenge, code: values.otp};
        if (setupUri) await auth.enableMfa(payload); else await auth.verifyMfa(payload);
      } else {
        const result = await auth.login({username: values.username, password: values.password});
        if (result.status !== "authenticated") {
          if (result.status === "mfa_setup_required") {
            setSetupUri((await auth.setupMfa({challenge: result.challenge, password: values.password})).otpauth_uri);
          }
          setChallenge(result);
          return;
        }
      }
      setChallenge(undefined); setSetupUri(undefined);
      setGrants((await apiRequest<Grants>("/api/v1/auth/me/permissions", {headers: headers()})).data);
      await load();
    } catch (e) {fail(e);}
  }

  async function submit(values: Record<string, string>) {
    if (!editor || !profile || saving) return;
    const {reason, ...inputs} = values;
    const changed = Object.fromEntries(Object.entries(inputs).map(([key, value]) => [key, value || null])
      .filter(([key, value]) => profile[key as Field] !== value));
    const url = typeof editor === "object" ? `${path}/change-requests/${editor.change.id}/${editor.action}` as const :
      editor === "ordinary" ? path : `${path}/change-requests` as const;
    const method = typeof editor === "object" ? "POST" : editor === "ordinary" ? "PATCH" : "PUT";
    const body = JSON.stringify(typeof editor === "object" ? {
      version_no: editor.change.version_no, ...(editor.action === "reject" ? {reason} : {}),
    } : editor === "ordinary" ? {...changed, version_no: profile.version_no} :
      {changes: changed, reason, version_no: profile.version_no});
    const signature = JSON.stringify([url, method, body]);
    setError(""); setSaving(true);
    try {
      if (pending.current?.signature !== signature) {
        pending.current = {signature, operation: createIdempotentOperation(url, {method, body, headers: headers()})};
      }
      await pending.current.operation.send();
      pending.current = null; setEditor(undefined);
      await load();
    } catch (e) {fail(e);} finally {setSaving(false);}
  }

  const editFields = editor === "ordinary" ? ordinary : editor === "controlled" ? controlled : {};
  return <main>
    <Typography.Title level={2}>公司资料</Typography.Title>
    {error && <Alert showIcon type="error" message={error} />}
    {!grants ? <Form layout="vertical" onFinish={login}>
      {setupUri && <Typography.Paragraph copyable>{setupUri}</Typography.Paragraph>}
      {challenge ? <Form.Item name="otp" label="动态验证码" rules={[{required: true}]}><Input /></Form.Item> : <>
        <Form.Item name="username" label="用户名" rules={[{required: true}]}><Input /></Form.Item>
        <Form.Item name="password" label="密码" rules={[{required: true}]}><Input.Password /></Form.Item>
      </>}
      <Button type="primary" htmlType="submit">登录</Button>
    </Form> : profile && <Space direction="vertical" style={{display: "flex"}}>
      <Space>{can("company.profile.edit") && <>
        <Button onClick={() => setEditor("ordinary")}>编辑联系与办公资料</Button>
        <Button onClick={() => setEditor("controlled")}>申请公司资料变更</Button>
      </>}<Button onClick={() => void load().catch(fail)}>刷新</Button>
      <Button onClick={() => void auth.logout().catch(fail).finally(() => {
        setGrants(undefined); setProfile(undefined); setChanges([]); setEditor(undefined); pending.current = null;
      })}>退出</Button></Space>
      {([[controlled, "公司登记资料"], [ordinary, "联系与办公资料"]] as const).map(([fields, title]) =>
        <Descriptions key={String(title)} title={String(title)} bordered items={Object.entries(fields).map(([key, label]) =>
          ({key, label: String(label), children: profile[key as Field] ?? "—"}))} />)}
      <Card title="默认收款账户" extra={can("bank_account.default.set") &&
        <Link href="/company-bank-accounts">前往银行账户管理切换</Link>}>{profile.default_receipt
        ? [profile.default_receipt.account_name, profile.default_receipt.bank_name, profile.default_receipt.bank_branch, profile.default_receipt.account_no].filter(Boolean).join(" · ")
        : "尚未设置"}</Card>
      {editor && <Card title={typeof editor === "object" ? (editor.action === "approve" ? "批准变更" : "驳回变更") : "填写公司资料"}
        key={typeof editor === "object" ? editor.change.id + editor.action : editor}>
        <Form layout="vertical" onFinish={submit} initialValues={Object.fromEntries(Object.keys(editFields)
          .map(key => [key, profile[key as Field] ?? ""]))}>
          {Object.entries(editFields).map(([key, label]) => <Form.Item key={key} name={key} label={String(label)}><Input /></Form.Item>)}
          {(editor === "controlled" || (typeof editor === "object" && editor.action === "reject")) &&
            <Form.Item name="reason" label="原因" rules={[{required: true}]}><Input.TextArea maxLength={500} /></Form.Item>}
          <Space><Button type="primary" htmlType="submit" loading={saving}>确认</Button>
            <Button onClick={() => {setEditor(undefined); pending.current = null;}}>取消</Button></Space>
        </Form>
      </Card>}
      <Typography.Title level={3}>变更申请</Typography.Title>
      {changes.map(change => <Card key={change.id} title={({SUBMITTED: "待审核", APPROVED: "已批准",
        APPLIED: "已应用", REJECTED: "已驳回", STALE: "已失效"})[change.status] ?? change.status}>
        <Typography.Paragraph>{change.reason}</Typography.Paragraph>
        {Object.entries(change.proposed_snapshot).map(([key, value]) => <p key={key}>
          {controlled[key as keyof typeof controlled]} {change.before_snapshot[key] ?? "—"} → {value ?? "—"}
        </p>)}
        {change.status === "SUBMITTED" && can("company.profile.approve") && <Space>
          <Button onClick={() => setEditor({change, action: "approve"})}>批准</Button>
          <Button onClick={() => setEditor({change, action: "reject"})}>驳回</Button>
        </Space>}
      </Card>)}
    </Space>}
  </main>;
}
