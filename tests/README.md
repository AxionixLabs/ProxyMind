# 客户端测试

从仓库根目录运行 `python -m pytest`。仓库使用 importlib 导入测试，避免 `tests/pty`
覆盖 Python 标准库的同名模块。验证品牌变更时，`tests/distribution/test_product_identity.py`
在隔离目录使用临时名称，检查源码入口、CLI、协议身份、安装器和平台包。
`tests/fixtures/public_identifiers.py` 集中记录跨测试使用的已发布命令、配置键和文件名。
这些期望值独立于生产代码，避免两边同时漂移时测试仍通过。

测试集使用 pytest 作为执行内核，目录按 `ARCHITECTURE.md` 中的稳定责任所有者组织，marker
只表达跨目录的风险门禁或环境要求。本文是测试归属、测试设施和执行方式的唯一长期说明。

## 归属规则

1. 单一生产责任的测试镜像到对应顶层包和最近的稳定职责目录。
2. 同一顶层包内的跨层用例归到拥有该生命周期的 application 或 harness。
3. 必须组合两个以上顶层所有者才能表达主要事实的测试归入 `integration/`。
4. 根组合和资源 owner 归入 `composition/`，构建与发布布局归入 `distribution/`。
5. 人工连接真实服务、设备或账号的脚本归入 `manual/`，且文件名不以 `test_` 开头。
6. `test_package_architecture.py` 是稳定的根级架构审计入口，不移动、不删除。
7. 客户端测试不直接验证独立 `backend/` 服务包，但保留客户端禁止依赖 backend 的边界审计。

目录不用于表达 unit、integration、slow 或平台属性。新增 marker 前必须先有维护者实际使用的
测试选择命令。

责任目录迁移已经完成。`tests/` 根目录只保留全树配置、本文和稳定架构审计入口；测试分别归入
`agent/`、`protocol/`、`frontends/`、`infrastructure/`、`observability/`、`distribution/`、
`composition/` 与 `integration/`。测试设施归入 `scenarios/`、`fakes/`、`pty/`、`fixtures/`，
人工联调入口归入 `manual/`。不得为了清空目录把跨层测试随意塞入单一生产责任目录。

| 目录              | 主要责任                                                                        |
|-------------------|---------------------------------------------------------------------------------|
| `agent/`          | domain、application、harness、stores、capabilities 与 adapters                  |
| `protocol/`       | schema、transport 与独立 client 契约                                            |
| `frontends/`      | CLI、MCP、subscription、terminal、TUI 及输出边界                                |
| `infrastructure/` | config、hooks、MCP、persistence、platform、services、sidecars、skills 与 update |
| `observability/`  | 运行报告、结构化观察与记录边界                                                  |
| `distribution/`   | build、npm 与发布布局                                                           |
| `composition/`    | 根组合入口和进程资源所有权                                                      |
| `integration/`    | 必须组合两个以上顶层所有者才能成立的客户端用例                                  |
| `architecture/`   | 从根稳定入口拆出的专题源码与依赖审计                                            |

## 测试设施

- `scenarios/turns.py`：Turn 场景、确定性组合选择和 Runtime 稳定不变量；
- `scenarios/frames.py`：逻辑 frame 事实与跨帧原子性断言；
- `fakes/runtime_chat.py`：不可变故障计划、正式命令端口和请求/事件事实记录；
- `pty/`：跨平台 PTY、终端输入和渲染验收设施；
- `fixtures/`：无行为的正式协议、配置和展示输入；
- `frontends/tui/rendering/frame_scenarios.py`：TUI frame 输入构造、同步等待与可见事实读取；
- `architecture/source_inventory.py`：架构审计专用的源码清单和进程内 AST 缓存。
- `infrastructure/mcp/oauth_fixture.py`：进程内 OAuth/MCP HTTP 服务，用于固定依赖的注册、
  回调、认证恢复和刷新契约测试；不连接真实账号。`test_oauth_sdk_*.py` 同时记录 SDK
  能力与接入限制，依赖升级时必须复核；测试中重现的 SDK 限制不是生产行为要求。
