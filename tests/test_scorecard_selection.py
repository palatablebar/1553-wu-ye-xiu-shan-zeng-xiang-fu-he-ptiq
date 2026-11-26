from dataclasses import replace

from scopebill.addendum_replay.contracts import (
    ORIGINAL_SCORECARD,
    ZONED_SCORECARD,
)
from scopebill.addendum_replay.scorecard import (
    ZONE_MIN_SAMPLES,
    assess_with_decision,
    decide_scorecard,
    prepare_zone_verifications,
    scorecard_evidence,
)
from scopebill.change_scorecard.contracts import Prediction


def point(key, zone, score, outcome, *, observed=True, day=70):
    return Prediction(key=key, cohort=zone, day=day, score=score, contributions=(0.1, 0.2),
                      missing=(), excursions=(), outcome=None if outcome is None else float(outcome),
                      observed=observed, input_values=(score, 0, 0, 0, 0, 0))


def balanced_calibration(zone, negatives=6, positives=6):
    rows = [point(f'{zone}-n{i}', zone, 0.2, 0) for i in range(negatives)]
    rows += [point(f'{zone}-p{i}', zone, 0.8, 1) for i in range(positives)]
    return rows


def test_zone_with_single_class_outcome_falls_back_to_global():
    # 停车库只有阴性实绩，无法分区校准，整版回退全场校准（防冷启动退化）。
    calibration = balanced_calibration('公寓区') + [
        point(f'停车库-{i}', '停车库', 0.3, 0) for i in range(ZONE_MIN_SAMPLES + 2)
    ]
    replay = [point('r1', '公寓区', 0.2, 1)]
    decision = decide_scorecard(calibration, replay)
    assert decision.selected == ORIGINAL_SCORECARD
    assert decision.fallback_zones == ('停车库',)
    assert decision.qualified is False
    assert '回退全场校准' in decision.reason
    zones = {item.zone: item for item in prepare_zone_verifications(calibration)}
    assert zones['停车库'].supported is False
    assert zones['公寓区'].supported is True


def test_zone_below_minimum_sample_size_falls_back():
    calibration = balanced_calibration('公寓区') + [
        point('停车库-0', '停车库', 0.2, 0),
        point('停车库-1', '停车库', 0.8, 1),
    ]
    decision = decide_scorecard(calibration, [point('r1', '公寓区', 0.2, 1)])
    assert decision.selected == ORIGINAL_SCORECARD
    assert decision.fallback_zones == ('停车库',)
    zones = {item.zone: item for item in decision.zones}
    assert zones['停车库'].size == 2 and zones['停车库'].supported is False


def test_replay_zone_absent_from_calibration_falls_back():
    # 回放窗出现校准窗完全没有的作业区，无法分区校准，整版回退全场。
    calibration = balanced_calibration('公寓区')
    replay = [point('r1', '临时接管区', 0.45, 1), point('r2', '公寓区', 0.9, 1)]
    decision = decide_scorecard(calibration, replay)
    assert decision.selected == ORIGINAL_SCORECARD
    assert '临时接管区' in decision.fallback_zones
    assert decision.qualified is False
    assert {row.zone for row in decision.zone_rows} == {'公寓区', '临时接管区'}


def test_zone_regression_blocks_switch_even_when_site_drops():
    # 商业楼（高阳性率）新评分把 0.45 阳性单拉过线、少漏 1；停车库（低阳性率）
    # 区内校准把同分压到线下、多漏 1 张已确认应复核签单：全场持平但必须沿用原评分。
    garage = [  # 12 条 3 阳，低先验
        *[point(f'g-n{i}', '停车库', 0.2, 0) for i in range(9)],
        *[point(f'g-p{i}', '停车库', 0.8, 1) for i in range(3)],
    ]
    plaza = [  # 12 条 9 阳，高先验
        *[point(f'b-n{i}', '商业楼', 0.2, 0) for i in range(3)],
        *[point(f'b-p{i}', '商业楼', 0.8, 1) for i in range(9)],
    ]
    # 商业楼 0.45：全场漏、区内救回（少漏 1）；0.5 在两版都恰好在线上。
    # 停车库 0.52：全场救回、低先验区内压回线下（多漏 1）。全场持平但有区变差。
    replay = [point('g1', '停车库', 0.52, 1),
              point('b1', '商业楼', 0.45, 1), point('b2', '商业楼', 0.5, 1)]
    decision = decide_scorecard(garage + plaza, replay)
    row = {item.zone: item for item in decision.zone_rows}
    assert row['停车库'].delta == 1
    assert row['停车库'].original_miss == 0 and row['停车库'].zoned_miss == 1
    assert row['商业楼'].delta == -1
    assert decision.site_drop == 0
    assert decision.blocking_zones == ('停车库',)
    assert decision.selected == ORIGINAL_SCORECARD
    assert '新增已确认应复核签单的漏审' in decision.reason


