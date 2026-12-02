"use client";

import { Alert, Button, Card, Form, Input, Select, Space, Table, Typography } from "antd";
import { useRef, useState } from "react";
import type { components } from "@yihe/contracts";
import { apiRequest, createIdempotentOperation } from "../../lib/api-client";
import { createAuthSession } from "../../lib/auth-session";
import { permissionState } from "../../lib/authorization";

type Account = components["schemas"]["AccountView"];
type Change = components["schemas"]["ChangeView"];
type Grants = components["schemas"]["EffectivePermissions"];
type Challenge = components["schemas"]["Challenge"];
type Panel = {action: string; title: string; account?: Account; change?: Change};
const endpoint = "/api/v1/company-bank-accounts";
const kinds = [{value: "BASIC", label: "基本户"}, {value: "GENERAL", label: "一般户"}, {value: "OTHER", label: "其他"}];

export default function CompanyBankAccounts() {
  const [auth] = useState(createAuthSession);
  const [grants, setGrants] = useState<Grants>();
  const [challenge, setChallenge] = useState<Challenge>();
  const [setupUri, setSetupUri] = useState<string>();
  const [rows, setRows] = useState<Account[]>([]);
  const [offset, setOffset] = useState(0);
  const [panel, setPanel] = useState<Panel>();
  const [changes, setChanges] = useState<{account: Account; items: Change[]}>();
  const [revealed, setRevealed] = useState<{id: string; number: string}>();
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const pending = useRef<{signature: string; request: ReturnType<typeof createIdempotentOperation>} | null>(null);
  const [security, setSecurity] = useState<components["schemas"]["BankKeyStatus"]>();
  const [rotation, setRotation] = useState<components["schemas"]["BankRotationResult"]>();
  const [history, setHistory] = useState<components["schemas"]["BankAccountSecurityStatus"]>();
  const [rotating, setRotating] = useState(false);
  const securityPath = "/api/v1/bank-account-security";
  const headers = () => ({...auth.authorization(), "Content-Type": "application/json"});
  const can = (action: string) => !!grants && permissionState(grants, "bank_account." + action) === "allowed";
  const fail = (error: unknown) => setError(error instanceof Error ? error.message : "操作失败。");
  const open = (next: Panel) => {setRevealed(undefined); setPanel(next); setError(""); pending.current = null;};

  async function load(start = offset) {
    setRows((await apiRequest<Account[]>(`${endpoint}?offset=${start}`, {headers: headers()})).data);
    setOffset(start);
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
      await load(0);
    } catch (e) {fail(e);}
  }

  async function loadChanges(account: Account) {
    setRevealed(undefined);
    const data = (await apiRequest<Change[]>(`${endpoint}/${account.id}/change-requests`, {headers: headers()})).data;
    setChanges({account, items: data});
  }

  async function reveal(account: Account) {
    setError("");
    setRevealed(undefined);
    try {
      const result = await apiRequest<components["schemas"]["FullNumber"]>(
        `${endpoint}/${account.id}/full-account-number`, {headers: headers(), cache: "no-store"});
      setRevealed({id: account.id, number: result.data.bank_account_no});
    } catch (e) {fail(e);}
  }

  async function submit(values: Record<string, unknown>) {
    if (!panel || saving) return;
    const {account, change, action} = panel;
    const url = account ? `${endpoint}/${account.id}${action === "edit" ? "" :
      change ? `/change-requests/${change.id}/${action}` : `/${action}`}` as const : endpoint;
    const method = action === "edit" ? "PATCH" : "POST";
    const body = JSON.stringify({...values, ...(account ? {version_no: change?.version_no ?? account.version_no} : {})});
    const signature = JSON.stringify([method, url, body]);
    setSaving(true); setError("");
    try {
      if (pending.current?.signature !== signature) {
        pending.current = {signature, request: createIdempotentOperation(url, {method, headers: headers(), body})};
      }
      await pending.current.request.send();
      pending.current = null;
      setPanel(undefined);
      await load();
      if (account && changes?.account.id === account.id) await loadChanges(account);
    } catch (e) {fail(e);} finally {setSaving(false);}
  }

  async function loadSecurity() {
    setSecurity((await apiRequest<components["schemas"]["BankKeyStatus"]>(
      `${securityPath}/rotation`, {headers: headers()},
    )).data);
  }

  async function rotate(fromVersion: string) {
    setRotating(true);
    try {
      const result = await apiRequest<components["schemas"]["BankRotationResult"]>(
        `${securityPath}/rotation`, {method: "POST", headers: headers(),
          body: JSON.stringify({from_version: fromVersion})},
      );
      setRotation(result.data);
      await loadSecurity();
    } catch (e) {fail(e);} finally {setRotating(false);}
  }

  return <main>
    <Typography.Title level={2}>银行账户管理</Typography.Title>
    {error && <Alert type="error" showIcon message={error} />}
    {!grants ? <Form layout="vertical" onFinish={login}>
      {setupUri && <Typography.Paragraph copyable>{setupUri}</Typography.Paragraph>}
      {challenge ? <Form.Item name="otp" label="动态验证码" rules={[{required: true}]}><Input /></Form.Item> : <>
        <Form.Item name="username" label="用户名" rules={[{required: true}]}><Input /></Form.Item>
        <Form.Item name="password" label="密码" rules={[{required: true}]}><Input.Password /></Form.Item>
      </>}
      <Button type="primary" htmlType="submit">登录</Button>
    </Form> : <>
      <Space wrap>
        {can("create") && <Button type="primary" onClick={() => open({action: "create", title: "新建银行账户"})}>新建银行账户</Button>}
        <Button onClick={() => void auth.logout().catch(fail).finally(() => {
          setGrants(undefined); setSecurity(undefined); setRotation(undefined); setHistory(undefined); setRows([]); setPanel(undefined); setChanges(undefined); setRevealed(undefined); pending.current = null;
        })}>退出</Button>
      </Space>
      {can("key_rotation.view") && <Button onClick={() => void loadSecurity().catch(fail)}>密钥状态</Button>}
      {security && can("key_rotation.view") && <Card title="银行账户密钥轮换">
        <p>当前密钥版本 {security.active_version}</p>
        {Object.entries(security.remaining).map(([version, count]) => <Space key={version}>
          <span>{version} 待升级 {count} 条</span>
          {can("key_rotation.execute") && <Button loading={rotating} onClick={() => void rotate(version)}>
            执行一批重新加密
          </Button>}
        </Space>)}
        {rotation && <Alert type={rotation.failed ? "error" : "success"}
          message={rotation.failed ? "本批失败，已回滚。" :
            `已处理 ${rotation.account_ids.length + rotation.snapshot_ids.length + rotation.change_request_ids.length} 条，剩余 ${rotation.remaining} 条`} />}
      </Card>}
      {history && can("key_rotation.view") && <Card title="安全历史">
        <Button onClick={() => setHistory(undefined)}>关闭历史</Button>
        <p>版本 {history.version} {history.active ? "当前写入版本" : "待升级"}</p>
        <p>最近轮换 {history.last_rotation_at ?? "尚无记录"}</p>
        {history.history.map(row => <p key={row.trace_id + row.action + row.created_at}>
          {row.created_at} {row.action} {row.outcome} {row.actor_user_id} {row.trace_id}
        </p>)}
      </Card>}
      <Table<Account> rowKey="id" dataSource={rows} pagination={false} columns={[
        {title: "账户编码", dataIndex: "account_code"}, {title: "账户名称", dataIndex: "account_name"},
        {title: "银行", dataIndex: "bank_name"}, {title: "脱敏账号", dataIndex: "masked_account_no"},
        {title: "类型", render: (_, account) => kinds.find(kind => kind.value === account.account_type)?.label},
        {title: "币种", dataIndex: "currency_code"}, {title: "期初金额", dataIndex: "opening_balance"},
        {title: "默认收款", render: (_, account) => account.is_default_receipt ? "是" : "否"},
        {title: "默认付款", render: (_, account) => account.is_default_payment ? "是" : "否"},
        {title: "状态", render: (_, account) => account.is_active ? "启用" : "停用"},
        {title: "操作", render: (_, account) => <Space wrap>
          {can("edit") && <Button onClick={() => open({action: "edit", title: "编辑账户", account})}>编辑</Button>}
          {can(account.is_active ? "disable" : "enable") && <Button onClick={() => open({
            action: account.is_active ? "disable" : "enable", title: account.is_active ? "停用账户" : "启用账户", account,
          })}>{account.is_active ? "停用" : "启用"}</Button>}
          {can("default.set") && account.is_active && <>
            <Button onClick={() => open({action: "set-default-receipt", title: "设为默认收款账户", account})}>默认收款</Button>
            <Button onClick={() => open({action: "set-default-payment", title: "设为默认付款账户", account})}>默认付款</Button>
          </>}
          {can("key_rotation.view") && <Button onClick={() => void apiRequest<components["schemas"]["BankAccountSecurityStatus"]>(
            `${securityPath}/accounts/${account.id}/history`, {headers: headers()},
          ).then(result => setHistory(result.data)).catch(fail)}>安全历史</Button>}
          {can("view_full") && <Button onClick={() => void reveal(account)}>查看完整账号</Button>}
          {can("change.request") && <Button onClick={() => open({action: "request-number-change", title: "申请变更账号", account})}>变更账号</Button>}
          {can("opening_balance.set") && !account.is_active && !account.opening_balance_date && <Button onClick={() => open({
            action: "request-opening-balance", title: "申请非零期初余额", account,
          })}>设置期初</Button>}
          {can("view_masked") && <Button onClick={() => void loadChanges(account).catch(fail)}>变更申请</Button>}
        </Space>},
      ]} />
      <Space>
        <Button disabled={offset === 0} onClick={() => void load(offset - 50).catch(fail)}>上一页</Button>
        <Button disabled={rows.length < 50} onClick={() => void load(offset + 50).catch(fail)}>下一页</Button>
      </Space>
      {revealed && <Card title="完整账号" extra={<Button onClick={() => setRevealed(undefined)}>隐藏账号</Button>}>
        <Typography.Text>{revealed.number}</Typography.Text>
      </Card>}
      {changes && <Card title={`变更申请 · ${changes.account.account_name}`}>
        <Table<Change> rowKey="id" dataSource={changes.items} pagination={false} columns={[
          {title: "类型", render: (_, row) => row.request_type === "OPENING" ? "期初余额" : "账号变更"},
          {title: "状态", render: (_, row) => ({PENDING: "待审批", APPROVED: "已批准", REJECTED: "已拒绝"})[row.status]},
          {title: "期初金额", dataIndex: "amount"}, {title: "基准日", dataIndex: "as_of_date"},
          {title: "审批", render: (_, change) => change.status === "PENDING" && can("change.approve") && <Space>
            <Button onClick={() => open({action: "approve", title: "批准申请", account: changes.account, change})}>批准</Button>
            <Button onClick={() => open({action: "reject", title: "拒绝申请", account: changes.account, change})}>拒绝</Button>
          </Space>},
        ]} />
      </Card>}
      {panel && <Card title={panel.title} key={`${panel.action}-${panel.account?.id}-${panel.change?.id}`}>
        <Form layout="vertical" onFinish={submit} initialValues={panel.action === "edit" && panel.account ? {
          account_name: panel.account.account_name, bank_name: panel.account.bank_name,
          bank_branch: panel.account.bank_branch, description: panel.account.description,
        } : undefined}>
          {panel.action === "create" && <>
            <Form.Item name="account_code" label="账户编码" rules={[{required: true}]}><Input maxLength={32} /></Form.Item>
            <Form.Item name="account_type" label="账户类型" rules={[{required: true}]}><Select options={kinds} /></Form.Item>
          </>}
          {["create", "edit"].includes(panel.action) && <>
            <Form.Item name="account_name" label="账户名称" rules={[{required: true}]}><Input maxLength={200} /></Form.Item>
            <Form.Item name="bank_name" label="银行" rules={[{required: true}]}><Input maxLength={200} /></Form.Item>
            <Form.Item name="bank_branch" label="支行"><Input maxLength={200} /></Form.Item>
            <Form.Item name="description" label="备注"><Input.TextArea maxLength={500} /></Form.Item>
          </>}
          {["create", "request-number-change"].includes(panel.action) &&
            <Form.Item name="bank_account_no" label="银行账号" rules={[{required: true}]}><Input.Password autoComplete="off" /></Form.Item>}
          {panel.action === "request-opening-balance" && <>
            <Form.Item name="amount" label="期初金额（CNY）" rules={[{required: true}]}><Input inputMode="decimal" /></Form.Item>
            <Form.Item name="as_of_date" label="基准日" rules={[{required: true}]}><Input type="date" /></Form.Item>
          </>}
          {panel.action === "enable" && !panel.account?.opening_balance_date &&
            <Form.Item name="confirm_zero_as_of" label="确认零余额基准日" rules={[{required: true}]}><Input type="date" /></Form.Item>}
          {["request-number-change", "request-opening-balance", "reject"].includes(panel.action) &&
            <Form.Item name="reason" label="原因" rules={[{required: true}]}><Input.TextArea maxLength={500} /></Form.Item>}
          <Space><Button htmlType="submit" type="primary" loading={saving}>确认</Button>
            <Button onClick={() => {setPanel(undefined); pending.current = null;}}>取消</Button></Space>
        </Form>
      </Card>}
    </>}
  </main>;
}
