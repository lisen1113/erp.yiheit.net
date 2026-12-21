# T030 · P1 组织与主数据跨模块集成验收及 P2 准备

**人工验收通过。T030 = COMPLETE，P1 组织与主数据 = COMPLETE。** T030-01 至 07 均已裁决，见 [T030-02 至 07](open-questions.md#t030-02-第-30-节导入模板适用范围)。本文记录验收范围、证据定位和通过条件。执行结论以 PR 中绑定最终提交的两套 CI 为准。未部署，不连接正式环境。

## 判定口径

- 基线为 T029 合并提交 `ba1b8b1cd218868578b84d5065bae51d6dc22d9c`、唯一迁移 `0024_unit_tax`。依据 V2.2 第 30、31、116 节及 T030-01，交叉核对第 23–25、29、63–64、89–90、109 节。第 94 节的正式上线验收不在本轮范围。
- 表内为现有路径及测试目标。**自动**指已有可执行断言，**核对**指契约或实现查验，不能替代运行验证；**合成**只证明接口在受控数据下的行为；**待定**必须经人工判断。CRUD 的删除列按停用、撤销或拒绝破坏历史核验，不对在用主数据物理删除。
- 测试简称对应 `apps/api/integration/test_<简称>.py`，冒号后为测试名片段，可用 pytest -k 定位。各列不代表每个字段均有独立用例。测试数据由现有隔离夹具、受控 Seed 和合成标识提供。

## 第 30 节验收矩阵

| 对象与任务 | 建立、查询、修改 | 停用或历史 | 唯一性与并发 | 导入或模板 | 权限与审计 | 证据定位及限制 |
|---|---|---|---|---|---|---|
| 公司 T019 | 已初始化公司读取、普通编辑、法定资料申请 | 法定审批禁止自审，过期拒绝 | 公司隔离、版本冲突；不验新设公司 | 02 已明确不适用 | AUDITOR 只读，默认账户投影 | 自动 company_profile: approval_and_isolation、stale_after_patch、auditor_business |
| 部门 T027 | 组织记录、树移动预览、子树授权 | 下属引用、移动边界 | 部门编码与版本，禁止借改父级扩权 | 组织模板及原子导入 | 子树显式授权与撤销 | 自动 authorization: organization_atomic、subtree_grant、manager_cannot_expand |
| 员工 T027 | 组织记录、调岗、职责交接 | 停用后旧会话拒绝 | 同一交接并发只有一位成功 | 组织模板 | 权限重读，交接原因与单条审计 | 自动 authorization: organization_lifecycle；customers: concurrent_handover、contacts_follow；pricing: employee_disable |
| 用户、角色 T004–008、T027 | 用户管理、角色与权限分配 | 账户禁用、撤权、会话失效 | 版本检查、并发刷新重用 | 02 已明确不适用 | 公司、本人、部门、MFA、SoD、拒绝事件 | 自动 authentication: disabled_account、rotation_reuse；authorization: old_token、bootstrap；audit: role_grant_rollback |
| 统一主体 T012 | 客供共用一个 UUID | 状态变更保留关联 | 同公司规范化非空税号唯一、并发冲突 | 客供导入共用 | 掩码、全号独立授权、审计失败回滚 | 自动 business_partners: shared_identity、concurrent_tax_no、audit_failure |
| 客户 T013、T025 | 客户档案、负责人、渠道标识 | 停用后新业务可用性检查 | 客户号冲突和原子回滚 | CSV/XLSX，坏行隔离 | 公司范围、负责人交接、授权取价 | 自动 customers: existing_supplier、customer_number；customer_import；pricing: customer_pricing_handoff |
| 联系人 T028 | 客户下新增、编辑、设置主联系人 | 停用清主标记、恢复不递补 | 同名且同非空电话或邮箱；并发主联系人唯一 | CSV/XLSX 整批原子 | 跟随客户、人员和部门，重放与审计 | 自动 customers: contact_primary、contact_database、contact_import、contacts_follow |
| 供应商 T014 | 复用客户主体，采购负责人独立 | 停用及重新启用 | 供应商编号并发冲突 | CSV/XLSX，坏行隔离 | 公司范围、交接授权、银行脱敏 | 自动 suppliers: existing_customer、supplier_number、handover；supplier_import |
| 分类 T015、T021 | 树、继承、Schema 和影响预览 | 已用或历史未知时保护 | 循环、同级名称、并发移动与版本 | Excel/CSV 预览再提交 | 拒绝审计与故障可见 | 自动 product_categories: tree_cycle、concurrent_create、disable_rejection、xlsx_preview；合成历史来源 |
| 品牌、SPU T016 | 品牌目录与 SPU 新建、编辑、审批 | SPU 停启，品牌引用要求有效 | 公司编码、SPU 版本 | 既有品牌，SPU 先独立审核；v3 新品牌随批独立审批 | 建档与审核分离 | 自动 products: defaults_and_dynamic、frozen_import；核对 products/router.py 与 imports.py |
| SKU T016、T023、T024 | 四模式、属性、合并预览与重定向 | MERGED 仅历史使用，UNKNOWN 阻断 | 编码、品牌内 MPN、末行冲突整批回滚 | 兼容旧版，v3 受控更新、警告草稿与独立审批 | 独立批准、拒绝原因、重放 | 自动 products: tracking_guard、last_sku_failure、excel_import、import_requires；sku_merge: unknown_and_stale、controlled_commit。真实合并仍受限，05 税率来源缺失阻断 |
| 标准描述、旧映射 T016、T022 | 中英文、版本、多个旧编号映射 | 历史描述不追随模板或 SKU，旧映射保留 | 模板发布后不可覆盖 | 旧映射独立接口，不等同正式迁移 | 发布权限、快照审计 | 自动 product_descriptions: template_lifecycle；products: legacy_many；合成原厂料号 |
| 单位 T029 | 公司内维护、同名提示、影响清单 | 有效分类或 SKU 引用阻止停用 | 规范化编码唯一、重放 | 独立 CSV 只新增 | 商品权限、停用审计 | 自动 unit_tax: unit_reference、fallback_and_unit、directory_import |
| 默认税率 T029 | 码值分离、默认继承、财务复核 | 受控收口和停用，存量不回写 | 已发布同编码区间排斥 | CSV 仅草稿，旧审核失效 | 独立权限、禁止自审、原因及版本审计 | 自动 unit_tax: tax_concurrency、tax_dates、tax_isolation、stale_rate、v2_tax；正式编码由财务确认 |
| 仓库 T017 | 五种类型、用途选项、虚拟在途 | 六类依赖阻断 | 仓库编码并发与版本冲突 | 02 已明确不适用，固定测试仓未作正式清单 | 公司隔离、审计和重放 | 自动 warehouses: type_matrix、concurrent_code、lifecycle_guard；合成依赖，未验证实际库存归仓 |
| 银行账户 T018–020 | 自有账户、默认收付、期初受控 | 禁用保护、历史密文可渲染 | 指纹与默认账户并发 | 02 已明确不适用 | 管理全号 MFA、商务投影、轮换审计 | 自动 bank_accounts: duplicate_number、opening_and_number；bank_account_security: rotation_snapshot、rotation_permissions |
| 价格与销售取价 T025–026 | 指导、渠道、可空限价、客户身份 | 替换保留旧版本和快照 | 有效期重叠拒绝 | 受控发布，无价格同步 | 产品负责人范围、受控身份缺失拒绝、自批例外审计 | 自动 pricing: publishing、scoped_low、customer_pricing、employee_disable；合成单据行，未接入正式报价 |

## T030 新增跨模块脚本

[测试文件](../apps/api/integration/test_p1_acceptance.py) 由 CI 的隔离 PostgreSQL 16 作业执行。按场景独立创建公司，场景内复用相同的真实数据库标识。

1. `test_dual_role_handover_preserves_contact_and_buyer`：客户增加供应商角色，保留主联系人。跨公司读取拒绝，客户交接重放一次，采购负责人和主体不变，核对唯一交接审计。
2. `test_import_then_tax_change_does_not_rewrite_sku`：导入两行、独立审批、重放提交，修改分类默认税率和跟踪模式，比较已有 SKU，核对单位停用冲突和引用清单。
3. `test_low_price_missing_identity_is_atomic`：授权产品负责人在已有最低限价下各缺一项受控身份，均拒绝且无价格快照。仅在合成身份齐全后验证范围内自批。未改变正式身份提供器。
4. `test_three_snapshots_survive_master_changes`：同一公司与 SKU 分别捕获描述、价格和银行快照，变更商品、客户渠道及银行账户。新取价采用渠道价，旧决策和描述逐项一致，停用后仍能读取原银行名称。三类快照各自独立，不创建单据或宣称三者已具有整单事务性。

## 回归与 P2 入口

- 按 [CI](../.github/workflows/ci.yml) 运行 lint、类型检查、前端与契约、API、密钥扫描、Compose、空库升级回滚再升级、Alembic 差异检查、全套集成、Seed、MinIO 及文件安全。并发与失败路径另见 idempotency: ten_concurrent、final_failure，audit: role_grant_rollback，products: last_sku_failure。主分支基线 304 项，新增 4 项跨模块场景，另补税率与导入专项回归。PR 与 Push 是同一组测试，数量不累加。
- 公司、授权、银行账户保留受控入口，仓库逐项确认，不要求批量导入。SKU 合并核对双方税率编码和数值，缺来源阻断，见 test_p1_tax_identity 和 test_missing_historical_tax_blocks_even_with_clear_facts。随每次提交重新跑受影响场景及完整回归。未消除的阻断项不能据技术检查放行。T011-02 浏览器 HTTPS 签名入口仍独立跟踪，容器内对象测试不替代浏览器验收。
- P2 需由真实单据版本提供申请人及出货负责人，读取受控客户身份和当前可用 SKU，保存三类原始快照引用。正式订单、信用、锁库与履约、真实交易提供器、仓库数量和切换数据均未在本轮实现或验收。不得从合成测试推定真实订单、合同、库存或打印已就绪。

## T030-06 / 07 验收步骤

- 下载 v3，template_version 填 3，operation 填 CREATE 或 UPDATE。无版本、v1、v2 仅新增。新增缺码按公司已有 SKU-八位流水最大值递增，预览不占号，并发碰撞须重新预览审批。new_brand_name 随冻结批次审核，跳过行不单独落品牌。
- UPDATE 以 sku_no 和 version_no 定位，仅允许 approved_name_cn、approved_name_en、spec_name、attributes、historical_aliases。空白沿用原值，属性 JSON 整体替换，别名分号分隔，审核后追加检索，不重写迁移事实。
- 分类 Schema 根级 recommended 列出建议属性键，沿父链合并。缺英文名称、缺建议属性或中英文名达到 180 字时，新增 SKU 仅存停用草稿，阻止直接启用及捕获正式描述。仅经补全、重新预览和独立审核后启用。已启用 SKU 拒绝带警告更新。
- 迁移 0025_import_draft 在存在待审草稿时拒绝降级。验证见 test_v3_review_draft_update_and_alias、test_recommended_and_length_warnings 和迁移往返。未建立正式英文合同。


## 人工签收记录

验收提交 `6d129c523f97ad92e517742640c1525218813f12`，唯一迁移 head 为 `0025_import_draft`。T030-01 至 07 全部 RESOLVED。人工批准合并 PR #32，合并后独立核对 main CI。

[PR](https://github.com/lisen1113/erp.yiheit.net/actions/runs/50835716728) 与 [Push](https://github.com/lisen1113/erp.yiheit.net/actions/runs/50835701116) 各通过 312 项，含 API 116、数据库集成 170、Seed 2、文件 4、前端 19、契约 1。四项跨模块场景均通过。签收范围限于 P1，T011-02 单独跟踪，未授权部署或 P2 编码。