def test_site_drop_still_blocked_when_one_zone_regresses():
    # 商业楼 0.45 两版都漏但区内救回（少漏 1）；停车库 0.52 全场救回、区内压回
    # 线下（多漏 1）。再补一张商业楼 0.45，使全场净降 1，仍因停车库变差而否决。
    garage = [
        *[point(f'g-n{i}', '停车库', 0.2, 0) for i in range(9)],
        *[point(f'g-p{i}', '停车库', 0.8, 1) for i in range(3)],
    ]
    plaza = [
        *[point(f'b-n{i}', '商业楼', 0.2, 0) for i in range(3)],
        *[point(f'b-p{i}', '商业楼', 0.8, 1) for i in range(9)],
    ]
    replay = [point('g1', '停车库', 0.52, 1),
              point('b1', '商业楼', 0.45, 1), point('b2', '商业楼', 0.45, 1)]
    decision = decide_scorecard(garage + plaza, replay)
    row = {item.zone: item for item in decision.zone_rows}
    assert row['停车库'].delta == 1 and row['商业楼'].delta == -2
    assert decision.site_drop == 1
    assert decision.blocking_zones == ('停车库',)
    assert decision.selected == ORIGINAL_SCORECARD
    assert '新增已确认应复核签单的漏审' in decision.reason


def test_strict_site_drop_required_to_consider_switch():
    # 全场漏审持平，即使没有任何区变差也不换版。
    calibration = balanced_calibration('公寓区')
    replay = [point(f'r{i}', '公寓区', 0.2, 1) for i in range(3)]
    decision = decide_scorecard(calibration, replay)
    assert decision.site_drop == 0
    assert decision.blocking_zones == ()
    assert decision.selected == ORIGINAL_SCORECARD
    assert '未下降' in decision.reason


def test_switch_when_site_drops_and_no_zone_regresses():
    # 高阳性率商业楼的区内校准把 0.45 的阳性单上拉越过 0.5；平衡的公寓区把全场
    # 先验稀释，使全场校准仍停在线下。全场漏审严格下降且无区变差，换新版。
    plaza = [  # 10 条 8 阳
        *[point(f'b-n{i}', '商业楼', 0.2, 0) for i in range(2)],
        *[point(f'b-p{i}', '商业楼', 0.8, 1) for i in range(8)],
    ]
    apartments = balanced_calibration('公寓区')  # 12 条 6 阳，稀释全场先验
    replay = [point('r1', '商业楼', 0.45, 1), point('r2', '商业楼', 0.9, 1),
              point('r3', '公寓区', 0.9, 1)]
    decision = decide_scorecard(plaza + apartments, replay)
    assert decision.fallback_zones == ()
    assert decision.site_drop == 1
    assert decision.blocking_zones == ()
    assert decision.selected == ZONED_SCORECARD
    # 仅 r1 在全场校准下漏审、区内校准救回；0.9 的两单两版都在线上。
    assert decision.total_zoned_miss == 0 and decision.total_original_miss == 1
    assert '换用作业区校准评分' in decision.reason


def test_zoned_assessment_applies_zone_specific_calibration():
    from scopebill.addendum_replay.service import prepare_verification

    plaza = [
        *[point(f'b-n{i}', '商业楼', 0.2, 0) for i in range(2)],
        *[point(f'b-p{i}', '商业楼', 0.8, 1) for i in range(8)],
    ]
    calibration = plaza + balanced_calibration('公寓区')
    replay = [point('r1', '商业楼', 0.45, 1), point('r3', '公寓区', 0.9, 1)]
    decision = decide_scorecard(calibration, replay)
    assert decision.selected == ZONED_SCORECARD
    global_verification = prepare_verification(calibration)
    live = [point('live-1', '商业楼', 0.45, None)]
    assessed = assess_with_decision(live, global_verification, decision)
    # 区内校准上拉后越过触发线，与全场校准的估计不同。
    assert assessed[0].estimate >= 0.5
    global_only = assess_with_decision(live, global_verification,
                                       replace(decision, selected=ORIGINAL_SCORECARD))
    assert global_only[0].estimate < 0.5


def test_immature_and_post_cutoff_labels_never_enter_decision():
    # observed=False 或 outcome=None 的签单（截止后才确认）一律不进漏审统计。
    calibration = balanced_calibration('公寓区')
    replay = [
        point('mature-miss', '公寓区', 0.2, 1),
        point('censored', '公寓区', 0.2, 1, observed=False),
        point('unlabelled', '公寓区', 0.2, None),
    ]
    decision = decide_scorecard(calibration, replay)
    only_row = decision.zone_rows[0]
    assert only_row.zone == '公寓区'
    assert only_row.mature == 1 and only_row.confirmed_positive == 1
    assert only_row.original_miss == 1


