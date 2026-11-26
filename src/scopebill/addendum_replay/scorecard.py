"""两套评分校准的受控回放与本班选版。

原评分对全场使用一套向实绩先验收缩的校准；新评分按作业区各自校准。
选版只依据回放窗口内、回放截止前已确认成熟的二元实绩，截止后才确认的
实绩已在分窗阶段隔离，不进入此处任何统计，防止标签泄漏。
"""

from collections import defaultdict

from .contracts import (
    ORIGINAL_SCORECARD,
    ZONED_SCORECARD,
    ScorecardDecision,
    ZoneCalibration,
    ZoneMissRow,
)
from .service import calibrated_scorecard_shrinkage, prepare_verification

# 区内校准至少需要的成熟样本数，且必须同时覆盖正负两类实绩。
ZONE_MIN_SAMPLES = 8


def _mature(predictions):
    return [row for row in predictions if row.observed and row.outcome in (0, 1)]


def prepare_zone_verifications(calibration):
    """按作业区拟合校准；样本不足或只有单类实绩的区标记为不支持。"""
    grouped = defaultdict(list)
    for row in calibration:
        if row.observed and row.outcome in (0, 1):
            grouped[row.cohort].append(row)
    zones = []
    for zone in sorted(grouped):
        checks = grouped[zone]
        positives = sum(row.outcome == 1 for row in checks)
        negatives = len(checks) - positives
        verification = prepare_verification(checks)
        supported = verification.method != 'sparse-risk'
        if len(checks) < ZONE_MIN_SAMPLES:
            supported = False
            reason = '区内成熟样本不足 8 条'
        elif positives == 0 or negatives == 0:
            supported = False
            reason = '区内实绩未同时覆盖正负两类'
        else:
            reason = '区内两类实绩充足'
        zones.append(ZoneCalibration(zone, len(checks), positives, negatives, verification, supported, reason))
    return tuple(zones)


def _apply(verification, score):
    if not verification.parameters:
        return score
    return calibrated_scorecard_shrinkage(verification.parameters, score)


def _zone_misses(replay_predictions, zones, global_verification):
    """同一批复放签单上，逐区比较两版评分在固定触发线下的漏审。

    漏审＝实绩为 1（确认应复核）但校准后估计低于 0.5 触发线。不支持分区
    校准的区（含回放中出现但校准窗未覆盖的区）在新评分下直接回退全场
    校准，避免冷启动退化。
    """
    zoned = {item.zone: item for item in zones}
    grouped = defaultdict(list)
    for row in _mature(replay_predictions):
        grouped[row.cohort].append(row)

    rows = []
    unsupported = set()
    for zone in sorted(grouped):
        checks = grouped[zone]
        local = zoned.get(zone)
        use_global = local is None or not local.supported
        if use_global:
            unsupported.add(zone)
        local_verification = global_verification if use_global else local.verification
        original_miss = zoned_miss = 0
        positives = 0
        for point in checks:
            if point.outcome != 1:
                continue
            positives += 1
            original_estimate = _apply(global_verification, point.score)
            candidate_estimate = _apply(local_verification, point.score)
            if original_estimate < 0.5:
                original_miss += 1
            if candidate_estimate < 0.5:
                zoned_miss += 1
        rows.append(ZoneMissRow(zone, len(checks), positives, original_miss, zoned_miss,
                                zoned_miss - original_miss))
    return tuple(rows), tuple(sorted(unsupported))


def decide_scorecard(calibration, replay_predictions):
    """返回本班采用的评分版本及完整决策凭证。"""
    global_verification = prepare_verification(_mature(calibration))
    zones = prepare_zone_verifications(calibration)
    zone_rows, uncovered_zones = _zone_misses(replay_predictions, zones, global_verification)
    fallback_zones = tuple(sorted(
        set(item.zone for item in zones if not item.supported) | set(uncovered_zones)))

    total_original = sum(row.original_miss for row in zone_rows)
    total_zoned = sum(row.zoned_miss for row in zone_rows)
    site_drop = total_original - total_zoned
    blocking = tuple(row.zone for row in zone_rows if row.delta > 0)

    qualified = not fallback_zones and global_verification.parameters != ()
    if not qualified:
        selected = ORIGINAL_SCORECARD
        reason = '存在校准样本不足以覆盖两类实绩的作业区，新评分回退全场校准'
    elif blocking:
        # 即使全场漏审下降，只要有一个区新增已确认应复核签单的漏审就阻断换版。
        selected = ORIGINAL_SCORECARD
        reason = '有作业区新增已确认应复核签单的漏审，沿用原评分'
    elif site_drop <= 0:
        selected = ORIGINAL_SCORECARD
        reason = '全场漏审未下降，沿用原评分'
    else:
        selected = ZONED_SCORECARD
        reason = '全场漏审下降且各区均未新增漏审，本班换用作业区校准评分'

    return ScorecardDecision(selected, qualified, total_original, total_zoned, site_drop,
                             blocking, fallback_zones, zone_rows, zones, reason)


def zoned_verification(decision, global_verification):
    """按决策结果给出每个作业区实际生效的校准。"""
    if decision.selected != ZONED_SCORECARD:
        return {}
    return {item.zone: item.verification for item in decision.zones if item.supported}


def assess_with_decision(predictions, global_verification, decision):
    """用本班选定的评分版本生成校准估计，未覆盖区回退全场校准。"""
    from .service import check_point

    local = zoned_verification(decision, global_verification)
    if not local:
        return tuple(check_point(row, global_verification) for row in predictions)
    return tuple(check_point(row, local.get(row.cohort, global_verification)) for row in predictions)


def scorecard_evidence(decision):
    """回放环节展示的逐区两版漏审对照与选版结论。"""
    rows = [{
        '作业区': row.zone,
        '回放成熟单': row.mature,
        '确认应复核': row.confirmed_positive,
        '原评分漏审': row.original_miss,
        '新评分漏审': row.zoned_miss,
        '漏审增减': row.delta,
    } for row in decision.zone_rows]
    summary = [{
        '核对项': '本班采用评分', '取值': decision.selected,
    }, {
        '核对项': '原评分全场漏审', '取值': decision.total_original_miss,
    }, {
        '核对项': '新评分全场漏审', '取值': decision.total_zoned_miss,
    }, {
        '核对项': '全场漏审下降', '取值': decision.site_drop,
    }, {
        '核对项': '新增漏审作业区', '取值': '、'.join(decision.blocking_zones) or '—',
    }, {
        '核对项': '回退全场校准作业区', '取值': '、'.join(decision.fallback_zones) or '—',
    }, {
        '核对项': '选版依据', '取值': decision.reason,
    }]
    return summary, rows


def zone_calibration_evidence(decision):
    return [{
        '作业区': item.zone,
        '校准样本': item.size,
        '阳性实绩': item.positives,
        '阴性实绩': item.negatives,
        '支持分区校准': '是' if item.supported else '否',
        '说明': item.reason,
    } for item in decision.zones]
