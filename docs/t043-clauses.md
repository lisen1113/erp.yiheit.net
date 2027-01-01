# T043 合同条款库与风险分级

V2.2 §42–50，T043-01 至 12 方案 A。条款库、合同版本和审批需求保持公司隔离。仅 DRAFT_ONLY。合成验收不代替业务和法务对实际条款的确认。

0037_contract_clauses 增加 contract_clause_template 与 contract_clause_instance，后者使用不可修改的合同版本外键。实际内容、风险、来源、标题、正文、顺序及原因保存在实例 JSON，需求清单随合同版本冻结。已有证据时禁止破坏性降级。