- `infrastructure/mcp/test_oauth_credentials.py` 与 `test_oauth_credential_processes.py`：
  凭据持久化、版本冲突、跨进程互斥、取消及故障恢复；自动化测试只注入内存或测试专用
  共享后端。`infrastructure/platform/test_credential_vault.py` 验证系统后端边界和错误脱敏。

公共 helper 只在至少三个测试模块共享稳定概念，或重复已经造成契约不一致时提取。fake 只实现
它声明的端口，不能复制生产状态机来计算期望结果。禁止新增 `support/`、`utils/`、`common/`
等通用收纳模块；仓库路径通过根 `conftest.py` 的 pytest fixture 显式注入。

Turn 场景使用调用方提供的固定 seed，并在失败信息中输出 seed 与完整 trace。Runtime trace 包含
Turn/epoch、事件序号、cursor、输入 owner、lease、终态和执行门状态；Fake Server trace 包含命令
请求身份、Turn、事件序号、输入 owner 和工具结果状态。Fake Server 不创建后台 task、socket 或
进程；PTY 资源由 context manager 关闭。场景与 Fake 使用 event 或零延迟让步同步，真实 PTY、
sidecar 和终端时序可以保留带明确截止时间的轮询。

OAuth CLI 的完整用例由 `integration/test_mcp_oauth_cli.py` 和
`test_mcp_oauth_concurrency.py` 组合生产入口、授权适配器和凭据存储验证。
`infrastructure/mcp/test_oauth_adapter.py` 与 `test_oauth_callback.py` 使用可控 HTTP 服务
和真实本机 TCP 回调覆盖发现、注册、PKCE、范围、拒绝、取消及资源清理。
共享 `oauth_browser.py` 模拟浏览器重定向；`fakes/mcp_credentials.py` 提供可注入失败的
系统凭据库替身。浏览器启动的平台分支使用 mock；这些自动测试不代表真实账号验收。

运行时 OAuth 由 `infrastructure/mcp/test_oauth_runtime.py`、
`integration/test_mcp_oauth_runtime.py` 组合真实存储、生产连接 owner、SDK 会话和可控
HTTP 边界验证。`oauth_runtime_fixture.py` 维护服务端令牌轮换及工具调用事实；跨进程
刷新与消费后崩溃在 `test_oauth_credential_processes.py` 中使用独立 spawn 进程验证。
测试覆盖取消后的轮换提交、退出竞争、旧 401 的版本保护及无重放失败；真实账户验收
单独执行，不能以可控服务结果替代。

## 结构守护

`test_package_architecture.py` 保留全仓入口与基础依赖方向，`architecture/` 承载 Agent、基础设施、
前端和组合根的专题审计。两者共享同一源码清单与 AST 缓存，并共同审计以下测试架构边界：

- `tests/` 根目录只允许 `conftest.py`、`README.md` 和稳定架构审计入口；
- 不允许新增 `support/`、`utils/`、`common/` 等通用测试包；
- 客户端测试不得直接导入独立 `backend` 服务实现；
- 可迁移测试不得通过 `Path(__file__).parents[...]` 推导仓库根。

这些规则属于发布收口边界。普通业务迭代只运行受影响目录；目录、依赖方向或发布门禁变化时才
运行完整架构审计。

## 运行方式

先激活仓库虚拟环境，再运行最小受影响集合：

```shell
python -m pytest <targets> -q
python -m pytest tests/agent -q
python -m pytest tests/protocol -q
python -m pytest tests/infrastructure -q
python -m pytest tests/distribution -q
python -m pytest tests/frontends -m "not pty_acceptance" -q
python -m pytest tests/integration -m "not pty_acceptance" -q
python -m pytest --collect-only -q
python -m pytest -m runtime_p0 -q
python -m pytest tests/test_package_architecture.py tests/architecture -q
```

