package com.aiops.monitor.mapper;

import com.aiops.monitor.entity.Metric;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;

/**
 * 指标 Mapper。
 */
@Mapper
public interface MetricMapper extends BaseMapper<Metric> {

    /**
     * 查询指标时序。
     */
    @Select("""
            SELECT ts, value
              FROM metric
             WHERE instance_id = #{instanceId}
               AND metric_name = #{metricName}
               AND ts >= #{from}
             ORDER BY ts
            """)
    List<Map<String, Object>> selectSeries(@Param("instanceId") Long instanceId,
                                           @Param("metricName") String metricName,
                                           @Param("from") LocalDateTime from);

    /**
     * 查询实例最新一批指标快照：每个 metric_name 取最后一条。
     */
    @Select("""
            SELECT m.metric_name, m.value, m.unit, m.ts
              FROM metric m
              JOIN (
                    SELECT metric_name, MAX(ts) AS max_ts
                      FROM metric
                     WHERE instance_id = #{instanceId}
                     GROUP BY metric_name
                   ) t
                ON t.metric_name = m.metric_name AND t.max_ts = m.ts
             WHERE m.instance_id = #{instanceId}
            """)
    List<Map<String, Object>> selectLatest(@Param("instanceId") Long instanceId);

    /**
     * 查询时间窗内各指标的最大值，供阈值判定使用。
     *
     * <p>为什么不用 selectLatest：指标有两个写入源——monitor 的周期采集（平滑基线）
     * 与 demo-app 的故障上报（恶化值）。两者周期接近，MAX(ts) 往往取到采集值，
     * 会把故障值覆盖掉，导致「明明故障了却不告警」。
     *
     * <p>真实监控系统判定告警时看的是「窗口内是否出现过越线」，而非"此刻单点值"，
     * 因此这里取窗口内最大值，语义更正确，也避免两个写入源的相互覆盖。
     */
    @Select("""
            SELECT metric_name, MAX(value) AS value, MAX(ts) AS ts
              FROM metric
             WHERE instance_id = #{instanceId}
               AND ts >= #{from}
             GROUP BY metric_name
            """)
    List<Map<String, Object>> selectMaxSince(@Param("instanceId") Long instanceId,
                                             @Param("from") LocalDateTime from);

    /**
     * 清理过期指标（定时任务用），保留最近 N 天，防止表无限膨胀。
     */
    @org.apache.ibatis.annotations.Delete("DELETE FROM metric WHERE ts < #{before}")
    int deleteBefore(@Param("before") LocalDateTime before);
}
