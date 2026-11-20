import unittest

from portfolio_addition import AdditionRecommendation, rank_addition_candidates
from portfolio_daily_report import format_addition_section, format_daily_report
from portfolio_priority import today


def _result(**changes):
    """构造一份当日新鲜、无风险的持仓结果（priority 口径判 HOLD/BUY）。"""
    values = dict(
        code="sh600001", name="甲", quantity=1000, price=12.5,
        support=11.5, ma20=11.0,
        trade_date=today(), data_as_of=today(),
        priority_evidence={}, price_position={"location_key": "MID"},
        continuation_state="HOLD_CONTINUATION", fundamental_level="OK",
        fundamental_reasons=[], priority_buy_approved=False,
    )
    values.update(changes)
    return values


def _recommendation(**changes):
    values = dict(
        code="sh600001", name="甲", selected=True,
        composite_score=82, technical_score=78, fundamental_score=88,
        yearly_score=92, monthly_score=86, weekly_score=80,
        shares=300, amount=3000, stop_price=9.5,
        position_pct_before=12.0, position_pct_after=14.2,
        reasons=("年K上行", "基本面未见恶化"), missing=(),
    )
    values.update(changes)
    return AdditionRecommendation(**values)


def _probe_recommendation(**changes):
    values = dict(
        code="sh600001", name="甲", selected=False,
        composite_score=84.0, technical_score=80.0, fundamental_score=88.0,
        yearly_score=0.0, monthly_score=0.0, weekly_score=0.0,
        shares=100, amount=1000.0, stop_price=9.5,
        position_pct_before=0.0, position_pct_after=1.0,
        reasons=("筑底阶段仅安排不超过初始仓位金额25%的轻仓试错",),
        missing=(), probe=True, probe_cap_amount=1250.0,
    )
    values.update(changes)
    return AdditionRecommendation(**values)