真实 PTY 或 ConPTY 使用 `-m pty_acceptance`，故障注入使用 `-m runtime_fault`，逻辑帧使用
`-m runtime_frame`，固定 seed 的状态长序列使用 `-m runtime_stateful`。平台测试必须在对应平台
执行，缺少平台不能视为该门禁通过。

`python -m tests.manual.mcp_credential_storage` 在当前机器的系统凭据库中使用临时命名空间
和合成令牌，验证独立进程恢复、大记录分片、绝对过期时间与删除；执行后清理本次记录。
此项只验收本地存储，不连接真实 OAuth 账户，也不代替浏览器登录和工具调用验收。

源码使用 `python -m tests.manual.mcp_oauth_entry --report <STATE_ROOT>/reports/<NAME>.json
--command <ABSOLUTE_PYTHON> <ABSOLUTE_MAIN_PY>` 检查。该脚本从隔离目录调用指定入口，
验证真实凭据库恢复、过期状态和 logout，并清理合成凭据；报告不保存原始终端输出。
未来验证安装入口时显式选择 `--entry-kind installed`；完整步骤与真实账户记录模板见
`docs/mcp-oauth-acceptance.md`。

Sandbox 父终端隔离验收使用以下命令；`importlib` 模式避免 `tests/pty` 遮蔽 POSIX 标准库
`pty`。测试包含恢复终端继承的对照场景，必须能访问当前平台的控制终端，不能在禁止访问
`/dev/tty` 的外层沙箱内作为通过证据。

```shell
python -m pytest tests/integration/test_sandbox_console.py --import-mode=importlib -q
```

## 本地分层验证

本地执行使用 `tests/integration/test_native_kernel.py` 和真实内核验证。使用仓库虚拟环境并按维护者指南安装 SDK 和原生程序。
下列检查互相补充，不能用纯模拟测试代替实机进程验收。

| 能力 | 验收入口 |
|---|---|
| 模型映射、技能索引、追加输入、中断、宿主工具和授权 | `tests/integration/test_native_kernel.py` |
| 真实 MCP 进程、Shell 输出、续聊、手动压缩及删除 | `tests/integration/test_native_kernel.py::test_installed_runtime_mcp_resume_compact_delete` |
| 会话恢复、未知回执与执行门禁 | `tests/agent/stores/runs/test_agent_run_store.py`、`tests/integration/test_turn_fault_injection.py` |
| 只读审查、任务队列和重启 | `tests/agent/harness/execution/test_review_runner.py`、`tests/agent/harness/sessions/test_review_run_lifecycle.py` |
| 子任务投递 | `tests/agent/harness/agents/test_subagent_delivery.py` |

仓库不配置自动化测试 CI。维护者按改动风险在本地执行以下层级，责任目录与执行属性保持正交：

| 层级       | 选择                                                     | 执行时机                 | 职责                       |
|------------|----------------------------------------------------------|--------------------------|----------------------------|
| 定向验证   | 受影响的测试文件或责任目录                               | 每次相关修改             | 最短反馈并定位责任所有者   |
| 快速全量   | `-m "not pty_acceptance"`                                | 阶段收口和发布前         | 排除真实终端的客户端回归   |
| Runtime P0 | `-m runtime_p0`                                          | Runtime 相关修改和发布前 | 核心风险独立复核           |
| 平台验收   | 对应平台的 `infrastructure/platform` 与 `pty_acceptance` | 平台边界修改和发布前     | 平台 adapter 和真实终端    |
| 完整回归   | 完整测试树                                               | 测试架构阶段和发布收口   | 全面回归并复核最慢测试     |
| 静态收口   | 架构审计、compileall、差异检查                           | 测试架构阶段和发布收口   | 验证目录、依赖和源码完整性 |

