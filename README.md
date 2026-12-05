# 文物修复保护档案系统

文物修复师、检测分析师和保护规划师共同管理可移动文物的检测评估、修复方案和预防性保护记录，核验修复效果后按年度汇总保护成果报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/InsuranceReconcileView.vue  保险核对与缺保恢复
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py    通用查询/导出/登记/动作接口
│   ├── app/routers/reconcile.py   保险核对、补保回执、正式延期接口
│   ├── app/services/<key>.py      每个模块独立领域逻辑
│   ├── app/services/reconciliation.py  保险核对领域服务
│   ├── app/services/base.py       共享服务骨架
│   ├── app/store.py               SQLite 数据仓库与单事务多表写入
│   └── tests/                     保险核对回归测试
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 文物登记 | `artifact_register` | 藏品档案 | 藏品编号、藏品名称、年代 |
| 病害评估 | `damage_assess` | 评估记录 | 关联藏品、病害类型、病害程度 |
| 材料分析 | `material_analysis` | 分析报告 | 分析样品、分析方法、成分结果 |
| 修复方案 | `restore_plan` | 方案文档 | 关联藏品、修复目标、修复工艺 |
| 修复实施 | `restore_process` | 实施记录 | 关联方案、操作步骤、使用材料 |
| 修复验收 | `restore_accept` | 验收记录 | 关联方案、验收项目、验收标准 |
| 环境监控 | `env_monitor` | 环境记录 | 监测区域、温度、湿度 |
| 虫霉防治 | `pest_control` | 防治记录 | 监测区域、虫害种类、霉变程度 |
| 展览筹划 | `exhibit_plan` | 展览项目 | 展览名称、展览主题、借展文物 |
| 外借管理 | `loan_out` | 借展档案 | 藏品编号、借用单位、借展项目 |
| 运输记录 | `transport_record` | 运输档案 | 运输任务、文物清单、运输方式 |
| 保险管理 | `insurance_policy` | 保单档案 | 关联文物、保险公司、保险金额 |
| 数字化项目 | `digitize_project` | 采集任务 | 关联藏品、采集方式、分辨率 |
| 技艺培训 | `skill_training` | 培训记录 | 培训主题、培训对象、培训讲师 |
| 学术成果 | `research_pub` | 研究成果 | 成果标题、研究领域、作者 |
| 年度报告 | `annual_report` | 保护年报 | 报告年份、保护项目、完成数量 |
| 设备校准 | `equipment_calib` | 计量档案 | 设备名称、设备型号、校准参数 |
| 标准管理 | `standard_reg` | 标准文献 | 标准编号、标准名称、发布机构 |

## 保险核对与缺保恢复

青铜鼎借出末三天缺保时，先在「保险核对」页（`/insurance-reconcile`）出缺保核对单：

- 缺保期间外借仍可继续整理、登记交接材料；正式借出与正式延期只在实际承保期限内办成。
- 新旧承保公司签返件按「回执编号」登记；同一回执重投只累加重投次数，按原缺口核销，不重复计费。
- 同一缺口只采用一份有效依据、形成一份有效费用确认；已随交接材料发出的承诺优先，
  另一份标记为「未采用-重复覆盖」并作废其费用。
- 采用依据与费用在 SQLite 单事务内校验，库房并发提交新旧签返件不会出现双份有效扣费。
- 原借出回执追加延期资料后，`原始保险区间` 与两次 `原交接时间` 保持不变、仍可查询。

主要接口：

```text
GET  /api/reconcile/overview
GET  /api/reconcile/cases
GET  /api/reconcile/cases/{id}                 # 含缺保核对单、回执、费用、final、后续状态
POST /api/reconcile/cases/{id}/receipts        # 接收签返件（按回执编号幂等）
POST /api/reconcile/cases/{id}/adopt           # 显式采用唯一有效依据
POST /api/reconcile/cases/{id}/finalize        # 结束保险核对，确定盖章险期与唯一正式费用
GET  /api/reconcile/loan-receipts/{id}         # 原借出凭据（原始保险区间、原交接时间）
POST /api/reconcile/loan-receipts/{id}/handover-materials   # 缺保期间继续收材料
POST /api/reconcile/loan-receipts/{id}/formal-extension     # 正式延期，查出采用依据
```

回归测试：

```bash
cd backend && .venv/bin/python -m unittest discover -s tests
```

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
