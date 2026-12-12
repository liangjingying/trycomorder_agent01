# After Sales Skill

- Skill：`after_sales`
- 版本：`1.0.0`
- 入口：`app.services.planner:create_after_sales_plan`
- 权限：`customer_service` 或 `office`

## 执行范围

查询订单与当前有效政策，由服务端规则判断退货资格；高风险预约必须经过人工确认；生成包含订单事实、政策引用和预约回执的售后周报，并由独立 Verifier 验收。

执行计划以注册表中的 `manifest.plan` 为准。订单与政策读取并行，资格校验在两者汇合后执行，写操作串行。预约禁止自动重试，后续失败时使用 `cancel_return_appointment` 补偿。

## 安全边界

模型只能提交计划字段，不能修改工具白名单、输入输出 Schema、补偿动作或权限。注册版本内容发生变化时必须发布新版本；已禁用或校验和不一致的 Skill 不得执行。

## 参考资料与回归

- `references/verification.md`
- `backend/tests/test_stage_six.py`
- `backend/tests/test_after_sales.py`
- `backend/tests/test_saga.py`