`runtime_p0` 与快速全量有意重叠，因为前者是可单独要求的风险集合。平台验收必须在对应系统上
手动执行并记录结果，其他平台的 skip 不能替代该结论。源码仓不包含 macOS sandbox 可执行产物；
对应的 sidecar 集成测试只在本地提供 `MIND_SANDBOX_SERVER` 时成立。当前不启用 pytest-xdist：
进程环境、固定端口和跨进程资产尚未完成并行隔离证明。

## 核心风险证据

以下 node id 是各风险的最小稳定证据，可直接传给 `python -m pytest <node-id> -q`。扩展证据只在
跨层故障或真实终端能提供快速测试无法证明的事实时保留；没有独立价值的风险不机械增加 PTY 用例。

| 风险                        | 快速证据                                                                                                              | 扩展证据                                                                                                                      |
|-----------------------------|-----------------------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------|
| Session、Run、Turn 身份隔离 | `tests/agent/application/turns/test_execution_context.py::test_root_agent_and_turn_context_share_session_identity`    | `tests/integration/test_turn_fault_injection.py::test_fake_sse_duplicate_gap_and_late_event_feed_same_oracle`                 |
| 幂等键和请求身份            | `tests/agent/adapters/protocol/test_stream_effects.py::test_delivery_retries_unknown_ack_with_same_request_id`        | `tests/integration/test_turn_fault_injection.py::test_committed_steer_response_loss_reconciles_without_resubmit`              |
| 权威终态和输入门            | `tests/agent/application/turns/test_stream_turn_outcome.py::test_outcome_marks_stream_without_terminal_as_incomplete` | `tests/integration/test_turn_fault_injection.py::test_production_interrupt_matrix_preserves_gate_and_input_ownership`         |
| 工具副作用恰好一次          | `tests/agent/stores/effects/test_durable_local_effects.py::test_effect_journal_never_replays_uncertain_manual_effect` | `tests/frontends/tui/acceptance/test_pty_tui_rendering.py::test_tool_approval_effect_and_shell_states_converge_in_place`      |
| 审批裁决归属和过期          | `tests/agent/domain/approvals/test_approval_domain_contract.py::test_amendment_must_match_the_action_fingerprint`     | `tests/frontends/tui/acceptance/test_pty_tui_interaction.py::test_approval_key_matrix_is_modal_and_exactly_once`              |
| 旧事件与终端展示 | `tests/integration/test_turn_fault_injection.py` | `tests/frontends/tui/acceptance/test_pty_tui_rendering.py` |
| 资源关闭                    | `tests/agent/harness/execution/test_execution_resources.py::test_execution_resources_close_owned_runtime_resources`   | `tests/frontends/tui/acceptance/test_pty_tui_rendering.py::test_terminal_modes_restore_after_render_failure`                  |
| TUI frame 原子性            | `tests/frontends/tui/runtime/test_tui_frame_contract.py::test_typed_event_trace_satisfies_frame_contract`             | `tests/frontends/tui/acceptance/test_pty_tui_rendering.py::test_dynamic_layout_regions_do_not_overlap`                        |
| 严格 wire 契约              | `tests/protocol/schema/test_stream_event_protocol.py::test_stream_event_rejects_removed_fields`                       | `tests/protocol/client/test_tool_requests.py::test_tool_result_rejects_noncanonical_envelopes`                                |

## 覆盖率与变异评估

覆盖率用于发现未执行分支，不作为脱离风险的总百分比门槛。风险审阅时使用 `pytest-cov` 对
`agent`、`protocol`、`frontends`、`infrastructure`、`observability`、`metadata` 统计 branch
coverage；结果只服务于本次本地审阅，不要求上传或长期保留。命令如下：

```shell
python -m pytest -q --cov=agent --cov=protocol --cov=frontends --cov=infrastructure --cov=observability --cov=metadata --cov-branch --cov-report=term-missing
```

