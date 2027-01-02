# T043 合同条款库与风险分级

V2.2 §42–50，T043-01 至 12 方案 A。条款库、合同版本和审批需求保持公司隔离。仅 DRAFT_ONLY。合成验收不代替业务和法务对实际条款的确认。

0037_contract_clauses 增加 contract_clause_template 与 contract_clause_instance，后者使用不可修改的合同版本外键。实际内容、风险、来源、标题、正文、顺序及原因保存在实例 JSON，需求清单随合同版本冻结。已有证据时禁止破坏性降级。

## 使用与验收

标准条款权限分别为 contract.clause_manage、contract.clause_legal、contract.clause_publish。维护、法务、发布三人互异。合成样本仅可预览。内容模板按 pack 中固定的 ID 和摘要引用标准条款，由 category_tags 映射分类 UUID。混合行以场景并集选择，缺少可信分类、适用标准、账期及合规依据均列入阻断项。

当前合同须具备编辑范围及 contract.edit_clause 才能偏离标准。预览后逐条确认旧偏离，绑定时重算，版本及审批需求同事务保存。历史详情读取冻结值。当前版本通过 GET /sales-contracts/{id}/clause-requirements 复核。正式政策事实尚未接入，缺失返回 UNKNOWN，审批需求不等同审批通过。双语修改须独立复核，实际审批由 T044 消费。仅合成数据验证风险路由，实际内容和映射待业务及法务签认。

本地验证包括 pytest -q apps/api/tests/test_clause_rules.py、Ruff、mypy 及前端 lint。PostgreSQL 集成用例 test_contract_content_approval_binding 验证独立发布、错误摘要拒绝、并发、历史保护及停用后的阻断。
