# T044 合同审批流

依据 V2.2 §43–50、§111 及 T044-01 至 06。T043 产生需求，T044 记录决策。审批完成仅冻结版本，不签发、不签署、不授权正式打印。

合同页面核对当前版本、条款差异、风险与阻断后提交。GET /api/v1/sales-contracts/{id}/approvals 可指定 version_no 查询旧版本。POST 同路径携带版本、清单依据摘要、已读序号、操作、审批职责、原因及幂等键。每次重新核对公司与报价范围、原报价版本、审批及绑定。只有 contract_review 和 T044_PENDING 由本流程接管。缺失可信政策、资料缺失、失效模板与报价差异均不放行。服务端 ERP_CONTRACT_AUTO_LOW 按公司 UUID:模板摘要精确匹配，多个条目用英文逗号分隔，未配置默认关闭。当前没有启用任何公司自动放行策略，正式政策来源未接入。合成测试不向客户端开放事实输入。

contract.submit 用于提交及本人撤回。contract.review.business、contract.review.owner、contract.review.finance、contract.review.legal、contract.translation_review 独立授权，contract.approve 必须显式具备公司范围总经理终审授权。部署时人工核验授权，不按角色名推断。高风险在必需意见齐备后总经理确认。总经理只能代他人提交后受控终审，合同及版本制单人禁止审批。例外不得跳过强制审查。拒绝后新版本重提，撤回重提清空当轮进度。不存在全局职责分离豁免。

0038_contract_approval 追加决定，记录风险摘要、清单哈希、操作人和时间、例外与风险确认、Trace ID。冻结标志取自该版本 approved 事件，不改历史合同正文。触发器拒绝改删及破坏性降级。业务锁顺序为公司、报价、合同。自动放行由 AUTO 标注，操作人表示发起者。

本地 pytest -q apps/api/tests 通过 257 项，Ruff、mypy 通过。CI 的 test_contract_content_approval_binding 覆盖真实未知阻断及合成风险报告下的并发、幂等、独立审计与记录保护。test_postgres_migrations 校验 PostgreSQL 16 升降级及模型一致性。