风险覆盖按上一节的 node id 和 `runtime_p0`、`runtime_fault`、`runtime_frame`、`runtime_stateful`
证据判断，不把 marker 数量折算为百分比。定向 mutation 只考虑
`protocol/schema/stream_events.py`、`agent/adapters/protocol/items.py`、
`agent/domain/approvals/rules.py` 和 `agent/stores/effects/journal.py`。mutation 工具暂不进入默认依赖
或日常验证；先审阅 branch gap，再以单模块试点验证 survivor 是否对应真实风险缺口。

## 确定性与隔离

`tests/architecture/test_test_quality.py` 审计自动化测试不直接写 `os.environ`、不使用无 seed 的模块级
随机、不引入 retry 或 quarantine marker、不直接调用公网入口，并要求 `scenarios/`、`fakes/`
只用 event 或零延迟让步同步。需要验证环境 adapter 的用例只允许使用 pytest `monkeypatch` 做可恢复
修改；启动本地服务必须绑定动态端口并由创建方关闭。

只验证 mock 调用并非自动判定为低价值：当调用对象是正式 port、终端写入或“不得发生的副作用”时，
调用事实就是稳定结果；否则必须补充返回值、状态、结构化事件或正式投影断言。跨 schema、adapter、
fake 重复出现的 wire 字典仅在内容完全相同且共享不会掩盖未知字段时提取；不同边界的独立严格向量
继续留在各自 owner。

## 测试变更评审

新增或重构测试时，在 PR 描述或评审记录中填写以下最小模板；不适用项写明原因，不新增独立模板
文档：

```text
责任所有者：<生产包和最近稳定职责>
主要不变量：<本测试唯一的主要失败原因>
验证深度：<规则/契约 | 组件/生命周期 | adapter 集成 | 客户端验收>
核心成功路径：<node id 或不适用原因>
关键失败路径：<node id 或不适用原因>
替身边界：<正式 port/fake/transport；说明为何不复制生产决策>
确定性来源：<clock/event/固定 seed/有界平台等待>
资源关闭：<task/socket/process/PTY/sidecar/临时文件的 owner>
最小命令：python -m pytest <targets> -q
重复处置：<替代的旧用例、保留重复的独立价值或不适用>
```

评审同时检查：

- 主要断言是否属于唯一责任所有者和同一稳定不变量；
- 是否覆盖核心成功路径和关键失败路径，而不是只验证 mock 调用；
- 外部字典是否先经过正式边界校验，未知字段是否明确失败；
- clock、transport、路径和进程能力是否从边界注入；
- task、socket、进程、PTY、sidecar 和临时资源是否由创建方完整关闭；
- 失败信息是否包含必要的身份、序号、阶段、seed 和观察事实；
- 是否可以通过稳定的最小 pytest 命令独立运行；
- 超过约 1500 行时是否仍只覆盖一个状态机或不变量矩阵，并在模块顶部说明保持整体的原因。

## 季度健康检查

每季度从主分支执行以下检查，结论进入正常 issue 或评审记录，不把数量快照追加到本文：

```shell
python -m pytest -q --durations=50 -rs
python -m pytest --collect-only -q
python -m pytest -m pty_acceptance --collect-only -q
python -m pytest -m runtime_p0 --collect-only -q
python -m pytest -m runtime_fault --collect-only -q
python -m pytest -m runtime_frame --collect-only -q
python -m pytest -m runtime_stateful --collect-only -q
python -m pytest tests/test_package_architecture.py tests/architecture -q
```

检查最近一个季度的本地回归记录和 skip reason：重复失败必须分配责任 owner 并修复同步、隔离或
生命周期，不能增加 rerun 或长期 quarantine。复核最慢 50 项是否仍提供快速层无法替代的证据；检查
最大测试模块，超过约 1500 行且混合多个稳定职责时按 owner 拆分。marker 数量发生变化时，同一提交
必须更新 `pytest.ini`、实际选择命令和本文；目录职责变化时先更新 `ARCHITECTURE.md`
中的架构事实，再同步本文及架构审计。协议字段和端点仍只以正式 schema/client 契约为准，本文不复制。