def test_assessment_uses_global_calibration_when_original_selected():
    from scopebill.addendum_replay.service import prepare_verification

    calibration = balanced_calibration('公寓区') + [
        point(f'停车库-{i}', '停车库', 0.3, 0) for i in range(ZONE_MIN_SAMPLES + 2)
    ]
    decision = decide_scorecard(calibration, [point('r1', '公寓区', 0.2, 1)])
    global_verification = prepare_verification(
        [row for row in calibration if row.observed and row.outcome in (0, 1)])
    live = [point('live-1', '临时接管区', 0.4, None), point('live-2', '公寓区', 0.7, None)]
    assessed = assess_with_decision(live, global_verification, decision)
    # 回退全场后，所有作业区（含未见的临时接管区）都走同一套全场校准。
    assert all(not point.uncertain for point in assessed)
    assert len(assessed) == 2


def test_scorecard_evidence_is_auditable_per_zone():
    calibration = balanced_calibration('停车库') + balanced_calibration('商业楼')
    replay = [point('g1', '停车库', 0.45, 1), point('b1', '商业楼', 0.9, 1)]
    decision = decide_scorecard(calibration, replay)
    summary, rows = scorecard_evidence(decision)
    keys = {item['核对项'] for item in summary}
    assert {'本班采用评分', '原评分全场漏审', '新评分全场漏审', '全场漏审下降',
            '新增漏审作业区', '回退全场校准作业区', '选版依据'} <= keys
    assert {row['作业区'] for row in rows} == {'停车库', '商业楼'}
    for row in rows:
        assert row['漏审增减'] == row['新评分漏审'] - row['原评分漏审']


def test_preset_pipeline_records_scorecard_and_audits_each_zone():
    from scopebill.pipeline import preview

    report = preview()
    assert report['scorecard'] in (ORIGINAL_SCORECARD, ZONED_SCORECARD)
    assert any(item['核对项'] == '本班采用评分' and item['取值'] == report['scorecard']
               for item in report['scorecard_decision'])
    replay_records = report['sections'][4]['records']
    zone_rows = [row for row in replay_records if '原评分漏审' in row]
    # 三个常驻作业区都要能在回放环节核对两版漏审。
    assert {row['作业区'] for row in zone_rows} == {'停车库', '公寓区', '商业楼'}
    for row in zone_rows:
        assert row['回放成熟单'] >= 1
        assert 0 <= row['原评分漏审'] <= row['确认应复核']
        assert 0 <= row['新评分漏审'] <= row['确认应复核']
        assert row['漏审增减'] == row['新评分漏审'] - row['原评分漏审']
    # 处置凭证环节标题携带实际评分版本。
    assert report['scorecard'] in report['sections'][7]['summary']


def test_receipt_policy_hash_binds_selected_scorecard_version():
    from scopebill.pipeline import preview
    from scopebill.price_evidence.service import policy_fingerprint

    report = preview()
    expected = policy_fingerprint(report['capacity'], report['mode'],
                                  report['feature_stamp'],
                                  f'PAV 保序增项评分卡 · {report["scorecard"]}')
    assert report['policy_hash'] == expected
    # 仅评分版本不同，policy 指纹必须不同，凭证才能核对实际用版。
    other = '作业区校准评分' if report['scorecard'] == ORIGINAL_SCORECARD else ORIGINAL_SCORECARD
    assert policy_fingerprint(report['capacity'], report['mode'], report['feature_stamp'],
                              f'PAV 保序增项评分卡 · {other}') != expected


def test_same_batch_and_dispatch_policy_keeps_comparison_controlled():
    # 两版评分共用同一批回放签单；派单策略与工位额度变化不改变选版结论。
    from scopebill.pipeline import preview

    tight = preview(1, 'balanced')
    wide = preview(60, 'focus')
    assert tight['scorecard'] == wide['scorecard']
    assert tight['feature_stamp'] == wide['feature_stamp']
    assert tight['sections'][4]['summary'] == wide['sections'][4]['summary']


def test_post_cutoff_outcome_cannot_change_scorecard_choice():
    # 截止后才确认的当班实绩被分窗隔离，选版与漏审计数不受其影响（防标签泄漏）。
    from scopebill.pipeline import open_fixture, execute, preview

    dataset = open_fixture()
    entries = [dict(row) for row in dataset['records']]
    contact = next(row for row in entries if row['day'] == 88)
    contact['result_day'] = 94
    contact['outcome'] = 1
    before, after = preview(), execute(entries)
    assert before['scorecard'] == after['scorecard']
    assert [row for row in before['sections'][4]['records'] if '原评分漏审' in row] == \
           [row for row in after['sections'][4]['records'] if '原评分漏审' in row]
