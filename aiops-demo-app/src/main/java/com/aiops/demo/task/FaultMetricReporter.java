package com.aiops.demo.task;

import com.aiops.demo.domain.FaultModeHolder;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.Random;

/**
 * 故障指标上报任务。
 *
 * <p>当 demo-app 处于故障模式时，主动把恶化的指标写入 monitor-service，
 * 使监控曲线真实反映故障，进而触发告警。这样整条链路里的数据是自洽的，
 * 而不是直接往告警接口塞假数据。
 *
 * <h3>强度如何生效</h3>
 * 故障强度 intensity ∈ [0,1] 按"从基线到故障峰值"的比例插值：
 * <pre>
 * 实际值 = 基线值 + (故障峰值 - 基线值) × 强度
 * </pre>
 * 例如连接池基线 35%、峰值 99%，强度 0.55 → 35 + (99-35)×0.55 ≈ 70%，
 * 强度 0.95 → 约 96%。强度越低越接近正常水平，这样"调低强度看不到告警"
 * 才是合理行为，而不是无论怎么调都触发。
 */
@Slf4j
@Component
public class FaultMetricReporter {

    /** demo-app 在 service_instance 表中的实例ID */
    private static final long INSTANCE_ID = 1L;

    private final RestTemplate restTemplate = new RestTemplate();
    private final Random random = new Random();

    @Value("${aiops.monitor.url:http://127.0.0.1:8083}")
    private String monitorUrl;

    /** 各指标的正常基线，用于按强度插值。与 monitor 的采集基线保持一致。 */
    private static final double BASELINE_CPU = 42.0;
    private static final double BASELINE_MEM = 58.0;
    private static final double BASELINE_CONN_POOL = 35.0;
    private static final double BASELINE_THREAD_POOL = 30.0;
    private static final double BASELINE_RT = 120.0;
    private static final double BASELINE_DISK = 45.0;

    /**
     * 每次采集周期（与 monitor 的 30 秒对齐）上报一次故障指标。
     */
    @Scheduled(fixedRate = 30_000, initialDelay = 8_000)
    public void report() {
        String mode = FaultModeHolder.get();
        if (mode == null || "none".equals(mode)) {
            return;
        }
        double intensity = FaultModeHolder.intensity();
        try {
            switch (mode) {
                case "cpu" -> writePoint("cpu_usage",
                        ramp(BASELINE_CPU, 99.0, intensity, true), "%");
                case "memory" -> writePoint("mem_usage",
                        ramp(BASELINE_MEM, 99.0, intensity, true), "%");
                case "connection_pool" -> {
                    writePoint("conn_pool_usage",
                            ramp(BASELINE_CONN_POOL, 99.0, intensity, true), "%");
                    // 连接池耗尽一定伴随响应变慢，两个指标一起恶化才自洽
                    writePoint("rt_p95",
                            ramp(BASELINE_RT, 2800.0, intensity, false), "ms");
                }
                case "network" -> writePoint("rt_p95",
                        ramp(BASELINE_RT, 3500.0, intensity, false), "ms");
                case "thread_pool" -> writePoint("thread_pool_usage",
                        ramp(BASELINE_THREAD_POOL, 99.0, intensity, true), "%");
                case "disk" -> writePoint("disk_usage",
                        ramp(BASELINE_DISK, 99.0, intensity, true), "%");
                default -> {
                    // 未知模式不上报
                }
            }
            log.info("已上报故障指标，模式={} 强度={}", mode, intensity);
        } catch (Exception e) {
            log.warn("上报故障指标失败：{}", e.getMessage());
        }
    }

    /**
     * 按强度在基线与峰值之间插值，并叠加小幅噪声，避免曲线像直线一样假。
     *
     * @param percentLike 是否为百分比类指标（0~100）。
     *                    响应时间 rt_p95 单位是毫秒，不能按 100 截断，
     *                    否则网络延迟永远到不了 2000ms 阈值，告警不会触发。
     */
    private double ramp(double baseline, double peak, double intensity, boolean percentLike) {
        double clamped = Math.max(0, Math.min(1, intensity));
        double value = baseline + (peak - baseline) * clamped;
        // 噪声幅度随强度增大，低强度时曲线仍像正常波动
        double noise = (random.nextDouble() - 0.5) * 2.0 * (1.5 + 2.0 * clamped);
        double v = value + noise;
        if (percentLike) {
            return Math.max(0.5, Math.min(99.9, v));
        }
        return Math.max(0.0, v);
    }

    private void writePoint(String metricName, double value, String unit) {
        double rounded = BigDecimal.valueOf(value).setScale(2, RoundingMode.HALF_UP).doubleValue();
        String url = monitorUrl + "/metrics/" + INSTANCE_ID + "/point"
                + "?metricName=" + metricName
                + "&value=" + rounded
                + "&unit=" + unit;
        restTemplate.postForEntity(url, null, String.class);
    }
}
