-- 清空告警与工单相关数据，便于演示时辨识新产生的数据
-- 保留：用户/角色、服务实例、知识模板（这些是系统基础数据）
SET FOREIGN_KEY_CHECKS = 0;

TRUNCATE TABLE alert;            -- 原始告警
TRUNCATE TABLE alert_event;      -- 聚合事件
TRUNCATE TABLE ticket;           -- 工单
TRUNCATE TABLE ticket_log;       -- 工单流转日志
TRUNCATE TABLE fault_report;     -- 故障报告
TRUNCATE TABLE agent_trace;      -- Agent 分析轨迹

SET FOREIGN_KEY_CHECKS = 1;

SELECT 'alert' AS tbl, COUNT(*) AS cnt FROM alert
UNION ALL SELECT 'alert_event', COUNT(*) FROM alert_event
UNION ALL SELECT 'ticket', COUNT(*) FROM ticket
UNION ALL SELECT 'ticket_log', COUNT(*) FROM ticket_log
UNION ALL SELECT 'fault_report', COUNT(*) FROM fault_report
UNION ALL SELECT 'agent_trace', COUNT(*) FROM agent_trace
UNION ALL SELECT 'knowledge_template(保留)', COUNT(*) FROM knowledge_template
UNION ALL SELECT 'sys_user(保留)', COUNT(*) FROM sys_user;
