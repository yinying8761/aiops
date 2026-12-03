package com.aiops.monitor.task;

import com.aiops.monitor.mapper.MetricMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

import java.math.BigDecimal;
import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * 指标阈值判定任务：把「指标越线」转换成「告警上报」。
 *
 * <h3>为什么需要它</h3>
 * 监控系统采集指标只是第一步；真实运维链路里必须有一步「判定」——
 * 当指标超过阈值时生成告警，再交给告警服务做指纹聚合与分级。
 * 缺少这一步，指标再怎么恶化也不会产生任何告警，
 * 演示时表现为"注入故障后告警中心一直没反应"。
 *
 * <h3>为什么越线期间要持续上报</h3>
 * 告警服务采用「指纹聚合 + 计数触发」：同一指纹在同一 5 分钟窗口内累加计数，
 * 计数达到 2 才创建聚合事件并触发 Agent 分析。若只在越线的一瞬间上报一次，
 * 计数永远停在 1，聚合事件不会产生——演示时会表现为"指标明明爆了却没有告警"。
 *
 * <p>因此这里采用「越线持续上报」：只要仍处于越线状态，每个采集周期都上报一条，
 * 第二周期即满足触发条件。重复告警由告警侧的指纹聚合合并计数，
 * 不会产生多个事件，也不会重复触发分析——这正是本系统的去重算法要解决的问题。
 */
@Slf4j
@Component
public class MetricThresholdTask {

    /** 指标名 → 告警类型（与告警服务的规则表对应） */
    private static final Map<String, String> METRIC_TO_ALERT_TYPE = Map.of(
            "cpu_usage", "cpu",
            "mem_usage", "memory",
            "disk_usage", "disk",
            "conn_pool_usage", "connection_pool",
            "thread_pool_usage", "thread_pool",
            "rt_p95", "network");

    /** 各告警类型的阈值，与 alert-service 的 application.yml 规则保持一致 */
    private static final Map<String, Double> THRESHOLDS = Map.of(
            "cpu", 95.0,
            "memory", 95.0,
            "disk", 90.0,
            "connection_pool", 90.0,
            "thread_pool", 90.0,
            "network", 2000.0);

    /** 被监控的核心实例（demo-order-service） */
    private static final long INSTANCE_ID = 1L;

    /** 上一轮各指标的越线状态，用于边沿触发 */
    private final Map<String, Boolean> lastBreached = new HashMap<>();

    private final RestTemplate restTemplate = new RestTemplate();
    private final MetricMapper metricMapper;

    @Value("${aiops.alert.url:http://127.0.0.1:8082}")
    private String alertUrl;

    /** 内部调用令牌，与网关→服务身份边界一致；未配置时不带该头 */
    @Value("${aiops.internal.token:}")
    private String internalToken;

    public MetricThresholdTask(MetricMapper metricMapper) {
        this.metricMapper = metricMapper;
    }

    /**
     * 每个采集周期结束后（延后 10 秒，确保本周期指标已落库）做一次阈值判定。
     *
     * <p>判定取「最近 90 秒窗口内的最大值」而非"此刻单点值"：
     * 指标由监控采集与故障上报两个源交替写入，单点值可能取到被平滑过的基线，
     * 从而掩盖真实的越线；取窗口最大值才能稳定反映"这段窗口内是否发生过异常"。
     */
    @Scheduled(fixedRate = 30_000, initialDelay = 20_000)
    public void check() {
        try {
            List<Map<String, Object>> rows = metricMapper.selectMaxSince(
                    INSTANCE_ID, LocalDateTime.now().minusSeconds(90));
            if (rows == null || rows.isEmpty()) {
                return;
            }
            Map<String, Double> metrics = new HashMap<>();
            for (Map<String, Object> row : rows) {
                Object name = row.get("metric_name");
                Object value = row.get("value");
                if (name == null || value == null) {
                    continue;
                }
                metrics.put(String.valueOf(name),
                        new BigDecimal(String.valueOf(value)).doubleValue());
            }
            for (Map.Entry<String, String> e : METRIC_TO_ALERT_TYPE.entrySet()) {
                String metricName = e.getKey();
                String alertType = e.getValue();
                Double value = metrics.get(metricName);
                if (value == null) {
                    continue;
                }
                double threshold = THRESHOLDS.getOrDefault(alertType, 90.0);
                boolean breached = value >= threshold;
                boolean wasBreached = lastBreached.getOrDefault(metricName, false);
                lastBreached.put(metricName, breached);

                // 越线期间每个周期都上报：告警侧靠指纹聚合去重，
                // 第二次上报即达到触发阈值，从而创建聚合事件并启动分析。
                if (breached) {
                    ingest(alertType, metricName, value, threshold, !wasBreached);
                }
            }
        } catch (Exception ex) {
            log.warn("指标阈值判定失败：{}", ex.getMessage());
        }
    }

    private void ingest(String alertType, String metricName, double value,
                        double threshold, boolean firstTime) {
        try {
            Map<String, Object> body = new HashMap<>();
            body.put("instanceId", INSTANCE_ID);
            body.put("alertType", alertType);
            body.put("content", String.format(
                    "%s 超过阈值：%s=%.2f（阈值 %.0f）", metricName, metricName, value, threshold));
            body.put("metricValue", value);

            Map<String, String> headers = new HashMap<>();
            if (internalToken != null && !internalToken.isBlank()) {
                headers.put("X-Gateway-Token", internalToken);
            }
            restTemplate.postForEntity(alertUrl + "/alerts", body, String.class);
            log.info("指标越线已上报告警 type={} {}={} 阈值={} 首报={}",
                    alertType, metricName, value, threshold, firstTime);
        } catch (Exception ex) {
            log.warn("上报告警失败 type={}：{}", alertType, ex.getMessage());
        }
    }
}