class PortfolioAdditionReportTests(unittest.TestCase):
    def test_live_price_gate_suppresses_report_buy_and_probe_quantities(self):
        text = '\n'.join(format_addition_section(_recommendation(), [_probe_recommendation()],
                                                {'addition_execution_pending': True}))
        self.assertIn('盘中价格确认', text)
        self.assertNotIn('参考买入', text)
        self.assertNotIn('试错参考', text)
        self.assertNotIn('300股', text)

    def test_pause_keeps_diagnostics_without_executable_quantities(self):
        evaluation = _recommendation(
            passed_checks=("日线入场结构通过",),
            signal_blockers=("大趋势向下，禁止新增资金",),
            data_issues=("基本面待更新",), capital_issues=("可用资金设置为0",),
        )
        text = format_daily_report(
            {}, [_result(price=9), _result(code="sh600002", name="乙")], {}, {}, addition=evaluation,
            evaluations=[evaluation, _probe_recommendation(code="sh600002", name="乙")],
        )
        section = text.split("四、加仓机会")[1].split("五、优先处理")[0]
        for expected in ("组合暂停", "逐股加仓评估", "甲（sh600001）", "乙（sh600002）",
                         "日线入场结构通过", "大趋势向下", "基本面待更新", "可用资金设置为0"):
            self.assertIn(expected, section)
        for forbidden in ("300股", "100股", "参考买入", "试错参考"):
            self.assertNotIn(forbidden, section)

    def test_missing_evaluation_is_not_a_rejection_and_watchlist_excluded(self):
        text = "\n".join(format_addition_section(None, [], {"addition_holdings": [
            _result(), _result(code="sh600002", name="乙", quantity=0),
        ]}))
        self.assertIn("甲（sh600001）｜未评估", text)
        self.assertNotIn("乙（sh600002）", text)

    def test_supported_reason_is_not_labeled_a_veto(self):
        evaluation = _recommendation(selected=False, shares=0, reasons=("年K上行",))
        text = "\n".join(format_addition_section(None, [evaluation]))
        self.assertNotIn("主要否决：年K上行", text)
        self.assertIn("原评估说明", text)

    def test_passing_runner_up_is_not_mislabeled_as_failing(self):
        winner = _recommendation()
        runner_up = _recommendation(code="sh600002", name="乙")
        text = "\n".join(format_addition_section(winner, [winner, runner_up]))
        self.assertIn("乙（sh600002）｜符合个股条件，非本轮优先候选", text)

    def test_error_still_lists_unevaluated_holdings(self):
        text = "\n".join(format_addition_section(
            {"error": "network down"}, [], {"addition_holdings": [_result()]},
        ))
        self.assertIn("甲（sh600001）｜未评估", text)
        self.assertNotIn("network down", text)

    def test_report_shows_one_addition_candidate(self):
        text = format_daily_report(
            {}, [], {}, {"generated_at": "15:02"}, addition=_recommendation()
        )
        self.assertIn("四、加仓机会", text)
        self.assertIn("甲（sh600001）", text)
        self.assertIn("300股", text)
        self.assertIn("3,000元", text)
        self.assertIn("综合82.0", text)
        self.assertIn("技术78.0", text)
        self.assertIn("基本面88.0", text)
        self.assertIn("现价10.00", text)
        self.assertIn("止损9.50", text)
        self.assertIn("12.0% → 14.2%", text)
        self.assertIn("年K上行", text)
        self.assertIn("基本面未见恶化", text)
        self.assertIn("三、持仓整体操作建议", text)
        self.assertIn("四、加仓机会", text)
        self.assertIn("五、优先处理", text)
        self.assertIn("六、逐股明细", text)
        self.assertNotIn("★ 今日结论", text)
        # 重构后口径说明行由 portfolio-priority 排序口径替代
        self.assertIn("排序口径：portfolio-priority-v1", text)

    def test_safe_portfolio_allows_only_selected_addition(self):
        # 新契约：组合无未解决风险（唯一持仓为新鲜 HOLD 且已注入
        # priority_buy_approved）时，加仓章节照常展示推荐，不被压制
        text = format_daily_report(
            {
                "n_holdings": 2,
                "trend": {"below_ma20": 0, "risk_break": 0, "deep_loss": 0},
                "conclusion": "组合风险可控。",
            },
            [_result(priority_buy_approved=True)],
            {}, {"generated_at": "15:02"}, addition=_recommendation(),
        )

        self.assertIn("四、加仓机会", text)
        self.assertIn("甲（sh600001）", text)
        self.assertIn("300股", text)
        self.assertIn("买入机会：甲", text)
        self.assertNotIn("先处理未解决风险", text)

    def test_portfolio_risk_overrides_selected_addition(self):
        # 新契约：存在未解决风险（跌破支撑待确认）时，加仓章节整体压制，
        # 即使评估本身给出 selected 推荐也不展示参考股数
        text = format_daily_report(
            {
                "n_holdings": 4,
                "trend": {"below_ma20": 4, "risk_break": 3, "deep_loss": 2},
                "conclusion": "组合同步走弱。",
            },
            [_result(price=9.0)],
            {}, {"generated_at": "15:02"}, addition=_recommendation(),
        )

        self.assertIn("先处理未解决风险，暂不新增", text)
        self.assertNotIn("300股", text)
        self.assertIn("跌破支撑待确认", text)

    def test_report_does_not_force_candidate(self):
        evaluations = [
            _recommendation(
                selected=False, shares=0, amount=0,
                reasons=("综合分低于70",), missing=("完整Y周期不足3根",),
            ),
        ]
        text = format_daily_report(
            {}, [], {}, {"generated_at": "15:02"},
            addition=None, evaluations=evaluations,
        )
        self.assertIn("当前不建议加仓", text)
        self.assertIn("综合分低于70", text)
        self.assertIn("完整Y周期不足3根", text)

    def test_error_keeps_safe_placeholder(self):
        section = format_addition_section(
            {"error": "network down"}, [], {"quote_date": "2026-10-15"}
        )
        text = "\n".join(section)
        self.assertIn("加仓评估暂不可用", text)
        self.assertIn("不影响原风险结论", text)
        self.assertNotIn("network down", text)

    def test_bottoming_probe_shows_in_report_without_joining_main_recommendation(self):
        """筑底轻仓试错（2026-10 死路径修复）：probe 候选单独一行展示，
        但 selected 恒 False——不进「当前可考虑加仓」主推荐。"""
        probe = _probe_recommendation()
        text = format_daily_report(
            {}, [], {}, {"generated_at": "15:02"},
            addition=None, evaluations=[probe],
        )
        self.assertIn("当前不建议加仓", text)
        self.assertIn(
            "筑底轻仓试错（非普通买入/加仓，不进加仓排名）：甲（sh600001）", text
        )
        self.assertIn("试错参考 100股／1,000元", text)
        self.assertIn("上限：不超过初始仓位金额25%（1,250元）", text)
        self.assertIn("筑底结构破坏或跌破9.50即取消试错", text)
        # 不能包装成普通买入/加仓：没有主推荐的参考买入行
        self.assertNotIn("参考买入", text)
        # rank 只挑 selected：probe 候选永远不进正常加仓排名
        self.assertIsNone(rank_addition_candidates([probe]))

    def test_probe_line_also_shows_when_another_stock_is_selected(self):
        selected = _recommendation(code="sh600002", name="乙")
        probe = _probe_recommendation()
        text = format_daily_report(
            {}, [], {}, {"generated_at": "15:02"},
            addition=selected, evaluations=[probe],
        )
        self.assertIn("参考买入：300股", text)
        self.assertIn("筑底轻仓试错（非普通买入/加仓，不进加仓排名）：甲（sh600001）", text)

    def test_probe_without_shares_is_not_shown(self):
        probe = _probe_recommendation(shares=0, amount=0.0)
        section = format_addition_section(None, [probe], {"quote_date": "2026-10-15"})
        text = "\n".join(section)
        self.assertIn("当前不建议加仓", text)
        self.assertNotIn("筑底轻仓试错", text)


if __name__ == "__main__":
    unittest.main()
